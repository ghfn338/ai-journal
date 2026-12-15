import os
import subprocess
import sys
import shutil
from uuid import uuid4
from tempfile import gettempdir
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from ai_journal.commit import Artifact, Session, commit_session
from ai_journal.state import candidate_state, read_state
from ai_journal.storage import CheckedBatch, Conflict, Resolution, View, prepare


def digest(data):
    return sha256(data).hexdigest()


class Crash(Exception):
    pass


class CommitTests(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        root = Path(gettempdir()).resolve() / uuid4().hex
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.runtime = root / "runtime"
        self.vault = root / "vault"
        self.pending = self.runtime / "pending.json"
        self.note = Path("knowledge/k.md")
        self.day = Path("daily/2026-01-01.md")
        self.old = {self.note: b"conflict open", self.day: None}
        self.new = {self.note: b"conflict resolved", self.day: b"event once"}
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / self.note).write_bytes(self.old[self.note])
        artifacts = []
        for target, data in self.new.items():
            staged = self.runtime / "staging/r1" / target
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(data)
            artifacts.append(Artifact(staged, target))
        self.previous = read_state(self.runtime)
        stamp = "2026-01-01T00:00:00Z"
        snapshots = [dict(source_id=k*64, fingerprint=v*64, snapshot_id=v*64,
                          allowed=True, complete=True, project="p", platform="test",
                          origin_ref=k, messages=[]) for k, v in ("ab", "cd")]
        self.run = dict(run_id="r1", input_snapshots={"a"*64: "b"*64},
                        started_at=stamp, finished_at=stamp, status="succeeded", error=None)
        self.args = dict(previous=self.previous, run=self.run,
                         required={"a"*64, "c"*64}, selected=snapshots, artifacts=artifacts,
                         expected={self.note: digest(self.old[self.note]), self.day: None},
                         staged_hashes={k: digest(v) for k, v in self.new.items()})

    def session(self):
        return commit_session(self.runtime, self.vault)

    def commit(self):
        with self.session() as session:
            session.commit(**self.args)

    def recover(self):
        with self.session():
            pass

    def verify(self, committed):
        for _ in range(2):
            self.recover()
            self.assertFalse(self.pending.exists())
            self.assertEqual(read_state(self.runtime),
                             candidate_state(self.previous, self.run) if committed else self.previous)
            for target, expected in (self.new if committed else self.old).items():
                path = self.vault / target
                self.assertEqual(path.read_bytes() if path.exists() else None, expected)
            receipts = list((self.runtime / "receipts").glob("*.json"))
            self.assertEqual(len(receipts), int(committed))
            if committed:
                import json
                self.assertEqual(json.loads(receipts[0].read_bytes()), self.run)

    def interrupt(self, label, side, action=None):
        replace = os.replace
        seen = []

        def inject(src, dst):
            name = "receipt" if dst.parent.name == "receipts" else dst.name
            seen.append(name)
            if name == label and side == "before":
                raise Crash
            replace(src, dst)
            if name == label:
                raise Crash

        with patch("os.replace", inject), self.assertRaises(Crash):
            (action or self.commit)()
        self.assertEqual(seen.count(label), 1)

    def test_tampered_second_artifact_cleans_private_copies(self):
        second = self.args["artifacts"][1]
        second.staged.write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.commit()
        self.assertFalse(self.pending.exists())
        self.assertEqual(list(self.runtime.glob("copies-*")), [])
        self.assertFalse((self.vault / "daily").exists())
        self.verify(False)
        second.staged.write_bytes(self.new[second.target])
        self.commit()
        self.verify(True)

    def test_prepared_keep_recovery_and_commit(self):
        import json
        snapshot = self.args["selected"][0]
        snapshot["messages"] = [dict(author="user", content="Keep original")]
        source = self.runtime / "snapshots" / ("b"*64 + ".json")
        source.parent.mkdir()
        source.write_text(json.dumps(snapshot), encoding="utf-8")
        ref = dict(source_id="a"*64, snapshot_id="b"*64, locator=0,
                   author="user", quote="Keep original")
        current = dict(action="create", knowledge_id="k", expected_version=None,
                       project="p", kind="fact", status="active", review_status="approved",
                       content="Original knowledge", source_refs=[])
        proposal = dict(current, action="revise", expected_version=1, content="Alternative")
        conflicts = tuple(Conflict(cid, proposal) for cid in ("C", "D"))
        opened = prepare(self.runtime, View(notes={"k": (current,)}),
                         CheckedBatch((), conflicts, (), ""), dict(self.run, run_id="opened"))
        self.old = {a.target: a.staged.read_bytes() for a in opened.artifacts}
        for target, data in self.old.items():
            path = self.vault / target
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        self.assertIn(b"Conflict C (open)", self.old[self.note])
        self.run["run_id"] = "r-test"
        intent = Resolution("C", "k", 1, "keep", ref)
        result = prepare(self.runtime, opened.view, CheckedBatch((), (), (intent,), ""), self.run)
        self.assertEqual(result.view.conflicts["C"].status, "open")
        self.new = {a.target: a.staged.read_bytes() for a in result.artifacts}
        self.args.update(artifacts=result.artifacts,
                         expected={k: digest(v) for k, v in self.old.items()},
                         staged_hashes={k: digest(v) for k, v in self.new.items()})
        self.assertEqual((self.vault / self.note).read_bytes(), self.old[self.note])
        self.interrupt("state.json", "before")
        self.assertEqual((self.vault / self.note).read_bytes(), self.new[self.note])
        self.verify(False)
        self.commit()
        self.verify(True)
        note = (self.vault / self.note).read_text(encoding="utf-8")
        self.assertEqual(note.split("## Conflict")[0], self.old[self.note].decode().split("## Conflict")[0])
        self.assertIn("Conflict C (resolved)", note)
        self.assertNotIn("Proposed closure", note)
        self.assertIn("Decision 2026-01-01 — keep", note)
        self.assertIn(f"(<{source.as_uri()}>)", note)
        self.assertIn("> Keep original", note)
        self.assertIn("Conflict D (open)", note)
        history, summary = self.new[self.day].split(b"## Current open disputes")
        self.assertIn(b"Open conflict C", history)
        self.assertNotIn(b"- C on", summary)
        self.assertIn(b"- D on", summary)

    def test_replace_matrix(self):
        for label in ("pending.json", "k.md", self.day.name, "state.json", "receipt"):
            for side in ("before", "after"):
                with self.subTest(label=label, side=side):
                    self.reset()
                    self.interrupt(label, side)
                    if label == "pending.json":
                        self.assertFalse((self.vault / "daily").exists())
                    self.verify(label == "receipt" or (label == "state.json" and side == "after"))

    def test_rollback_retry(self):
        for side in ("before", "after"):
            with self.subTest(side=side):
                self.reset()
                self.interrupt("state.json", "before")
                self.interrupt("k.md", side, self.recover)
                self.verify(False)

    def test_cleanup_retry(self):
        with patch.object(Session, "_retire", side_effect=Crash), self.assertRaises(Crash):
            self.commit()
        self.assertTrue(self.pending.exists())
        unlink = Path.unlink

        def interrupt(path, **kwargs):
            unlink(path, **kwargs)
            if path.suffix == ".new":
                raise Crash

        with patch.object(Path, "unlink", interrupt), self.assertRaises(Crash):
            self.recover()
        self.assertFalse(self.pending.exists())
        self.verify(True)

    def test_recovery_refuses_damage_before_rollback(self):
        for kind in ("live", "backup", "prepared", "checkpoint", "committed"):
            with self.subTest(kind=kind):
                self.reset()
                self.interrupt("state.json", "after" if kind == "committed" else "before")
                path = {"live": self.vault / self.day, "committed": self.vault / self.day,
                        "backup": next(self.runtime.glob("copies-*/*.old")),
                        "prepared": next(self.runtime.glob("copies-*/1.new")),
                        "checkpoint": self.runtime / "state.json"}[kind]
                path.write_bytes(b'{"last_committed_run_id":"r1","source_fingerprints":{}}')
                before = path.read_bytes()
                with self.assertRaises(ValueError):
                    self.recover()
                self.assertTrue(self.pending.exists())
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual((self.vault / self.note).read_bytes(), self.new[self.note])

    def test_inputs(self):
        for kind in ("missing", "partial", "wrong", "unselected", "empty"):
            with self.subTest(kind=kind):
                self.reset()
                if kind == "missing":
                    self.args["selected"].pop()
                elif kind == "partial":
                    self.args["selected"][1]["complete"] = False
                elif kind == "empty":
                    self.args.update(required=set(), selected=[])
                else:
                    key = "a" if kind == "wrong" else "e"
                    self.run["input_snapshots"] = {key*64: "d"*64}
                with self.assertRaises(ValueError):
                    self.commit()
                self.verify(False)

    def test_invalid_artifacts(self):
        for name in ("knowledge/../x.md", "knowledge/CON.md", "daily/2026-02-30.md",
                     "knowledge/a:b.md", "other/a.md", "tamper", "wrong-run", "baseline"):
            with self.subTest(name=name):
                self.reset()
                artifact = self.args["artifacts"][0]
                if name == "tamper":
                    artifact.staged.write_bytes(b"changed")
                elif name == "baseline":
                    self.args["expected"][self.note] = None
                elif name == "wrong-run":
                    self.args["artifacts"][0] = Artifact(self.runtime / "other", self.note)
                else:
                    target = Path(name)
                    self.args["artifacts"][0] = Artifact(self.runtime / "staging/r1" / target, target)
                    for key in ("expected", "staged_hashes"):
                        mapping = self.args[key]
                        mapping[target] = mapping.pop(self.note)
                with self.assertRaises(ValueError):
                    self.commit()
                self.verify(False)

    def test_unchanged_and_expired(self):
        with self.session() as session:
            pass
        with self.assertRaises(ValueError):
            session.commit(**self.args)
        self.new[self.note] = self.old[self.note]
        self.args["artifacts"][0].staged.write_bytes(self.old[self.note])
        self.args["staged_hashes"][self.note] = self.args["expected"][self.note]
        self.interrupt("state.json", "before")
        self.verify(False)
        self.commit()
        self.verify(True)

    def test_process_lock(self):
        code = """
import sys
from pathlib import Path
from ai_journal.state import locked_state, LockBusy
try:
    with locked_state(Path(sys.argv[1])):
        sys.exit(1)
except LockBusy:
    sys.exit(0)
"""
        replace = os.replace
        attempts = []

        def check(src, dst):
            if dst.name == "k.md":
                subprocess.run([sys.executable, "-B", "-c", code, str(self.runtime)],
                               check=True, timeout=20)
                attempts.append(dst)
            replace(src, dst)

        with patch("os.replace", check):
            self.interrupt("state.json", "before")
            self.verify(False)
        self.assertEqual(len(attempts), 2)
