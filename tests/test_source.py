import hashlib
import json
import shutil
import subprocess
import sys
import uuid
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ai_journal.source import load_sources


class SourceTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).parent / uuid.uuid4().hex
        base.mkdir()
        self.addCleanup(shutil.rmtree, base)
        self.root = base / "input"
        self.root.mkdir()
        self.config = base / "sources.local.json"
        self.directory = base / "runtime" / "snapshots"
        self.file = self.root / "demo.json"
        self.entry = dict(path=self.file.name, platform="local", project="P", origin_ref="1")
        self.settings = dict(input_root=str(self.root), runtime=str(self.directory.parent),
                             chats={"demo": self.entry})
        self.messages = [dict(author="user", content="Hello"),
                         dict(author="assistant", content="Hi", message_id="2", timestamp="2026")]
        self.chat = dict(complete=True, messages=self.messages)
        self.save()

    def save(self):
        self.config.write_text(json.dumps(self.settings), encoding="utf8")
        self.file.write_text(json.dumps(self.chat), encoding="utf8")

    def load(self):
        snapshot, = load_sources(self.config)
        return snapshot

    def path(self, snapshot):
        return self.directory / (snapshot["snapshot_id"] + ".json")

    def test_allowlist_and_locators(self):
        (self.root / "other.json").write_bytes(b"bad")
        snap = self.load()
        data = self.path(snap).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), snap["snapshot_id"])
        self.assertEqual(snap["snapshot_id"], snap["fingerprint"])
        stored = json.loads(data)
        self.assertEqual(stored["source_id"], snap["source_id"])
        for original, msg in zip(self.messages, snap["messages"], strict=True):
            found = stored["messages"][msg["locator"]]
            for key in ("author", "content", "message_id", "timestamp"):
                self.assertEqual(key in original, key in found)
                self.assertEqual(original.get(key), found.get(key))

    def reject_before_read(self, name):
        self.entry["path"] = name
        self.save()
        with patch.object(Path, "open", autospec=True, side_effect=Path.open) as opened:
            with self.assertRaises((ValueError, OSError)):
                self.load()
            opened.assert_called_once_with(self.config, "rb")

    def test_paths(self):
        for path in (str(self.file), "/a", "../outside", r"..\a", r"C:\a", "C:a", "folder/C:a",
                     r"\\host\share\a", r"\a", "demo.json:stream", "NUL", "folder"):
            with self.subTest(path=path):
                self.reject_before_read(path)

    def test_link(self):
        try:
            (self.root / "link").symlink_to(self.config)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        self.reject_before_read("link")

    @unittest.skipUnless(sys.platform == "win32", "Windows junction fixture")
    def test_native_handle_path_and_rejection_of_real_junction(self):
        from ai_journal import source

        outside = self.root.parent / "synthetic-control"
        outside.mkdir()
        control = outside / "control.json"
        control.write_bytes(self.file.read_bytes())
        junction = self.root / "junction"
        create = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True, timeout=10,
        )
        if create.returncode:
            self.skipTest("Windows could not create the synthetic junction")
        self.addCleanup(junction.rmdir)
        self.assertTrue(junction.is_junction())
        with (junction / control.name).open("rb") as handle:
            self.assertEqual(source._opened_path(handle.fileno()).parts, control.resolve().parts)
        self.reject_before_read("junction/" + control.name)

    def test_config(self):
        for value in ({}, [], {"demo": {}}, {"demo": dict(self.entry, project=1)}):
            self.settings["chats"] = value
            self.save()
            with self.assertRaises(ValueError):
                self.load()

    def test_mixed_batch(self):
        self.settings["chats"]["other"] = dict(self.entry, path="second.json")
        self.save()
        second = self.root / "second.json"
        with self.assertRaises(FileNotFoundError):
            self.load()
        self.assertFalse(self.directory.exists())
        for data in (b"\xff", b"{", b"[]", b'{"messages":[]}',
                     b'{"complete":false,"messages":[]}', b'{"complete":1,"messages":[]}',
                     b'{"complete":true,"messages":{}}',
                     b'{"complete":false,"complete":true,"messages":[]}',
                     *(json.dumps(dict(complete=True, messages=[item])).encode()
                       for item in ({}, None, dict(author="", content=""),
                                    dict(author="A", content=5),
                                    dict(author="A", content="", timestamp=None)))):
            with self.subTest(data=data):
                second.write_bytes(data)
                with self.assertRaises(ValueError):
                    load_sources(self.config)
                self.assertFalse(self.directory.exists())

    def test_input_size_checked_with_bounded_read_before_parsing(self):
        from ai_journal import source

        path = self.root / "bounded.json"
        exact = b'{"complete":true,"messages":[]}'
        path.write_bytes(exact)
        with patch.object(source, "_MAX_INPUT_BYTES", len(exact), create=True):
            with patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
                self.assertEqual(source._read(path), {"complete": True, "messages": []})
                with path.open("ab") as stream:
                    stream.write(b" ")
                with self.assertRaisesRegex(ValueError, "size limit"):
                    source._read(path)

    def test_excessively_nested_json_is_an_input_error(self):
        depth = sys.getrecursionlimit() + 100
        self.file.write_text(
            '{"complete":true,"messages":' + "[" * depth + "]" * depth + "}",
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            self.load()
        parser_error = RecursionError("parser nesting limit")
        with patch("ai_journal.source.json.loads", side_effect=[self.settings, parser_error]):
            with self.assertRaisesRegex(ValueError, "JSON nesting") as error:
                self.load()
        self.assertIs(error.exception.__cause__, parser_error)
        self.assertFalse(self.directory.exists())

    def test_empty_and_distinct_sources(self):
        self.messages.clear()
        self.settings["chats"]["other"] = dict(self.entry, path="b.json")
        self.save()
        (self.root / "b.json").write_bytes(self.file.read_bytes())
        first, second = load_sources(self.config)
        self.assertEqual(first["messages"], [])
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])

    def test_repeat_and_edit(self):
        first = self.load()
        self.file.write_text(json.dumps(self.chat, indent=4, sort_keys=True), encoding="utf8")
        self.assertEqual(first, self.load())
        self.assertEqual(list(self.directory.iterdir()), [self.path(first)])
        self.messages[0]["content"] = "Edited"
        self.save()
        second = self.load()
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertNotEqual(first["messages"][0]["fingerprint"], second["messages"][0]["fingerprint"])
        self.assertEqual(first["messages"][1], second["messages"][1])
        self.assertEqual(json.loads(self.path(first).read_bytes())["messages"], first["messages"])

    def test_conflict(self):
        path = self.path(self.load())
        path.write_bytes(b"conflict")
        with self.assertRaises(FileExistsError):
            self.load()
        self.assertEqual(path.read_bytes(), b"conflict")

    def test_recovery(self):
        for operation in ("fsync", "link"):
            with patch("ai_journal.source.os." + operation, side_effect=OSError):
                with self.assertRaises(OSError):
                    self.load()
            self.assertEqual(list(self.directory.iterdir()), [])
        self.assertTrue(self.path(self.load()).is_file())

    def test_concurrent_retries(self):
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(load_sources, [self.config] * 8))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(list(self.directory.iterdir()), [self.path(results[0][0])])
