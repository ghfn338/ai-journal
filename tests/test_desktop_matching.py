"""Quality checks independent of packing size and model availability."""
import unittest

from ai_journal import source
from ai_journal.desktop_matching import KnowledgeIndex
from ai_journal.validate import ValidationRejection, validate_batch

PROJECT = "test"


def record(key="K1", title="Порог насоса"):
    return {"knowledge_id": key, "title": title, "category": "Механика", "placement": "assigned",
            "project": PROJECT, "content": "Порог насоса установлен на 60 °C.",
            "kind": "decision", "status": "user_decision", "version": 2}


def evidence(text):
    raw = source.normalize_messages("chat", {"platform": "local", "project": PROJECT, "origin_ref": "test"},
                                    {"complete": True, "messages": [{"author": "user", "content": text}]})
    fingerprint = source._digest(source._canonical(raw))
    return raw | {"snapshot_id": fingerprint, "fingerprint": fingerprint}


def operation(snapshot, action="revise", **changes):
    return {"action": action, "knowledge_id": "K1", "expected_version": 2, "kind": "decision",
            "status": "user_decision", "review_status": "unreviewed", "content": "Порог насоса повышен до 65 °C.",
            "source_refs": [{"source_id": snapshot["source_id"], "snapshot_id": snapshot["snapshot_id"],
                             "locator": 0, "author": "user", "quote": snapshot["messages"][0]["content"]}], **changes}


class MatchingQuality(unittest.TestCase):
    def reviewed(self, text, rows, *, action="revise", offered=("K1",), blocked=(), **fields):
        snap = evidence(text)
        result = KnowledgeIndex(rows).review({"summary": "", "operations": [operation(snap, action, **fields)]},
                                              [snap], offered, blocked)
        return result, validate_batch(result, [snap], rows)

    def test_paraphrase_revises_unique_target_and_can_open_conflict(self):
        rows = [record(), record("K2", "Кодировка отчётов")]
        rows[1]["content"] = "Используем UTF-8."
        text = "Решили поднять лимит помпы с 60 °C до 65 °C."
        proposed, checked = self.reviewed(text, rows)
        self.assertEqual(checked.operations[0]["knowledge_id"], "K1")
        self.assertEqual(checked.operations[0]["expected_version"], 2)
        self.assertEqual(proposed["operations"][0]["source_refs"][0]["quote"], text)
        _, conflict = self.reviewed("Лимит помпы одновременно указан как 60 и 65 °C.", rows,
                                     action="conflict", kind="fact", status="user_report",
                                     review_status="needs_review")
        self.assertEqual(conflict.conflicts[0].proposal["knowledge_id"], "K1")

    def test_two_candidates_and_blocked_target_are_preserved_without_revision(self):
        second = record("K2", "Порог насоса резервного контура")
        second["content"] = "У резервного контура есть свой предел 55 °C."
        for rows, blocked in (([record(), second], ()), ([record()], ("K1",))):
            with self.subTest(blocked=blocked):
                _, checked = self.reviewed("Решили изменить порог насоса до 65 °C.", rows, blocked=blocked)
                item, = checked.operations
                self.assertEqual((item["action"], item["placement"]), ("create", "needs_review"))
                self.assertIn("версия 2", item["content"])
                self.assertEqual(rows[0]["version"], 2)

    def test_tentative_revision_requires_attention_even_with_unique_target(self):
        _, checked = self.reviewed("Возможно, поднимем порог насоса до 65 °C.", [record()])
        self.assertEqual(checked.operations[0]["placement"], "needs_review")

    def test_exact_duplicate_and_non_exact_paraphrase(self):
        text = "Порог насоса установлен на 60 °C."
        fields = dict(knowledge_id=None, expected_version=None, title="Порог насоса",
                      category="Механика", placement="assigned")
        _, duplicate = self.reviewed(text, [record()], action="create", content=text, **fields)
        self.assertEqual(duplicate.operations[0]["action"], "unchanged")
        _, similar = self.reviewed("Лимит помпы составляет шестьдесят градусов.", [record()],
                                   action="create", **fields)
        self.assertEqual(similar.operations[0]["placement"], "needs_review")

    def test_ambiguous_proposal_commits_only_to_review_and_never_replays(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ai_journal import state, storage
        from ai_journal.__main__ import main

        class Answers:
            calls = 0

            def propose(self, snapshots, current):
                self.calls += 1
                snap, = snapshots
                msg = snap["messages"][-1]
                ref = operation(snap)["source_refs"][0] | {"quote": msg["content"], "locator": msg["locator"]}
                def create(title, content):
                    return operation(snap, "create", knowledge_id=None, expected_version=None, title=title,
                                     category="Механика", placement="assigned", content=content, source_refs=[ref])
                if not current:
                    return {"summary": "", "operations": [create("Порог насоса", "Первоначально 60 °C."),
                        create("Порог насоса резерва", "Первоначально 70 °C.")] }
                return {"summary": "", "operations": [operation(snap, knowledge_id=current[0]["knowledge_id"],
                      expected_version=1, source_refs=[ref])]}

            def triage(self, proposal, snapshots, records, conflicts):
                if not records:
                    return proposal
                return KnowledgeIndex(records).review(proposal, snapshots, {row["knowledge_id"] for row in records})

        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            runtime, vault = root / "runtime", root / "canonical"
            vault.mkdir()
            cfg = root / "sources.json"
            cfg.write_text(json.dumps({"input_root": str(root), "runtime": str(runtime),
                "chats": {"test": {"path": "chat.json", "project": PROJECT, "platform": "local",
                                    "origin_ref": "test"}}}), encoding="utf8")
            adapter = Answers()
            args = ["update", "--config", str(cfg), "--vault", str(vault)]
            chat = root / "chat.json"
            for text in ("Утверждены два разных порога насоса.", "Решили изменить порог насоса до 65 °C."):
                chat.write_text(json.dumps({"complete": True, "messages": [{"author": "user", "content": text}]}),
                                encoding="utf8")
                self.assertEqual(main(args, adapter=adapter, review_proposal=adapter.triage), 0)
            view, _ = storage.read_view(runtime, vault)
            self.assertEqual(len(view.notes), 3)
            self.assertTrue(all(len(history) == 1 for history in view.notes.values()))
            (pending,), = (view.notes[key] for key, topic in view.topics.items() if topic["placement"] == "needs_review")
            self.assertIn("65 °C", pending["content"])
            self.assertEqual(pending["source_refs"][0]["quote"], "Решили изменить порог насоса до 65 °C.")
            checkpoint = state.read_state(runtime)
            self.assertEqual(main(args, adapter=adapter, review_proposal=adapter.triage), 0)
            self.assertEqual(adapter.calls, 2)
            self.assertEqual(state.read_state(runtime), checkpoint)

    def test_weak_topic_match_is_new_but_same_subject_stays_for_review(self):
        old = record(title="Лимит каталога моделей")
        old["content"] = "Для каталога моделей ChatGPT планируем увеличить независимое ограничение ответа."
        fields = dict(knowledge_id=None, expected_version=None, category="Транспорт", placement="assigned")
        text = "Проверили авторизацию в ChatGPT и список доступных моделей через интерфейс."
        pending_title = "Результат входа и просмотра списка моделей"
        index = KnowledgeIndex([old])
        candidates = index.candidates(text + " " + pending_title)
        self.assertTrue(candidates)
        self.assertFalse(any(strong for _, strong, _ in candidates))
        _, result = self.reviewed(text, [old], action="create", title=pending_title, content=text, **fields)
        self.assertEqual(result.operations[0]["placement"], "assigned")
        claim = "Лимит каталога моделей равен 4 МиБ."
        _, result = self.reviewed(claim, [old], action="create", title="Порог каталога моделей", content=claim, **fields)
        self.assertEqual(result.operations[0]["placement"], "needs_review")

    def test_historical_mention_is_new_but_explicit_replacement_without_target_is_held(self):
        fields = dict(knowledge_id=None, expected_version=None, title="Формат отчёта",
                      category="Отчёты", placement="assigned")
        actual = "Прежний экспорт сохранился. Формат отчёта — CSV."
        _, ordinary = self.reviewed(actual, [record()], action="create", content="Используем CSV.", **fields)
        self.assertEqual(ordinary.operations[0]["placement"], "assigned")
        replacement = "Отменили прежнее решение. Формат отчёта — CSV."
        _, held = self.reviewed(replacement, [record()], action="create", content="Используем CSV.", **fields)
        self.assertEqual(held.operations[0]["placement"], "needs_review")

    def test_exact_duplicates_still_check_the_full_project_when_not_offered(self):
        old = record()
        _, result = self.reviewed(old["content"], [old], action="create", offered=(),
                                  knowledge_id=None, expected_version=None, title=old["title"], category="Механика",
                                  placement="assigned", content=old["content"])
        self.assertEqual(result.operations[0]["action"], "unchanged")
        self.assertEqual(result.operations[0]["knowledge_id"], old["knowledge_id"])

    def test_bad_version_and_quote_fail_before_review(self):
        with self.assertRaises(ValidationRejection) as stale:
            self.reviewed("Решили изменить лимит помпы.", [record()], expected_version=1, offered=())
        self.assertEqual(stale.exception.diagnostic()["reason"], "version_mismatch")
        snap = evidence("Действительная фраза.")
        op = operation(snap)
        op["source_refs"][0]["quote"] = "Подменённая фраза."
        with self.assertRaises(ValidationRejection) as caught:
            KnowledgeIndex([record()]).review({"operations": [op], "summary": ""}, [snap], set())
        self.assertEqual(caught.exception.diagnostic(),
                         {"reason": "quote_not_verbatim", "operation": 1, "reference": 1})
