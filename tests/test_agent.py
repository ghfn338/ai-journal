import json
import subprocess
import shutil
import uuid
from contextlib import contextmanager
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_journal.agent import AgentError, CodexAdapter, OUTPUT_SCHEMA, parse_response


REF = dict(source_id="1"*64, snapshot_id="2"*64, locator=0,
           author="user", quote="Выбираю Б")
CREATE = dict(action="create", knowledge_id=None, expected_version=None,
              kind="decision", status="user_decision", review_status="unreviewed",
              content="Выбран Б", source_refs=[REF])
RESULT = dict(operations=[CREATE], summary="Один выбор")


def encode(value):
    return json.dumps(value).encode()


class SchemaTests(unittest.TestCase):
    def invalid(self, operation):
        with self.assertRaises(AgentError):
            parse_response(encode(dict(RESULT, operations=[CREATE, operation])))

    def test_actions(self):
        self.assertEqual(parse_response(encode(RESULT)), RESULT)
        empty = dict(summary="", operations=[])
        self.assertEqual(parse_response(encode(empty)), empty)
        for field, value in (("knowledge_id", "K"), ("expected_version", 1)):
            self.invalid({**CREATE, field: value})
        for action in ("revise", "unchanged", "conflict"):
            op = dict(CREATE, action=action, knowledge_id="K",
                      expected_version=1, review_status="needs_review")
            batch = dict(RESULT, operations=[op])
            self.assertEqual(parse_response(encode(batch)), batch)
            for version in (True, 1.0, None, -1, 0, "1"):
                self.invalid(dict(op, expected_version=version))
            for key in (None, " ", 1):
                self.invalid(dict(op, knowledge_id=key))
            if action == "conflict":
                self.invalid(dict(op, review_status="unreviewed"))

    def test_exact_fields(self):
        for record in (RESULT, CREATE, REF):
            for field in [*record, "extra"]:
                changed = record.copy()
                if field == "extra":
                    changed[field] = 0
                else:
                    del changed[field]
                if record is RESULT:
                    with self.assertRaises(AgentError):
                        parse_response(encode(changed))
                elif record is CREATE:
                    self.invalid(changed)
                else:
                    self.invalid(dict(CREATE, source_refs=[changed]))

    def test_types_and_domains(self):
        for key, values in dict(action=["delete", None], status=["unknown", 1],
                                kind=["choice", []], review_status=["reviewed", False],
                                content=[" ", 1], source_refs=[None, {}, [], [1]]).items():
            for value in values:
                self.invalid({**CREATE, key: value})
        for key in REF:
            for value in ((-1, False, 0.0, "0") if key == "locator" else (None, 1, " ")):
                self.invalid(dict(CREATE, source_refs=[{**REF, key: value}]))
        for batch in ([], None, dict(RESULT, summary=1), dict(RESULT, operations={})):
            with self.assertRaises(AgentError):
                parse_response(encode(batch))


@contextmanager
def _directory(*, dir):
    # Inherit parent ACLs in the Windows sandbox, as in the source tests.
    path = dir / uuid.uuid4().hex
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path)


class FakeIsolation:
    def run_isolated(self, *args, **kwargs):
        raise AssertionError("Expected a synthetic worker")


@patch.object(FakeIsolation, "run_isolated")
class TransportTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(_directory(dir=Path(__file__).resolve().parent))
        self.enterContext(patch("ai_journal.agent.TemporaryDirectory", _directory))
        self.adapter = CodexAdapter(approved_workspace=self.root, allow_cloud=True,
                                    timeout=5, transport=FakeIsolation())
        self.snap = dict(source_id=REF["source_id"], snapshot_id=REF["snapshot_id"],
                         fingerprint="2"*64, allowed=True, complete=True, platform="local",
                         project="demo", origin_ref="sample", messages=[
                             dict(source_id=REF["source_id"], locator=0, author="user",
                                  content='Выбираю Б\n"; $(private)', fingerprint="3"*64)])
        self.knowledge = [dict(knowledge_id="K", content="private", version=1)]

    def test_no_consent(self, run):
        for config in ({}, {"allow_cloud": 1}, {"allow_cloud": "true"}):
            with self.assertRaises(PermissionError):
                CodexAdapter(approved_workspace=self.root, **config).propose([], [])
        run.assert_not_called()

    def test_no_isolation(self, run):
        raw_run = subprocess.run
        with patch("ai_journal.agent._prompt") as prompt, patch(
            "ai_journal.agent.TemporaryDirectory"
        ) as directory, patch("subprocess.run", autospec=True) as launch:
            for transport in (None, True, self.root, raw_run, launch):
                adapter = CodexAdapter(approved_workspace=self.root, allow_cloud=True,
                                       transport=transport)
                with self.assertRaisesRegex(AgentError, "isolated transport"):
                    adapter.propose([self.snap], self.knowledge)
            prompt.assert_not_called()
            directory.assert_not_called()
            launch.assert_not_called()
        run.assert_not_called()

    def test_projection(self, run):
        run.side_effect = self.fake
        self.output, self.code = encode(RESULT), 0
        message = dict(self.snap["messages"][0], message_id="M", timestamp="T")
        snapshot = dict(self.snap, messages=[message])
        knowledge = dict(self.knowledge[0], project="P", topic="T", kind="fact",
                         status="user_report", review_status="reviewed")
        extra = {"debug_private": [{"secret": "excluded"}]}
        self.adapter.propose([dict(snapshot, **extra, messages=[dict(message, **extra)])],
                             [dict(knowledge, **extra)])
        data = run.call_args.kwargs["input"].split(b"\nDATA JSON\n")[1]
        self.assertEqual(json.loads(data), dict(snapshots=[snapshot], knowledge=[knowledge], categories={}, personal_scope="@personal"))

    def test_nested_values_rejected(self, run):
        for record, fields in (
            (self.snap, ["project", "source_id", "fingerprint"]),
            (self.snap["messages"][0], ["author", "content", "locator", "timestamp",
                                        "message_id", "fingerprint", "source_id"]),
            (self.knowledge[0], ["knowledge_id", "version", "content", "project",
                                 "topic", "kind", "status", "review_status"]),
        ):
            for field in fields:
                for value in ({"debug_private": "secret"}, ["secret"]):
                    with patch.dict(record, {field: value}), self.assertRaises(AgentError) as err:
                        self.adapter.propose([self.snap], self.knowledge)
                    self.assertNotIn("secret", str(err.exception))
        run.assert_not_called()

    def test_bad_selection(self, run):
        for key in ("complete", "allowed"):
            for value in (1, False):
                with self.assertRaises(AgentError):
                    self.adapter.propose([{**self.snap, key: value}], [])
        with self.assertRaises(AgentError):
            self.adapter.propose([], [dict(self.knowledge[0], version=True)])
        run.assert_not_called()

    def fake(self, args, **kwargs):
        answer = Path(args[args.index("--output-last-message")+1])
        self.assertFalse(answer.exists())
        self.assertEqual(answer.parent, kwargs["cwd"])
        self.assertEqual(answer.parent.parent, self.root)
        schema = Path(args[args.index("--output-schema")+1])
        self.assertEqual(json.loads(schema.read_bytes()), OUTPUT_SCHEMA)
        if self.output is not None:
            answer.write_bytes(self.output)
        return subprocess.CompletedProcess(args, self.code, encode(RESULT), b"private")

    def test_organization_catalog_is_sent_in_the_same_prompt(self, run):
        from ai_journal.agent import _prompt

        known = dict(self.knowledge[0], project="demo", title="Storage", category="Data", placement="assigned")
        pending = dict(known, knowledge_id="pending", category="Uncertain", placement="needs_review")
        prompt = _prompt([self.snap], [known, pending]).decode()
        data = json.loads(prompt.split("\nDATA JSON\n", 1)[1])
        self.assertEqual(data["categories"], {"demo": ["Data"]})
        self.assertEqual(data["personal_scope"], "@personal")
        self.assertEqual(data["knowledge"][0]["title"], "Storage")
        self.assertEqual(data["knowledge"][1]["placement"], "needs_review")
        run.assert_not_called()

    def test_success_and_boundary(self, run):
        self.output, self.code = encode(RESULT), 0
        run.side_effect = self.fake
        self.assertEqual(self.adapter.propose([self.snap], self.knowledge), RESULT)
        args = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertFalse(options["shell"])
        self.assertEqual(options["timeout"], 5)
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertNotIn("private", str(args))
        self.assertEqual(args[-1], "-")
        for flag in ("read-only", "--ignore-user-config", "--ephemeral",
                     'approval_policy="never"', 'web_search="disabled"'):
            self.assertIn(flag, args)
        for name in ("shell_tool", "plugins", "apps", "multi_agent", "remote_plugin"):
            self.assertEqual(args[args.index(name)-1], "--disable")
        skill, data = options["input"].decode().split("\nDATA JSON\n")
        expected = Path(__file__).resolve().parents[1] / ".agents/skills/ai-journal/SKILL.md"
        self.assertEqual(skill.encode("utf-8"), expected.read_bytes())
        self.assertNotIn("--ignore-rules", args)
        self.assertEqual(json.loads(data), dict(snapshots=[self.snap], knowledge=self.knowledge, categories={}, personal_scope="@personal"))
        self.assertFalse(options["cwd"].exists())

    def test_file_response_is_read_with_a_byte_limit(self, run):
        run.side_effect = self.fake
        self.code = 0
        self.output = encode(RESULT)
        with patch.object(Path, "read_bytes", autospec=True, side_effect=Path.read_bytes) as full_read:
            self.adapter.propose([], [])
            self.assertFalse(any(call.args[0].name == "answer.json" for call in full_read.call_args_list))
        self.output = b" " * (512 * 1024) + encode(RESULT)
        with self.assertRaisesRegex(AgentError, "size limit"):
            self.adapter.propose([], [])

    def test_no_stale_or_partial_success(self, run):
        run.side_effect = self.fake
        (self.root / "answer.json").write_bytes(encode(RESULT))
        for self.output, self.code in (
            (encode(RESULT), 1), (None, 0), (b"", 0), (b"private", 0),
            (b"\xff", 0), (b'{"operations":[]}', 0), (encode(RESULT)[:-1], 0),
            (b'{"operations":[],"summary":"","summary":"private"}', 0),
        ):
            with self.assertRaises(AgentError) as error:
                self.adapter.propose([], [])
            self.assertNotIn("private", str(error.exception))
            self.assertFalse(run.call_args.kwargs["cwd"].exists())

    def test_errors_redacted(self, run):
        for error in (subprocess.TimeoutExpired("private", 5, stderr=b"private"),
                      OSError("private"), subprocess.CalledProcessError(1, "private")):
            run.side_effect = error
            with self.assertRaises(AgentError) as caught:
                self.adapter.propose([], [])
            self.assertNotIn("private", str(caught.exception))
