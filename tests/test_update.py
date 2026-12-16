"""Synthetic integration through the actual update entry point."""
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
import json
import shutil
import stat
from uuid import uuid4
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai_journal import commit, source, storage
from ai_journal.__main__ import main
from ai_journal.validate import Resolution


class DeterministicFake:
    def __init__(self):
        self.calls = []
        self.action = None

    def propose(self, snapshots, knowledge):
        self.calls.append((snapshots, knowledge))
        snap = snapshots[0]
        msg = snap["messages"][-1]
        ref = dict(source_id=snap["source_id"], snapshot_id=snap["snapshot_id"],
                   locator=msg["locator"], author="user", quote=msg["content"])
        prior = knowledge[0] if knowledge else {}
        op = dict(action=self.action or ("revise" if knowledge else "create"),
                  knowledge_id=prior.get("knowledge_id"), expected_version=prior.get("version"),
                  content=msg["content"], kind="decision", status="user_decision",
                  review_status="needs_review", source_refs=[ref])
        return dict(operations=[op], summary="")


class Update(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.gettempdir()).resolve() / ("synthetic-" + uuid4().hex)
        self.home.mkdir()
        self.addCleanup(shutil.rmtree, self.home)
        self.runtime = self.home / "runtime"
        self.vault = self.home / "managed"
        self.vault.mkdir()
        self.config = self.home / "sources.local.json"
        self.args = ["update", "--config", str(self.config), "--vault", str(self.vault)]
        self.fake = DeterministicFake()
        self.configure("P")
        self.chat("A")

    def configure(self, *projects):
        chats = {p: dict(path=p+".json", project=p, platform="local", origin_ref=p)
                 for p in projects}
        self.config.write_text(json.dumps(dict(chats=chats, input_root=str(self.home),
                                               runtime=str(self.runtime))), encoding="utf8")

    def chat(self, *values, project="P", complete=True):
        messages = [dict(author="user", content=v) for v in values]
        (self.home / (project+".json")).write_text(
            json.dumps(dict(messages=messages, complete=complete)), encoding="utf8")

    def update(self, **kwargs):
        self.assertEqual(main(self.args, adapter=self.fake, **kwargs), 0)

    def view(self):
        return storage.read_view(self.runtime, self.vault)[0]

    def baseline(self):
        return {p: p.read_bytes() for p in [self.runtime/"state.json",
                                            *self.vault.glob("*/*.md")]}

    def test_synthetic(self):
        other = self.vault / "private" / "unrelated.md"
        other.parent.mkdir()
        other.write_bytes(b"\xff")
        (self.home / "other.json").write_bytes(b"invalid")
        self.update()
        self.chat("A", "B")
        self.update()
        view = self.view()
        history, = view.notes.values()
        self.assertEqual([op["content"] for op in history], ["A", "B"])
        for i, op in enumerate(history):
            ref, = op["source_refs"]
            self.assertEqual(ref["locator"], i)
            path = self.runtime / "snapshots" / (ref["snapshot_id"] + ".json")
            self.assertEqual(json.loads(path.read_bytes())["messages"][i]["content"], ref["quote"])
        self.assertEqual(len(view.journal), 2)
        self.assertEqual(len(list((self.vault / "daily").glob("*.md"))), 1)
        before = self.baseline()
        self.update()
        self.assertEqual(len(self.fake.calls), 2)
        result = subprocess.run([sys.executable, "-m", "ai_journal", *self.args],
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"No changes", result.stdout)
        self.assertEqual(self.baseline(), before)
        self.assertEqual(other.read_bytes(), b"\xff")

    def test_errors(self):
        self.update()
        before = self.baseline()
        self.chat("secret", complete=False)
        err = StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(self.args, adapter=self.fake), 1)
            self.assertEqual(len(self.fake.calls), 1)
            self.chat("secret")
            self.assertEqual(main(self.args), 1)
            with patch.object(self.fake, "propose", side_effect=RuntimeError("secret")):
                self.assertEqual(main(self.args, adapter=self.fake), 1)
            with patch.object(self.fake, "propose", return_value={}):
                self.assertEqual(main(self.args, adapter=self.fake), 1)
        self.assertNotIn("secret", err.getvalue())
        for stage in ("T-03", "source", "adapter", "validation"):
            self.assertIn(stage, err.getvalue())
        self.assertEqual(self.baseline(), before)
        self.update()

    def test_recovery(self):
        self.update()
        before = self.baseline()
        self.chat("B")
        replace = commit._replace

        def fail_daily(path, *args):
            if path.parent.name == "daily":
                raise OSError()
            replace(path, *args)

        with patch.object(commit, "_replace", fail_daily):
            self.assertEqual(main(self.args, adapter=self.fake), 1)
        self.assertTrue((self.runtime/"pending.json").exists())
        self.assertNotEqual(self.baseline(), before)
        load = source.load_sources

        def after_recovery(settings):
            self.assertEqual(self.baseline(), before)
            self.assertFalse((self.runtime/"pending.json").exists())
            self.assertEqual(len(self.fake.calls), 2)
            return load(settings)

        with patch.object(source, "load_sources", after_recovery):
            self.update()

    def test_projects_and_config_binding(self):
        self.configure("P", "Q")
        self.chat("Q", project="Q")
        load = source.load_settings

        def swap(path):
            settings = load(path)
            self.configure("P")
            return settings

        with patch.object(source, "load_settings", swap):
            self.update()
        self.assertEqual(len(self.view().notes), 2)
        self.configure("P", "Q")
        self.chat("B")
        self.update()
        snapshots, records = self.fake.calls[-1]
        self.assertEqual([s["project"] for s in snapshots], ["P"])
        self.assertEqual([r["project"] for r in records], ["P"])

    def test_legacy_literal_note(self):
        self.chat('"A"')
        self.update()
        old, = next(iter(self.view().notes.values()))
        ref, = old["source_refs"]
        key = old["knowledge_id"]
        sid = ref["snapshot_id"]
        uri = (self.runtime / "snapshots" / (sid + ".json")).as_uri()
        path = self.vault / "knowledge" / (key + ".md")
        legacy = (f"# {key}\n\n## Current v1\n\n- Project: P\n- Kind: decision\n"
                  '- Status: user_decision\n- Review: needs_review\n\n> "A"\n\nSources\n\n'
                  f"- Source: {ref['source_id']}\n- Snapshot: [{sid}](<{uri}>)\n"
                  '- Locator: 0\n- Author: user\n\n> "A"\n\n## Version history\n')
        path.write_bytes(legacy.replace("Project: P", 'Project: "P"')
                         .replace("Author: user", 'Author: "user"').encode())
        literal = self.view().notes[key][0]
        self.assertEqual(literal["project"], '"P"')
        self.assertEqual(literal["source_refs"][0]["author"], '"user"')
        path.write_bytes(legacy.encode())
        self.assertEqual(self.view().notes[key][0], old)
        new = '"B"\r\n\n"next"\n'
        self.chat('"A"', new)
        self.update()
        first, latest = self.view().notes[key]
        self.assertEqual(first, old)
        self.assertEqual(first["content"], '"A"')
        self.assertEqual(first["source_refs"][0]["quote"], '"A"')
        self.assertEqual(latest["content"], new)
        self.assertEqual(latest["source_refs"][0]["quote"], new)

    def pending_decision(self):
        self.update()
        self.chat("B")
        self.fake.action = "conflict"
        self.update()
        conflict, = self.view().conflicts.values()
        self.fake.calls.clear()
        op = conflict.proposal
        return Resolution(conflict.conflict_id, op["knowledge_id"], 1, "keep",
                          op["source_refs"][0])

    def test_keep_without_changes(self):
        decision = self.pending_decision()
        before = self.baseline()
        for invalid in (replace(decision, expected_version=2),
                        replace(decision, conflict_id="unknown")):
            with patch.object(storage, "prepare") as prepare:
                self.assertEqual(main(self.args, adapter=self.fake, resolutions=(invalid,)), 1)
                prepare.assert_not_called()
            self.assertEqual(self.baseline(), before)
        checkpoint = self.runtime / "state.json"
        fingerprints = json.loads(before[checkpoint])["source_fingerprints"]
        history = self.view().notes
        self.update(resolutions=(decision,))
        self.assertFalse(self.fake.calls)
        self.assertEqual(json.loads(checkpoint.read_bytes())["source_fingerprints"], fingerprints)
        view = self.view()
        self.assertEqual(view.notes, history)
        self.assertEqual(view.decisions[decision.conflict_id][1], decision)

    def test_model_cannot_borrow_decision_snapshot(self):
        decision = self.pending_decision()
        settings = json.loads(self.config.read_bytes())
        settings["chats"]["Q"] = dict(path="Q.json", project="P", platform="local", origin_ref="Q")
        self.config.write_text(json.dumps(settings), encoding="utf8")
        self.chat("Q", project="Q")
        before = self.baseline()
        self.fake.action = "unchanged"
        propose = self.fake.propose

        def borrow(snapshots, knowledge):
            result = propose(snapshots, knowledge)
            result["operations"][0]["source_refs"] = [decision.source_ref]
            return result

        with patch.object(self.fake, "propose", borrow):
            self.assertEqual(main(self.args, adapter=self.fake, resolutions=(decision,)), 1)
        self.assertEqual(before, self.baseline())
        self.update(resolutions=(decision,))
        self.assertEqual(len(self.fake.calls), 2)
        for snapshots, _ in self.fake.calls:
            self.assertEqual([s["origin_ref"] for s in snapshots], ["Q"])

    def test_approved_revision_without_changes(self):
        decision = self.pending_decision()
        view = self.view()
        approved = dict(view.conflicts[decision.conflict_id].proposal, action="revise")
        del approved["project"]
        revise = replace(decision, choice="revise", approved_revision=approved)
        self.assertEqual(main(self.args, resolutions=(revise,)), 0)
        result = self.view()
        first, latest = result.notes[decision.knowledge_id]
        self.assertEqual(first, view.notes[decision.knowledge_id][0])
        self.assertEqual(latest, dict(approved, project="P"))
        self.assertEqual(result.decisions[decision.conflict_id][1], revise)

    def test_decision(self):
        self.update()
        self.chat("B")
        self.fake.action = "conflict"
        self.update()
        conflict, = self.view().conflicts.values()
        self.chat("keep")
        snap, = source.load_sources(self.config)
        ref = dict(source_id=snap["source_id"], snapshot_id=snap["snapshot_id"],
                   locator=0, author="user", quote="keep")
        decision = Resolution(conflict.conflict_id, conflict.proposal["knowledge_id"],
                              1, "keep", ref)
        self.fake.action = "unchanged"
        self.update(resolutions=(decision,))
        self.fake.action = None
        self.chat('C\r\n"quoted"\n')
        self.update()
        view = self.view()
        self.assertEqual(view.decisions[conflict.conflict_id][1], decision)
        self.assertEqual(view.conflicts[conflict.conflict_id].status, "resolved")
        self.assertEqual(view.notes[decision.knowledge_id][-1]["content"], 'C\r\n"quoted"\n')

    def test_changed_source_descriptor_is_rejected_before_read_and_commit(self):
        self.update()
        before = self.baseline()
        snapshots = {p.name: p.read_bytes() for p in (self.runtime / "snapshots").glob("*.json")}
        source_path = self.home / "P.json"
        self.chat("A", "synthetic change")
        original_open = Path.open

        with tempfile.TemporaryDirectory() as other:
            external = Path(other) / "control.json"
            external.write_bytes(source_path.read_bytes())
            with external.open("rb") as control:
                class ObservedHandle:
                    reads = 0

                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        pass

                    def fileno(self):
                        return control.fileno()

                    def read(self, size):
                        self.reads += 1
                        return control.read(size)

                opened = ObservedHandle()

                def substitute(path, *args, **kwargs):
                    return opened if path == source_path else original_open(path, *args, **kwargs)

                with patch.object(Path, "open", substitute), redirect_stderr(StringIO()) as errors:
                    self.assertEqual(main(self.args, adapter=self.fake), 1)
                self.assertIn("source", errors.getvalue())
                self.assertEqual(opened.reads, 0)

        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.baseline(), before)
        self.assertEqual({p.name: p.read_bytes() for p in (self.runtime / "snapshots").glob("*.json")}, snapshots)

    def test_replaced_regular_file_within_root_is_rejected(self):
        self.update()
        before = self.baseline()
        snapshots = set((self.runtime / "snapshots").glob("*.json"))
        self.chat("A", "synthetic change")
        approved = self.home / "P.json"
        replacement = self.home / "replacement.json"
        replacement.write_bytes(approved.read_bytes())
        original_open = Path.open

        def replace_at_open(path, *args, **kwargs):
            if path == approved:
                replacement.replace(approved)
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", replace_at_open):
            self.assertEqual(main(self.args, adapter=self.fake), 1)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.baseline(), before)
        self.assertEqual(set((self.runtime / "snapshots").glob("*.json")), snapshots)

    def test_symlink_rejected_before_read(self):
        original = Path.lstat

        def linked(p):
            if p == self.home / "P.json":
                class Link:
                    st_mode = stat.S_IFLNK
                return Link()
            return original(p)

        with patch.object(Path, "lstat", linked):
            self.assertEqual(main(self.args, adapter=self.fake), 1)
        self.assertFalse(self.fake.calls)
        self.assertFalse((self.runtime / "state.json").exists())

    def test_boundaries(self):
        self.update()
        self.chat("B")
        before = self.baseline()
        path = self.vault / "knowledge"
        original = Path.lstat

        def linked(p):
            if p == path or p == self.home / "P.json":
                class Info:
                    st_mode = original(p).st_mode
                    st_file_attributes = 1024
                return Info()
            return original(p)

        with patch.object(Path, "lstat", linked):
            self.assertEqual(main(self.args, adapter=self.fake), 1)
            with self.assertRaises(ValueError):
                source.load_sources(self.config)
        self.assertEqual(self.baseline(), before)
        self.assertEqual(len(self.fake.calls), 1)
        with self.assertRaises(ValueError):
            source._listed(self.home, "../escape.json")
