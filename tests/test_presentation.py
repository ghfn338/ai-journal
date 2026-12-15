"""Regression checks for an Obsidian projection, with a real canonical read."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote

from ai_journal import presentation, storage
from ai_journal.validate import Conflict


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
        self.ref = dict(source_id="a" * 64, snapshot_id="b" * 64, locator=1, author="user",
                        quote="A user quote")
        (self.runtime / "snapshots" / ("b" * 64 + ".json")).write_text("{}", encoding="utf-8")
        self.view = storage.View(notes={
            "K-A": (self.operation("K-A", "Repeatable title."),),
            "K-B": (self.operation("K-B", "repeatable title.", project="Project Two"),),
        })
        stored = self.operation("K-A", "An unresolved schedule", action="conflict")
        self.view.conflicts["C-1"] = Conflict("C-1", stored)
        (self.runtime / "state.json").write_bytes(b"{}")
        self.write_canonical()

    def operation(self, key, content, *, project="Project One", action="create"):
        return dict(
            action=action, knowledge_id=key, expected_version=None if action == "create" else 1,
            project=project, kind="fact", status="user_report",
            review_status="needs_review" if action == "conflict" else "unreviewed",
            content=content, source_refs=[self.ref],
        )

    def write_canonical(self):
        for key in self.view.notes:
            (self.vault / "knowledge" / f"{key}.md").write_bytes(
                storage._note(self.runtime, self.view, key).encode("utf-8")
            )
        change = ""
        if len(self.view.notes["K-A"]) > 1:
            change = f"\n\n- revise K-A v2 — {self.view.notes['K-A'][-1]['content']}"
        day = ("# 2026-12-15\n\n## Run R1\n\n- create K-A v1 — Repeatable title.\n\n"
               "- create K-B v1 — repeatable title.\n\n- Open conflict C-1 on K-A — An unresolved schedule"
               f"{change}\n\n## Current open disputes\n\n- C-1 on K-A — An unresolved schedule\n")
        (self.vault / "daily" / "2026-12-15.md").write_bytes(day.encode("utf-8"))

    def revise(self, content):
        self.view.notes["K-A"] = (self.view.notes["K-A"][0], self.operation("K-A", content, action="revise"))
        self.view.conflicts.clear()
        self.write_canonical()

    def publish(self, **options):
        return presentation.publish(self.runtime, self.vault, self.output, **options)

    def files(self):
        return {path.relative_to(self.root): path.read_bytes()
                for base in (self.runtime, self.vault) for path in base.rglob("*")
                if path.is_file() and path.name != "state.lock"}

    def versions(self):
        return {path for path in (self.output / presentation._VIEW).iterdir() if not path.name.startswith(".")}

    def test_titles_links_idempotence_and_ownership(self):
        before = self.files()
        home = self.publish()
        active, = self.versions()
        notes = list((active / "Знания").glob("*.md"))
        self.assertEqual({note.stem.casefold() for note in notes},
                         {"repeatable title", "repeatable title (2)"})
        self.assertEqual(len(list((active / "Проекты").glob("*.md"))), 2)
        old_home = home.read_bytes()
        self.assertRegex(old_home.decode(), r"сформировано \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")
        for page in [home, *active.rglob("*.md")]:
            content = page.read_text(encoding="utf-8")
            self.assertNotRegex(content, r"(?m)^# ")
            for url in re.findall(r"\]\(([^<\s)]+)\)", content):
                target = (page.parent / unquote(url)).resolve()
                self.assertTrue(target.is_relative_to(self.output), url)
                self.assertTrue(target.is_file(), url)
        rendered = "\n".join(note.read_text(encoding="utf-8") for note in notes)
        self.assertIn("> [!warning] Открытый конфликт", rendered)
        self.assertIn("> [!info]- Технические сведения", rendered)
        self.assertIn("b" * 64, rendered)
        daily, = (active / "Дневники").glob("*.md")
        self.assertIn("## Новые знания", daily.read_text(encoding="utf-8"))
        self.assertEqual(self.publish(), home)
        self.assertEqual(home.read_bytes(), old_home)
        self.assertEqual(self.versions(), {active})
        self.assertEqual(self.files(), before)
        home.write_text("User home page", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "не принадлежит"):
            self.publish(prune=True)
        self.assertEqual(home.read_text(encoding="utf-8"), "User home page")
        self.assertEqual(self.versions(), {active})

    def test_pending_transaction_does_not_publish_or_recover(self):
        home = self.publish()
        before, generations = home.read_bytes(), self.versions()
        (self.runtime / "pending.json").write_bytes(b"pending transaction")
        canonical = self.files()
        with self.assertRaisesRegex(ValueError, "Незавершённая транзакция"):
            self.publish(prune=True)
        self.assertEqual(home.read_bytes(), before)
        self.assertEqual(self.versions(), generations)
        self.assertEqual(self.files(), canonical)

    def test_index_failure_preserves_old_set_and_retry_reuses_complete_set(self):
        home = self.publish()
        old_index = home.read_bytes()
        old, = self.versions()
        long_title = "A long statement about a prior selection that is superseded by SQLite."
        self.revise(long_title)
        canonical = self.files()
        with patch.object(presentation, "_replace", side_effect=OSError("simulated publication failure")):
            with self.assertRaisesRegex(OSError, "simulated publication failure"):
                self.publish(prune=True)
        published, = self.versions() - {old}
        self.assertEqual(home.read_bytes(), old_index)
        self.assertEqual(self.files(), canonical)
        self.publish()
        self.assertEqual(self.versions(), {old, published})
        self.assertIn(published.name, home.read_text(encoding="utf-8"))
        self.assertEqual(self.files(), canonical)
        text = "\n".join(note.read_text(encoding="utf-8") for note in (published / "Знания").glob("*.md"))
        self.assertIn("### Версия 1", text)
        self.assertIn(long_title, text)
        shortened, = (file for file in (published / "Знания").glob("*.md") if "SQLite" in file.stem)
        self.assertIn("…", shortened.stem)
        self.assertNotIn("?", shortened.stem)

    def test_prune_keeps_user_files_and_modified_generation(self):
        home = self.publish()
        modified, = self.versions()
        user_note = modified / "Знания" / "User note.md"
        user_note.write_text("Keep me", encoding="utf-8")
        self.revise("Revision two")
        self.publish()
        clean, = self.versions() - {modified}
        self.revise("Revision three")
        self.publish()
        active, = self.versions() - {modified, clean}
        untouched = self.output / presentation._VIEW / "User directory"
        untouched.mkdir()
        (untouched / "unowned.md").write_text("Keep me too", encoding="utf-8")
        canonical = self.files()
        self.publish(prune=True)
        self.assertFalse(clean.exists())
        self.assertEqual(self.versions(), {modified, untouched, active})
        self.assertEqual(user_note.read_text(encoding="utf-8"), "Keep me")
        self.assertTrue((untouched / "unowned.md").is_file())
        self.assertIn(active.name, home.read_text(encoding="utf-8"))
        self.assertEqual(self.files(), canonical)


if __name__ == "__main__":
    unittest.main()
