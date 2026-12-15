"""Regression checks for the permanent reading vault and interrupted publication."""

from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote

from ai_journal import catalog, presentation, publication, storage
from ai_journal.validate import CheckedBatch, Conflict


class PresentationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.runtime, self.vault, self.output = (self.root / name for name in ("runtime", "vault", "reading"))
        self.runtime.mkdir()
        (self.runtime / "snapshots").mkdir()
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / "daily").mkdir()
        self.ref = dict(source_id="a" * 64, snapshot_id="b" * 64, locator=1, author="user", quote="User quote")
        (self.runtime / "snapshots" / ("b" * 64 + ".json")).write_text("{}", encoding="utf-8")
        self.view = storage.View(notes={
            "K-A": (self.operation("K-A", "Repeatable title."),),
            "K-B": (self.operation("K-B", "repeatable title."),),
            "K-C": (self.operation("K-C", "Oil log", project=catalog.PERSONAL),),
        })
        stored = self.operation("K-A", "An unresolved schedule", action="conflict")
        self.view.conflicts["C-1"] = Conflict("C-1", stored)
        (self.runtime / "state.json").write_bytes(b"{}")
        self.output.mkdir()
        (self.output / ".obsidian").mkdir()
        (self.output / ".obsidian" / "app.json").write_text('{"readableLineLength":false}')
        (self.output / "My note.md").write_text("User note")
        self.write_canonical()

    def operation(self, key, content, *, project="Bench project", action="create"):
        return dict(action=action, knowledge_id=key, expected_version=None if action == "create" else 1,
                    project=project, kind="fact", status="user_report",
                    review_status="needs_review" if action == "conflict" else "unreviewed",
                    content=content, source_refs=[self.ref])

    def write_canonical(self):
        for key in self.view.notes:
            (self.vault / "knowledge" / f"{key}.md").write_bytes(
                storage._note(self.runtime, self.view, key).encode("utf-8")
            )
        change = ""
        if len(self.view.notes["K-A"]) > 1:
            change = f"\n\n- revise K-A v2 — {self.view.notes['K-A'][-1]['content']}"
        day = ("# 2026-12-15\n\n## Run R1\n\n- create K-A v1 — Repeatable title.\n\n"
               "- create K-B v1 — repeatable title.\n\n- create K-C v1 — Oil log\n\n"
               f"- Open conflict C-1 on K-A — An unresolved schedule{change}\n\n"
               "## Current open disputes\n\n- C-1 on K-A — An unresolved schedule\n")
        (self.vault / "daily" / "2026-12-15.md").write_bytes(day.encode("utf-8"))

    def revise(self, content):
        self.view.notes["K-A"] = (self.view.notes["K-A"][0], self.operation("K-A", content, action="revise"))
        self.view.conflicts.clear()
        self.write_canonical()

    def publish(self):
        return presentation.publish(self.runtime, self.vault, self.output)

    def journal(self):
        identity = sha256(str(self.output).casefold().encode("utf-8")).hexdigest()
        return publication.Publication(self.output, self.runtime / "presentation" / identity)

    def files(self, root):
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def test_layout_links_stable_names_and_idempotence(self):
        canonical = self.files(self.vault)
        home = self.publish()
        first = self.files(self.output)
        notes = list((self.output / "Проекты" / "Bench project" / "Без категории").glob("*.md"))
        self.assertEqual({note.stem.casefold() for note in notes},
                         {"repeatable title", "repeatable title (2)"})
        self.assertTrue((self.output / "Личные знания" / "Без категории" / "Oil log.md").is_file())
        self.assertEqual(self.publish(), home)
        self.assertEqual(self.files(self.output), first)
        for page in self.output.rglob("*.md"):
            content = page.read_text(encoding="utf-8")
            self.assertNotRegex(content, r"(?m)^# ")
            for url in re.findall(r"\]\(([^<\s)]+)\)", content):
                link = (page.parent / unquote(url)).resolve()
                self.assertTrue(link.is_relative_to(self.output) and link.is_file(), url)
        self.assertIn("> [!warning] Открытый конфликт", (self.output / "Требует внимания.md").read_text("utf-8"))
        day = (self.output / "Дневник" / "2026-12-15.md").read_text("utf-8")
        self.assertIn("Oil log", day)
        self.assertIn("Repeatable title", day)
        self.assertEqual(self.files(self.vault), canonical)
        self.revise("A different current value")
        self.publish()
        self.assertEqual(set(notes), set(notes[0].parent.glob("*.md")))
        self.assertEqual((self.output / "My note.md").read_text(), "User note")
        self.assertEqual((self.output / ".obsidian" / "app.json").read_text(), '{"readableLineLength":false}')

    def test_canonical_pending_and_edited_generated_page_are_preserved(self):
        out = self.publish()
        (self.runtime / "pending.json").write_bytes(b"pending transaction")
        before = self.files(self.output)
        with self.assertRaisesRegex(ValueError, "Незавершённая транзакция"):
            self.publish()
        self.assertEqual((self.runtime / "pending.json").read_bytes(), b"pending transaction")
        self.assertEqual(self.files(self.output), before)
        (self.runtime / "pending.json").unlink()
        out.write_text("Manual change")
        self.revise("New knowledge")
        with self.assertRaisesRegex(ValueError, "изменённый файл"):
            self.publish()
        self.assertEqual(out.read_text(), "Manual change")

    def test_failure_before_commit_rolls_back_without_touching_user_files(self):
        self.publish()
        before = self.files(self.output)
        self.revise("Revision two")
        canonical = self.files(self.vault)
        actual = publication._replace
        output = self.output
        writes = []

        def fail_second(path, data, expected):
            if path.is_relative_to(output):
                writes.append(path)
                if len(writes) == 2:
                    raise OSError("interrupted")
            actual(path, data, expected)

        with patch.object(publication, "_replace", side_effect=fail_second), self.assertRaisesRegex(OSError, "interrupted"):
            self.publish()
        journal = self.journal()
        self.assertTrue(journal.pending.is_file())
        self.assertNotEqual(self.files(self.output), before)
        journal.recover()
        journal.recover()
        self.assertEqual(self.files(self.output), before)
        self.assertEqual(self.files(self.vault), canonical)
        self.publish()
        self.assertFalse(journal.pending.exists())
        self.assertNotEqual(self.files(self.output), before)

    def test_recovery_stops_when_a_touched_page_was_edited(self):
        self.publish()
        self.revise("Revision two")
        actual = publication._replace
        writes = []

        def interrupt_after_first(path, data, expected):
            actual(path, data, expected)
            if path.is_relative_to(self.output):
                writes.append(path)
                raise OSError("after first page")

        with patch.object(publication, "_replace", side_effect=interrupt_after_first):
            with self.assertRaisesRegex(OSError, "after first page"):
                self.publish()
        touched, = writes
        touched.write_text("User edit after interruption")
        before = self.files(self.output)
        journal = self.journal()
        with self.assertRaisesRegex(ValueError, "изменён после прерывания"):
            journal.recover()
        self.assertTrue(journal.pending.is_file())
        self.assertEqual(self.files(self.output), before)

    def test_failure_after_commit_keeps_new_pages(self):
        self.publish()
        self.revise("Revision two")
        with patch.object(publication.Publication, "_retire", side_effect=OSError("post-commit")):
            with self.assertRaisesRegex(OSError, "post-commit"):
                self.publish()
        journal = self.journal()
        self.assertTrue(journal.pending.is_file())
        new = self.files(self.output)
        journal.recover()
        self.assertEqual(self.files(self.output), new)
        self.assertFalse(journal.pending.exists())

    def test_full_rebuild_restores_a_lost_set_in_the_same_vault(self):
        home = self.publish()
        journal = self.journal()
        inventory = journal.current()
        with self.assertRaisesRegex(ValueError, "изменённый файл"):
            presentation.publish(self.runtime, self.vault, self.output, rebuild=True)
        self.assertEqual(journal.current(), inventory)
        for name in inventory["files"]:
            (self.output / name).unlink()
        self.assertEqual(presentation.publish(self.runtime, self.vault, self.output, rebuild=True), home)
        self.assertTrue(home.is_file())
        self.assertEqual(journal.current()["files"].keys(), inventory["files"].keys())
        self.assertEqual((self.output / "My note.md").read_text(), "User note")
        self.assertTrue((self.output / ".obsidian" / "app.json").is_file())

    def test_organized_names_stick_and_pending_items_do_not_join_catalog(self):
        view = storage.View()
        first = dict(self.operation("K-A", "Old value"), title="Stable subject",
                     category="Systems", placement="assigned")
        second = dict(self.operation("K-B", "Other value"), title="Stable subject",
                      category="Systems", placement="assigned")
        uncertain = dict(self.operation("K-C", "Unknown scope"), title="Unclear work",
                         category="Systems", placement="needs_review")
        storage._merge(view, CheckedBatch((first, second, uncertain), (), (), ""),
                       "2026-12-15T12:00:00+03:00")
        self.assertEqual(view.topics["K-A"]["filename"], "Stable subject")
        self.assertEqual(view.topics["K-B"]["filename"], "Stable subject (2)")
        storage._merge(view, CheckedBatch((self.operation("K-A", "New value", action="revise"),), (), (), ""),
                       "2026-12-16T12:00:00+03:00")
        self.assertEqual(view.topics["K-A"]["filename"], "Stable subject")
        text = storage._note(self.runtime, view, "K-A")
        loaded = storage.View()
        storage._read_note(self.runtime, loaded, "K-A", text)
        self.assertEqual(loaded.topics["K-A"], view.topics["K-A"])
        pages = presentation._Pages(self.runtime, self.vault, view).render()
        self.assertIn("Unclear work", pages["Требует внимания.md"].decode())
        self.assertNotIn("Unclear work", pages["Проекты/Bench project.md"].decode())
        self.assertIn("New value", pages["Проекты/Bench project/Systems/Stable subject.md"].decode())


if __name__ == "__main__":
    unittest.main()
