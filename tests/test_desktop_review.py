"""Offline checks for explicit decisions on an already committed proposal."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_journal import desktop_review, presentation, source, state, storage
from ai_journal.__main__ import main as update
from ai_journal.desktop_matching import KnowledgeIndex, resolved_grounds
from ai_journal.validate import ValidationRejection, saved_sources, validate_batch


class ManualReview(unittest.TestCase):
    initial = "Стенд испытаний отключается при 60 °C."
    pending = "Решили поднять порог стенда до 65 °C."

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        folder = Path(scratch.name).resolve()
        self.root = folder / "app"
        self.root.mkdir()
        self.host = folder / "Obsidian"
        (self.host / ".obsidian").mkdir(parents=True)
        self.base, self.output, _ = desktop_review.desktop_layout(self.root, str(self.host))
        self.runtime, self.canonical = self.base / "runtime", self.base / "canonical"
        self.canonical.mkdir(parents=True)
        self.chat = folder / "chat.json"
        self.config = folder / "sources.json"
        self.config.write_text(json.dumps({"input_root": str(folder), "runtime": str(self.runtime),
            "chats": {"test": {"path": self.chat.name, "project": "Стенд", "platform": "synthetic",
                                "origin_ref": "synthetic:stand"}}}), encoding="utf-8")
        self.calls = 0
        self.ingest(self.initial, "Порог стенда", placement="assigned")
        self.ingest(self.pending, "Порог стенда", placement="needs_review")
        self.key = self.request("list")["items"][0]["id"]
        self.detail = self.request("detail", id=self.key)
        self.original_checkpoint = state.read_state(self.runtime)

    def ingest(self, text, title, *, placement, quote=None, routed=None, prefix=None):
        messages = [{"author": "user", "content": text}]
        if prefix is not None:
            messages.insert(0, {"author": "user", "content": prefix})
        self.chat.write_text(json.dumps({"complete": True, "messages": messages}), encoding="utf-8")
        test = self

        class Stub:
            def propose(self, snapshots, _):
                test.calls += 1
                snap, = snapshots
                ref = {"source_id": snap["source_id"], "snapshot_id": snap["snapshot_id"],
                       "locator": len(messages) - 1, "author": "user", "quote": quote or text}
                return {"operations": [{"action": "create", "knowledge_id": None, "expected_version": None,
                        "kind": "decision", "status": "user_decision", "review_status": "unreviewed",
                        "content": text, "title": title, "category": "Испытания", "placement": placement,
                        "source_refs": [ref]}], "summary": ""}

        status = update(["update", "--config", str(self.config), "--vault", str(self.canonical)],
                        adapter=Stub(), review_proposal=routed)
        self.assertEqual(status, 0)

    def request(self, action, **kwargs):
        return desktop_review.execute(self.root, dict(scope="desktop", host_vault=str(self.host),
                                                      action=action, **kwargs))

    def decide(self, choice, **kwargs):
        return self.request("decide", id=self.key, ticket=self.detail["ticket"], choice=choice, **kwargs)

    def view(self):
        return storage.read_view(self.runtime, self.canonical)[0]

    def test_accept_leave_and_repeat_preserve_sources_and_publish_without_model(self):
        self.assertEqual(self.detail["content"], self.pending)
        self.assertIn("подтвердить", self.detail["reason"])
        self.assertEqual(self.detail["sources"][0]["quote"], self.pending)
        self.assertEqual(self.request("list")["total"], 1)
        self.assertEqual(state.read_state(self.runtime), self.original_checkpoint)
        self.assertEqual(self.decide("accept"), {"type": "review_saved", "published": True})
        view = self.view()
        decision = view.reviewed[self.key]
        self.assertNotEqual(decision.result, self.key)
        self.assertEqual(view.notes[decision.result][-1]["source_refs"], self.detail["sources"])
        self.assertEqual(view.topics[decision.result]["placement"], "assigned")
        self.assertEqual(self.request("list")["items"], [])
        self.assertEqual(state.read_state(self.runtime)["source_fingerprints"],
                         self.original_checkpoint["source_fingerprints"])
        self.assertEqual(self.calls, 2)
        with self.assertRaisesRegex(desktop_review.ReviewError, "review_stale"):
            self.decide("accept")
        attention = self.output / "Требует внимания.md"
        self.assertIn("Нет.", attention.read_text(encoding="utf-8"))
        rendered = presentation._Pages(self.runtime, self.canonical, view)
        archived = self.output / rendered.notes[self.key]
        self.assertIn("Принято как новое знание", archived.read_text(encoding="utf-8"))
        self.assertTrue((self.output / rendered.notes[decision.result]).is_file())
        self.assertTrue(any("Решения по предложениям" in note.read_text(encoding="utf-8")
                            for note in (self.output / "Дневник").glob("*.md")))

    def test_revise_existing_and_block_stale_ticket(self):
        candidate, = self.request("targets", id=self.key)["items"]
        target = self.request("target", id=self.key, target=candidate["id"])
        self.assertEqual(target["content"], self.initial)
        self.assertEqual(target["version"], 1)
        with self.assertRaisesRegex(desktop_review.ReviewError, "review_stale"):
            self.decide("revise", target=target["id"], target_ticket="outdated")
        self.assertEqual(state.read_state(self.runtime), self.original_checkpoint)
        self.decide("revise", target=target["id"], target_ticket=target["ticket"])
        now = self.view()
        first, second = now.notes[target["id"]]
        self.assertEqual((first["content"], second["content"]), (self.initial, self.pending))
        self.assertEqual(second["source_refs"], self.detail["sources"])
        self.assertEqual(now.topics[target["id"]]["title"], target["title"])
        self.assertEqual(now.reviewed[self.key].result, target["id"])

    def test_reject_and_do_not_reopen_without_new_evidence(self):
        self.decide("reject")
        archived = self.view()
        self.assertEqual(len(archived.notes), 2)
        def route(batch, snapshots, records, conflicts):
            resolved = resolved_grounds(archived, self.runtime, "Стенд", snapshots)
            return KnowledgeIndex(records).review(batch, snapshots, set(), resolved=resolved)

        self.ingest(self.pending, "Порог стенда", placement="needs_review", routed=route,
                    prefix="Новая реплика на другую тему.", quote="65 °C.")
        self.assertEqual(self.request("list")["total"], 0)
        self.assertEqual(len(self.view().notes), 2)
        self.ingest(self.pending + " Это решение подтвердили на стенде.", "Порог стенда",
                    placement="needs_review", routed=route)
        self.assertEqual(self.request("list")["total"], 1)
        self.assertEqual(self.view().reviewed[self.key].choice, "reject")

    def test_same_proposal_with_new_quote_can_be_reviewed_again(self):
        self.decide("reject")
        archived = self.view()
        proposal = archived.notes[self.key][-1]
        old, = saved_sources(self.runtime, proposal).values()
        quote = "Подтверждаю после испытаний: порог стенда 65 °C."
        raw = {k: v for k, v in old.items() if k not in {"snapshot_id", "fingerprint"}}
        raw["messages"] = [source._message({"author": "user", "content": quote}, old["source_id"], 0)]
        digest = source._digest(source._canonical(raw))
        snapshot = raw | {"snapshot_id": digest, "fingerprint": digest}
        new_ref = self.detail["sources"][0] | {"quote": quote, "snapshot_id": digest}
        batch = {"summary": "", "operations": [{
            **{field: proposal[field] for field in ("kind", "status", "content")},
            "action": "create", "knowledge_id": None, "expected_version": None,
            "review_status": "needs_review", "title": "Порог стенда", "category": "Испытания",
            "placement": "needs_review", "source_refs": [new_ref],
        }]}
        old_keys = frozenset({self.key})
        grounds = resolved_grounds(archived, self.runtime, "Стенд", [snapshot])
        routed = KnowledgeIndex([]).review(batch, [snapshot], set(), resolved=grounds)
        replacement, = validate_batch(routed, [snapshot], [], archived_review_ids=old_keys).operations
        self.assertNotEqual(replacement["knowledge_id"], self.key)
        self.assertEqual(replacement["source_refs"], [new_ref])

    def test_damaged_snapshot_rejects_without_progress(self):
        ref = self.detail["sources"][0]
        path = self.runtime / "snapshots" / (ref["snapshot_id"] + ".json")
        value = json.loads(path.read_bytes())
        value["messages"][0]["content"] = "Подменённый текст"
        path.write_bytes(source._canonical(value))
        with self.assertRaisesRegex(desktop_review.ReviewError, "review_invalid_sources"):
            self.decide("accept")
        self.assertEqual(state.read_state(self.runtime), self.original_checkpoint)
        self.assertFalse(self.view().reviewed)

    def test_precommit_failure_rolls_back_and_publication_can_be_retried(self):
        with patch.object(state.Checkpoint, "commit", side_effect=OSError("before checkpoint")):
            with self.assertRaisesRegex(OSError, "before checkpoint"):
                self.decide("accept")
        self.assertTrue((self.runtime / "pending.json").is_file())
        self.assertEqual(self.request("list")["total"], 1)
        self.assertEqual(state.read_state(self.runtime), self.original_checkpoint)
        self.assertEqual(len(self.view().notes), 2)
        with patch.object(presentation, "publish", side_effect=OSError("publication conflict")):
            self.assertFalse(self.decide("accept")["published"])
        checkpoint = state.read_state(self.runtime)
        self.assertEqual(self.view().reviewed[self.key].choice, "accept")
        self.assertTrue(self.request("list")["publication_pending"])
        self.assertTrue(self.request("publish")["published"])
        self.assertFalse(self.request("list")["publication_pending"])
        self.assertEqual(state.read_state(self.runtime), checkpoint)

    def test_postcheckpoint_failure_is_recovered_without_duplicate_decision(self):
        commit = state.Checkpoint.commit
        def interrupted(instance, previous, run):
            commit(instance, previous, run)
            raise OSError("after checkpoint")
        with patch.object(state.Checkpoint, "commit", interrupted):
            with self.assertRaisesRegex(OSError, "after checkpoint"):
                self.decide("reject")
        self.assertTrue((self.runtime / "pending.json").is_file())
        self.assertEqual(self.request("list")["total"], 0)
        self.assertEqual(self.view().reviewed[self.key].choice, "reject")
        self.assertEqual(state.read_state(self.runtime)["source_fingerprints"],
                         self.original_checkpoint["source_fingerprints"])
        self.assertFalse((self.runtime / "pending.json").exists())


    def test_exact_duplicate_cannot_be_accepted_as_a_new_knowledge(self):
        caption = "Нужно проверить совпадение или изменение: цель не определена."
        self.ingest(self.initial + "\n\n" + caption, "Дубликат порога",
                    placement="needs_review", quote=self.initial)
        candidate = next(row for row in self.request("list")["items"] if row["id"] != self.key)
        detail = self.request("detail", id=candidate["id"])
        self.assertEqual(detail["reason"], caption)
        self.assertEqual(detail["content"], self.initial)
        before = state.read_state(self.runtime)
        with self.assertRaises(ValidationRejection):
            self.request("decide", choice="accept", id=candidate["id"], ticket=detail["ticket"])
        self.assertEqual(state.read_state(self.runtime), before)
        self.assertFalse(self.view().reviewed)
