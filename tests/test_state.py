import json
import os
import subprocess
import sys
import shutil
import uuid
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_journal.source import load_sources
from ai_journal.state import (
    Run, candidate_state, locked_state, read_state, select_changed, validate_run,
)


def success(name, snapshots):
    return Run(run_id=name, status="succeeded", started_at="2026-01-01T00:00Z",
               finished_at="2026-01-01T00:01Z", error=None,
               input_snapshots={s["source_id"]: s["snapshot_id"] for s in snapshots})


PROBE = """
import os, sys
from pathlib import Path
from ai_journal.state import locked_state, LockBusy
try:
    with locked_state(Path(sys.argv[1])):
        if sys.argv[2] == "crash":
            os._exit(42)
except LockBusy:
    sys.exit(23)
"""


class StateTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).parent / uuid.uuid4().hex
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.runtime = root / "runtime"
        self.path = self.runtime / "state.json"
        inputs = root / "input"
        inputs.mkdir()
        self.config = root / "sources.local.json"
        chats = {}
        for key in ("a", "b"):
            chats[key] = dict(path=key+".json", platform="local", project="P", origin_ref=key)
            (inputs / chats[key]["path"]).write_text(json.dumps(dict(
                complete=True, messages=[dict(author="user", content=key)]
            )), encoding="utf-8")
        self.config.write_text(json.dumps(dict(input_root=str(inputs),
            runtime=str(self.runtime), chats=chats)), encoding="utf-8")
        self.inputs = load_sources(self.config)

    def test_relative_runtime_stays_locked_to_original_directory(self):
        runtime_a = self.runtime.resolve()
        runtime_b = runtime_a.parent / "B" / "runtime"
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(runtime_a.parent)
        with locked_state(Path("runtime")) as checkpoint:
            empty = read_state(runtime_a)
            run = success("one", self.inputs)
            with locked_state(runtime_b):
                os.chdir(runtime_b.parent)
                self.assertEqual(read_state(runtime_b), empty)
                checkpoint.commit(empty, run)
                self.assertFalse((runtime_b / "state.json").exists())
                self.assertEqual(read_state(runtime_a), candidate_state(empty, run))

    def test_selection_and_explicit_commit(self):
        with locked_state(self.runtime) as checkpoint:
            empty = read_state(self.runtime)
            selected = select_changed(empty, reversed(self.inputs))
            self.assertEqual(selected, sorted(self.inputs, key=lambda s: s["source_id"]))
            run = success("one", selected)
            expected = candidate_state(empty, run)
            self.assertEqual(empty["source_fingerprints"], {})
            self.assertFalse(self.path.exists())
            self.assertEqual(select_changed(empty, selected), selected)
            checkpoint.commit(empty, run)
            old = read_state(self.runtime)
            self.assertEqual(old, expected)
            self.assertEqual(select_changed(old, selected), [])
            chat = self.config.parent / "input" / "a.json"
            chat.write_text('{"complete":true,"messages":[]}', encoding="utf-8")
            changed = select_changed(old, load_sources(self.config))
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0]["messages"], [])
            second = success("two", changed)
            checkpoint.commit(old, second)
            self.assertEqual(read_state(self.runtime)["source_fingerprints"],
                             run["input_snapshots"] | second["input_snapshots"])
            with self.assertRaises(RuntimeError):
                checkpoint.commit(old, success("stale", selected))

    def test_invalid_inputs(self):
        a, b = self.inputs
        for item in (a, dict(b, complete=False), dict(b, allowed=False),
                     dict(b, fingerprint="f"*64)):
            with self.assertRaises(ValueError):
                select_changed(read_state(self.runtime), [a, item])

    def test_invalid_state(self):
        for data in (b"{", b"null", b"{}", b"\xff",
                     b'{"last_committed_run_id":null,"source_fingerprints":{"x":"y"}}',
                     b'{"last_committed_run_id":null,"source_fingerprints":{},'
                     b'"source_fingerprints":{}}'):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                read_state(self.runtime)
            self.assertEqual(self.path.read_bytes(), data)

    def test_failed_processing_publish_and_retry(self):
        with locked_state(self.runtime) as checkpoint:
            checkpoint.commit(read_state(self.runtime), success("one", self.inputs[:1]))
            old = read_state(self.runtime)
            original = self.path.read_bytes()
            selected = select_changed(old, self.inputs)
            run = success("two", selected)
            for incomplete in (dict(run, status="failed", error="IOError"),
                               dict(run, status="running", finished_at=None)):
                validate_run(incomplete)
                with self.assertRaises(ValueError):
                    checkpoint.commit(old, incomplete)
            self.assertEqual(self.path.read_bytes(), original)
            for method in ("fsync", "replace"):
                with patch("ai_journal.state.os."+method, side_effect=OSError):
                    with self.assertRaises(OSError):
                        checkpoint.commit(old, run)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(select_changed(read_state(self.runtime), self.inputs), selected)
            checkpoint.commit(old, run)
            self.assertEqual(select_changed(read_state(self.runtime), self.inputs), [])
        with self.assertRaises(RuntimeError):
            checkpoint.commit(read_state(self.runtime), success("three", []))

    def test_invalid_run(self):
        run = success("one", self.inputs)
        for change in (dict(run_id=" "), dict(status="failed"), dict(error="oops"),
                       dict(started_at="2026-01-01T00:00"), dict(finished_at=None)):
            with self.assertRaises(ValueError):
                validate_run(run | change)

    def probe(self, mode, expected):
        result = subprocess.run([sys.executable, "-c", PROBE, str(self.runtime), mode],
                                timeout=15, capture_output=True)
        self.assertEqual(result.returncode, expected, result.stderr)

    def test_process_lock(self):
        with locked_state(self.runtime):
            self.probe("try", 23)
            self.probe("try", 23)
        self.probe("try", 0)

    def test_process_death(self):
        self.probe("crash", 42)
        self.assertTrue((self.runtime / "state.lock").exists())
        self.probe("try", 0)
