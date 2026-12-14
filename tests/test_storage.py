from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4
import unittest
from unittest.mock import patch

from ai_journal.storage import View, prepare
from ai_journal.validate import CheckedBatch, Conflict, Resolution


def reference(text):
    return dict(source_id="source", snapshot_id=text, locator=7, author="user", quote=text)


def operation(text="A", action="create"):
    return dict(action=action, knowledge_id="K-1", project="Test", kind="decision",
                content=text, expected_version=None if action == "create" else 1,
                status="user_decision", review_status="unreviewed", source_refs=[reference(text)])


def batch(*ops, conflicts=(), intents=()):
    return CheckedBatch(ops, conflicts, intents, "")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.gettempdir()) / ("storage-" + uuid4().hex)
        self.base.mkdir()
        self.addCleanup(shutil.rmtree, self.base)
        self.root = self.base / "тест #1"
        self.root.mkdir()
        self.run_info = dict(run_id="r1", started_at="2026-01-02T00:10:00+05:00",
                             status="running", input_snapshots={}, finished_at=None, error=None)

    def stage(self, view, checked, rid="r1"):
        return prepare(self.root, view, checked, dict(self.run_info, run_id=rid))

    def test_history_and_daily(self):
        live = self.base / "vault" / "knowledge" / "K-1.md"
        live.parent.mkdir(parents=True)
        state = self.root / "state.json"
        for path in (live, state):
            path.write_bytes(b"original")
        old = self.stage(View(), batch(operation())).view
        update = batch(operation("B", "revise"))
        inputs = deepcopy((old, update))
        new = self.stage(old, update, "r2")
        self.assertEqual(inputs, (old, update))
        self.assertEqual(new, self.stage(old, update, "r2"))
        self.assertEqual(new, self.stage(new.view, update, "r2"))
        note, daily = new.artifacts
        self.assertEqual(note.target, Path("knowledge/K-1.md"))
        self.assertEqual(daily.target, Path("daily/2026-01-02.md"))
        content = note.staged.read_text(encoding="utf-8")
        self.assertLess(content.index("Current v2"), content.index("### v1"))
        for text in ("A", "B"):
            self.assertIn((self.root / "snapshots" / f"{text}.json").as_uri(), content)
            self.assertIn("> " + text, content)
        report = daily.staged.read_text(encoding="utf-8")
        for rid in ("r1", "r2"):
            self.assertEqual(report.count("## Run " + rid), 1)
        for path in (live, state):
            self.assertEqual(path.read_bytes(), b"original")

    def test_conflict_and_decision(self):
        old = self.stage(View(), batch(operation())).view
        conflict = Conflict("C", operation("B", "conflict"))
        opened = self.stage(old, batch(conflicts=(conflict,)), "r2")
        self.assertEqual(opened.view.notes, old.notes)
        with self.assertRaises(ValueError):
            self.stage(opened.view, batch(operation("B", "revise")), "bad")
        intent = Resolution("C", "K-1", 1, "keep", reference("keep"))
        decision = batch(intents=(intent, intent))
        result = self.stage(opened.view, decision, "r3")
        self.assertFalse(opened.view.close_intents)
        self.assertEqual(result.view.conflicts["C"].status, "open")
        text = result.artifacts[0].staged.read_text(encoding="utf-8")
        self.assertEqual(text.count("keep.json"), 1)
        for value in ("Current v1", "> A", "Conflict C", "> B", "Locator: 7", "Author: user"):
            self.assertIn(value, text)
        self.assertFalse(self.stage(result.view, decision, "r4").artifacts)

    def test_historical_replay(self):
        initial = batch(operation())
        first = self.stage(View(), initial)
        update = batch(operation("B", "revise"))
        latest = self.stage(first.view, update, "r2")
        before = {a.staged: a.staged.read_bytes() for a in first.artifacts + latest.artifacts}
        replay = self.stage(latest.view, initial)
        self.assertEqual(replay.view, latest.view)
        self.assertFalse(replay.artifacts)
        self.assertEqual(latest, self.stage(latest.view, update, "r2"))
        with self.assertRaises(ValueError):
            self.stage(latest.view, batch(operation("changed")))
        with self.assertRaises(ValueError):
            prepare(self.root, latest.view, initial, dict(self.run_info, input_snapshots={"s": "new"}))
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        for rid, checked in (("r1", initial), ("r2", update)):
            dest = self.root / "staging" / rid
            shutil.rmtree(dest)
            self.assertFalse(self.stage(latest.view, checked, rid).artifacts)
            self.assertFalse(dest.exists())

    def test_prior_dispute_in_next_daily(self):
        old = self.stage(View(), batch(operation())).view
        conflict = Conflict("C", operation("B", "conflict"))
        opened = self.stage(old, batch(conflicts=(conflict,)), "r2")
        self.run_info["started_at"] = "2026-01-03T00:10:00+05:00"
        new = self.stage(opened.view, batch(dict(operation(), knowledge_id="K-2")), "r3")
        report = new.artifacts[-1].staged.read_text(encoding="utf-8")
        self.assertIn("## Current open disputes", report)
        self.assertIn("C on [K-1](../knowledge/K-1.md)", report)
        self.assertNotIn("Open conflict", report)
        self.assertNotIn("## Run r2", report)

    def test_pending_keep_cannot_authorize_revision(self):
        old = self.stage(View(), batch(operation())).view
        conflict = Conflict("C", operation("B", "conflict"))
        opened = self.stage(old, batch(conflicts=(conflict,)), "r2").view
        keep = Resolution("C", "K-1", 1, "keep", reference("keep"))
        pending = self.stage(opened, batch(intents=(keep,)), "r3").view
        before = deepcopy(pending)
        change = operation("B", "revise")
        with self.assertRaises(ValueError):
            self.stage(pending, batch(change, intents=(keep,)), "bad")
        self.assertEqual(before, pending)
        self.assertFalse((self.root / "staging/bad").exists())
        revise = Resolution("C", "K-1", 1, "revise", reference("revise"))
        accepted = self.stage(opened, batch(change, intents=(revise,)), "r4")
        self.assertEqual(accepted.view.notes["K-1"][-1], change)

    def test_no_events(self):
        old = self.stage(View(), batch(operation())).view
        for checked in (batch(), batch(operation("A", "unchanged"))):
            result = self.stage(old, checked, "r2")
            self.assertEqual(result.view, old)
            self.assertFalse(result.artifacts)
        failed = dict(self.run_info, status="failed", error="failure")
        self.assertEqual(prepare(self.root, View(), batch(operation()), failed).view, View())

    def test_invalid_versions(self):
        for checked in (batch(operation("B", "revise")), batch(operation(), operation())):
            with self.assertRaises(ValueError):
                self.stage(View(), checked)
        self.assertFalse((self.root / "staging").exists())

    def test_guard(self):
        for bad in ("../K", "C:\\K", "CON.txt", "LPT1", "a.", ".."):
            with self.assertRaises(ValueError):
                self.stage(View(), batch(dict(operation(), knowledge_id=bad)))
            with self.assertRaises(ValueError):
                self.stage(View(), batch(operation()), bad)
        with patch.object(Path, "is_junction", lambda p: p.name == "staging"):
            with self.assertRaises(ValueError):
                self.stage(View(), batch(operation()))
        self.assertFalse((self.root / "staging").exists())

    def test_retry(self):
        original = Path.write_bytes

        def interrupted(path, data):
            if path.parent.name == "daily":
                raise OSError("interrupted")
            return original(path, data)

        with patch.object(Path, "write_bytes", interrupted), self.assertRaises(OSError):
            self.stage(View(), batch(operation()))
        self.assertFalse((self.root / "staging/r1").exists())
        self.assertEqual(len(self.stage(View(), batch(operation())).artifacts), 2)
