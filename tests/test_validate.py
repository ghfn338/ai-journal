"""Pure synthetic T-01 snapshots and T-03 proposals."""
from copy import deepcopy
from dataclasses import replace
import unittest

from ai_journal import agent, source
from ai_journal.desktop_batches import BATCH_INSTRUCTIONS
from ai_journal.validate import Resolution, ValidationRejection, validate_batch


def snapshot(name="old", project="P"):
    sid = source._digest(name.encode())
    messages = [source._message(dict(author=author, content=text), sid, i)
                for i, (author, text) in enumerate([("assistant", "Try B."),
                                                    ("user", "I choose B.")])]
    body = dict(source_id=sid, platform="fixture", project=project, origin_ref=name,
                messages=messages, allowed=True, complete=True)
    digest = source._digest(source._canonical(body))
    return dict(body, fingerprint=digest, snapshot_id=digest)


def ref(chat, i=1):
    message = chat["messages"][i]
    return dict(source_id=chat["source_id"], snapshot_id=chat["snapshot_id"],
                locator=i, author=message["author"], quote=message["content"][:-1])


def operation(chat, action="revise"):
    return dict(action=action, knowledge_id=None if action == "create" else "K1",
                expected_version=None if action == "create" else 2,
                kind="decision", status="user_decision", content="B",
                review_status="needs_review" if action == "conflict" else "unreviewed",
                source_refs=[ref(chat)])


def batch(*ops):
    return dict(operations=list(ops), summary="test")


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.chat = snapshot()
        self.current = [dict(knowledge_id="K1", project="P", version=2,
                             content="A", review_status="reviewed")]
        self.edit = operation(self.chat)
        self.create = operation(self.chat, "create")
        self.dispute = operation(self.chat, "conflict")

    def check(self, *ops, **options):
        return validate_batch(batch(*ops), [self.chat], self.current, **options)

    def reject(self, *ops, **options):
        with self.assertRaises(ValueError):
            self.check(*ops, **options)

    def test_reference_diagnostic_does_not_disclose_input(self):
        reference = ref(self.chat)
        for field, value, reason in (
            ("source_id", "external", "source_not_offered"),
            ("snapshot_id", "different", "snapshot_mismatch"),
            ("locator", 999, "locator_out_of_range"),
            ("author", "assistant", "author_mismatch"),
            ("quote", "PRIVATE_SYNTHETIC_QUOTE", "quote_not_verbatim"),
        ):
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationRejection) as caught:
                    self.check(dict(self.edit, source_refs=[reference, dict(reference, **{field: value})]))
                self.assertEqual(caught.exception.diagnostic(), dict(reason=reason, operation=1, reference=2))
                self.assertNotIn("PRIVATE_SYNTHETIC_QUOTE", str(caught.exception))
        with self.assertRaises(ValidationRejection) as outdated:
            self.check(dict(self.edit, expected_version=3))
        self.assertEqual(outdated.exception.diagnostic(), dict(reason="version_mismatch", operation=1))

    def test_create_identity_and_collision(self):
        result = self.check(self.create).operations[0]
        key = result["knowledge_id"]
        self.assertIsNone(self.create["knowledge_id"])
        fresh = snapshot("fresh")
        other = operation(fresh, "create")
        self.assertEqual(key, validate_batch(batch(other), [fresh], []).operations[0]["knowledge_id"])
        self.current[0]["knowledge_id"] = key
        self.reject(self.create)
        self.current[0].update(knowledge_id="legacy", content="B")
        self.reject(self.create)
        self.reject(dict(self.create, status="user_report"))
        self.chat = snapshot("fresh", "Q")
        new = self.check(operation(self.chat, "create")).operations[0]
        self.assertNotEqual(new["knowledge_id"], key)

    def test_same_text_known_change(self):
        for old in (dict(kind="recommendation", status="ai_recommendation"),
                    dict(kind="recommendation"), dict(status="ai_recommendation")):
            self.current = [dict(knowledge_id="K1", version=2, content="B",
                                 review_status="reviewed", project="P", **old)]
            before = deepcopy(self.current)
            checked, = self.check(self.edit).operations
            self.assertEqual(checked, dict(self.edit, project="P"))
            self.assertEqual(self.current, before)
            self.reject(dict(self.edit, source_refs=[ref(self.chat, 0)]))
            self.reject(self.create)
            self.current.append(dict(self.current[0], knowledge_id="K2"))
            self.reject(self.edit)

    def test_same_text_requires_known_change(self):
        for old in ({}, dict(kind="decision", status="user_decision"),
                    dict(kind="unknown", status="unknown"), dict(status="user_decision")):
            self.current = [dict(knowledge_id="K1", version=2, content="B",
                                 review_status="reviewed", **old)]
            self.reject(self.edit)

    def test_minimal_current(self):
        self.current = [dict(knowledge_id="K1", version=2, content="A")]
        before = deepcopy(self.current)
        self.assertFalse(validate_batch(batch(), [], self.current).operations)
        self.assertEqual(self.check(self.edit).operations[0]["project"], "P")
        self.reject(dict(self.create, content="A"))
        self.assertEqual(self.current, before)

    def test_ambiguous_current(self):
        self.current = [dict(knowledge_id="K1", version=2, content="A")]
        chats = [self.chat, snapshot("other", "Q")]
        self.assertFalse(validate_batch(batch(), chats, self.current).operations)
        for op in (self.edit, self.dispute, dict(self.create, content="A")):
            with self.assertRaises(ValueError):
                validate_batch(batch(op), chats, self.current)
        self.current.append(dict(knowledge_id="K2", version=1, content="B", project="Q"))
        self.reject(self.edit)
        self.assertEqual(self.check(self.create).operations[0]["project"], "P")

    def test_revise_independent(self):
        checked = self.check(self.edit).operations[0]
        self.assertEqual(checked["review_status"], "unreviewed")
        self.assertEqual(self.current[0]["review_status"], "reviewed")
        checked["source_refs"][0]["quote"] = "changed"
        self.assertEqual(self.edit["source_refs"], [ref(self.chat)])
        self.current[0]["version"] += 1
        self.reject(self.edit)

    def test_fake_paraphrase_contract_only_not_model_quality(self):
        class FakeAdapter:
            def propose(self, snapshots, knowledge):
                return batch(dict(operation(snapshots[0], "unchanged"), content="B was selected"))
        self.current[0]["content"] = "Choice: B"
        proposal = FakeAdapter().propose([self.chat], self.current)
        result = validate_batch(proposal, [self.chat], self.current)
        self.assertEqual(result.operations[0]["action"], "unchanged")
        self.assertFalse(result.conflicts)

    def test_wire(self):
        for field, value in [("action", "delete"), ("action", "merge"), ("trusted", True),
                             ("review_status", "reviewed"), ("source_refs", (ref(self.chat),)),
                             ("kind", "other"), ("knowledge_id", "missing"), ("content", " ")]:
            self.reject(dict(self.edit, **{field: value}))
        for version in (0, -1, True, None, 2.0, 1, 3):
            self.reject(dict(self.edit, expected_version=version))
        for bad in ({}, None, dict(operations=(), summary=""), dict(batch(), resolutions=[])):
            with self.assertRaises(ValueError):
                validate_batch(bad, [self.chat], self.current)

    def test_reference(self):
        for field, value in [("locator", -1), ("locator", True), ("locator", 2),
                             ("author", "assistant"), ("quote", " "), ("quote", "choose A"),
                             ("snapshot_id", "other"), ("source_id", "unknown")]:
            self.reject(dict(self.edit, source_refs=[dict(ref(self.chat), **{field: value})]))

    def test_authorship(self):
        assistant = ref(self.chat, 0)
        self.reject(dict(self.edit, source_refs=[assistant]))
        rec = dict(self.edit, kind="recommendation", status="ai_recommendation")
        self.reject(rec)
        self.check(dict(rec, source_refs=[assistant]))

    def test_batch_prompt_and_schema_declare_the_unchanged_author_check(self):
        for status, kind, correct in (("user_decision", "decision", 1),
                                      ("ai_recommendation", "recommendation", 0)):
            with self.subTest(status=status):
                required_author = self.chat["messages"][correct]["author"]
                self.assertIn(f"{status} requires {required_author}", BATCH_INSTRUCTIONS)
                valid = dict(self.edit, status=status, kind=kind, source_refs=[ref(self.chat, correct)])
                wrong = dict(valid, source_refs=[ref(self.chat, 1 - correct)])
                # A byte-for-byte valid citation can still come from the wrong evidentiary author.
                self.assertTrue(agent._matches(batch(wrong), agent.OUTPUT_SCHEMA))
                with self.assertRaises(ValidationRejection) as caught:
                    self.check(wrong)
                self.assertEqual(caught.exception.diagnostic(), {"reason": "missing_author_evidence", "operation": 1})
                self.check(valid)
        for operation_schema in agent.OUTPUT_SCHEMA["properties"]["operations"]["items"]["anyOf"]:
            self.assertEqual(operation_schema["properties"]["source_refs"]["description"], agent.AUTHOR_EVIDENCE)
        self.assertIn("If that evidence is missing, omit the operation.", BATCH_INSTRUCTIONS)

    def test_snapshot(self):
        for field, value in [("allowed", 1), ("complete", False), ("fingerprint", "fake")]:
            self.chat = dict(snapshot(), **{field: value})
            self.reject(self.edit)
        for field, value in [("locator", 0), ("source_id", "fake"), ("content", "tampered")]:
            self.chat = snapshot()
            self.chat["messages"][1][field] = value
            self.reject(self.edit)

    def test_project(self):
        second = snapshot("other", "Q")
        with self.assertRaises(ValueError):
            validate_batch(batch(dict(self.create, source_refs=[ref(second), ref(self.chat)])),
                           [self.chat, second], [])
        self.chat = second
        self.reject(operation(second))

    def test_atomic_and_duplicate(self):
        before = deepcopy((self.chat, self.current, self.create))
        self.reject(self.create, dict(self.edit, content="C", expected_version=5))
        self.assertEqual(before, (self.chat, self.current, self.create))
        self.reject(self.create, self.create)
        self.reject(self.edit, self.edit)
        self.reject(self.edit, self.create)
        self.reject(self.edit, self.dispute)
        self.reject(self.dispute, self.edit)

    def prepare(self):
        result = self.check(self.dispute)
        self.assertFalse(result.operations)
        conflict, = result.conflicts
        self.assertEqual(conflict.status, "open")
        self.assertEqual(conflict.proposal["source_refs"], [ref(self.chat)])
        self.chat = snapshot("fresh")
        self.edit = operation(self.chat)
        return conflict, Resolution(conflict.conflict_id, "K1", 2, "keep", ref(self.chat))

    def test_keep_fresh_only(self):
        conflict, keep = self.prepare()
        result = self.check(conflicts=[conflict], resolutions=[keep])
        self.assertEqual(result.close_intents, (keep,))
        self.assertEqual(conflict.status, "open")
        self.assertFalse(result.operations)
        self.reject(self.edit, conflicts=[conflict], resolutions=[keep])

    def test_revise_fresh_only(self):
        conflict, keep = self.prepare()
        approve = replace(keep, choice="revise", approved_revision=deepcopy(self.edit))
        options = dict(conflicts=[conflict], resolutions=[approve])
        result = self.check(self.edit, **options)
        self.assertEqual(result.close_intents, (approve,))
        self.assertEqual(result.operations[0]["content"], "B")
        self.reject(**options)
        self.reject(dict(self.edit, content="C"), **options)
        self.reject(dict(self.edit, status="user_report"), **options)
        self.reject(self.edit, conflicts=[conflict], resolutions=[
            replace(approve, source_ref=dict(ref(self.chat), quote="choose"))])

    def test_no_bypass_or_replay(self):
        conflict, keep = self.prepare()
        self.reject(self.edit, conflicts=[conflict])
        self.reject(operation(self.chat, "conflict"), conflicts=[conflict])
        self.reject(conflicts=[conflict], resolutions=[keep, keep])
        self.reject(conflicts=[replace(conflict, status="resolved")], resolutions=[keep])
        for bad in (vars(keep), replace(keep, expected_version=1), replace(keep, knowledge_id="K2"),
                    replace(keep, conflict_id="missing"), replace(keep, source_ref=ref(self.chat, 0)),
                    replace(keep, source_ref=dict(ref(self.chat), quote="invented"))):
            self.reject(conflicts=[conflict], resolutions=[bad])
        self.current[0]["version"] = 3
        self.reject(conflicts=[conflict], resolutions=[keep])
        self.reject(conflicts=[conflict], resolutions=[replace(keep, expected_version=3)])
