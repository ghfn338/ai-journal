"""Tests for the demo boundaries. No test uses a real credential or cloud service."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_journal.__main__ import main
from ai_journal.agent import AgentError
from ai_journal.demo import _INITIAL, _REVISION, _scenario
from ai_journal.demo_transport import (
    MODEL, DemoCodex, ModelResult, _command, _demo_home, _login_command, _read_events, _run,
    _invoke, _is_native_reconnect, _text_only_catalog, _worker_env,
)


def _events(*events) -> bytes:
    return b"\n".join(json.dumps(item).encode() for item in events)


class Guard(unittest.TestCase):
    def test_text_only_catalog_removes_model_tool_metadata(self):
        model = {"slug": MODEL, "shell_type": "unified_exec", "apply_patch_tool_type": "freeform",
                 "supports_search_tool": True, "experimental_supported_tools": ["clock"]}
        raw = json.dumps({"models": [model]}).encode()
        restricted, = json.loads(_text_only_catalog(raw))["models"]
        self.assertEqual(restricted["shell_type"], "disabled")
        self.assertIsNone(restricted["apply_patch_tool_type"])
        self.assertIs(restricted["supports_search_tool"], False)
        self.assertEqual(restricted["experimental_supported_tools"], [])
        self.assertEqual(restricted["input_modalities"], ["text"])
        with self.assertRaises(AgentError):
            _text_only_catalog(b'{"models":[]}')

    def test_native_auth_scope_and_environment(self):
        exe, job, home = Path("C:/codex/codex.exe"), Path("C:/isolated/demo"), Path("C:/codex-home")
        args = _command(exe, job, home, job / "catalog.json")
        split = args.index("--")
        self.assertIn("windows.sandbox=mxc", args[:split])
        self.assertEqual(args[split + 1:split + 3], [str(exe), "exec"])
        self.assertIn("--output-schema", args)
        self.assertIn("--ignore-user-config", args)
        self.assertIn('forced_login_method="chatgpt"', args)
        self.assertIn('model_provider="openai"', args)
        self.assertIn("tools.experimental_request_user_input.enabled=false", args)
        self.assertNotIn("config.toml", " ".join(args))
        self.assertIn(f'"{home.as_posix()}"=\'write\'', " ".join(args[:split]))
        self.assertNotIn("auth.json", " ".join(args[:split]))
        self.assertNotIn(home.as_posix(), next(arg for arg in args[split:]
                                              if arg.startswith("permissions.journal-tools=")))
        self.assertIn(f'"{home.as_posix()}"=\'write\'', " ".join(_login_command(exe, job, home)))
        with patch.dict("os.environ", {"OPENAI_API_KEY": "host-only", "USERPROFILE": "personal",
                                      "HTTPS_PROXY": "inherited-proxy"}):
            env = _worker_env(exe, job, home)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertEqual(env["USERPROFILE"], str(job))
        self.assertEqual(env["CODEX_HOME"], str(home))

    def test_demo_home_is_separate_and_rejects_profile_overlap(self):
        with TemporaryDirectory() as temp, patch.dict("os.environ", {
            "LOCALAPPDATA": temp, "CODEX_HOME": str(Path(temp) / "primary"),
        }):
            demo_home = _demo_home()
            self.assertEqual(demo_home, Path(temp).resolve() / "AIJournal-CodexDemo")
            self.assertTrue(demo_home.is_dir())
            with patch.dict("os.environ", {"CODEX_HOME": temp}), self.assertRaises(AgentError):
                _demo_home()

    def test_real_adapter_cannot_start_a_third_process(self):
        with TemporaryDirectory() as temp, patch.dict("os.environ", {"AI_JOURNAL_DEMO_MAX_CALLS": "2"}), \
                patch("ai_journal.demo_transport.saved_chatgpt_home", return_value=Path("unused")), \
                patch("ai_journal.demo_transport._prepare_catalog", return_value=Path("unused.json")):
            adapter = DemoCodex(Path("codex.exe"), Path(temp))
            result = ModelResult({"operations": [], "summary": ""}, 0, {})
            with patch("ai_journal.demo_transport._run", return_value=result) as launch:
                adapter.propose([], [])
                adapter.propose([], [])
                with self.assertRaisesRegex(AgentError, "quota exhausted"):
                    adapter.propose([], [])
            self.assertEqual(launch.call_count, 2)

    def test_configured_quota_counts_failed_attempt_and_keeps_update_uncommitted(self):
        with TemporaryDirectory() as temp, patch.dict("os.environ", {"AI_JOURNAL_DEMO_MAX_CALLS": "1"}):
            root = Path(temp)
            with patch("ai_journal.demo_transport.saved_chatgpt_home", return_value=root), \
                    patch("ai_journal.demo_transport._prepare_catalog", return_value=root / "catalog.json"):
                adapter = DemoCodex(root / "codex.exe", root)
            (root / "chat.json").write_text('{"complete":true,"messages":[]}', encoding="utf-8")
            cfg = root / "config.json"
            runtime, vault = root / "runtime", root / "vault"
            cfg.write_text(json.dumps({"input_root": str(root), "runtime": str(runtime), "chats": {
                "S": {"path": "chat.json", "platform": "local", "project": "P", "origin_ref": "S"},
            }}), encoding="utf-8")
            vault.mkdir()
            args = ["update", "--config", str(cfg), "--vault", str(vault)]
            with patch("ai_journal.demo_transport._run", side_effect=AgentError("synthetic failure")) as launch:
                self.assertEqual(main(args, adapter=adapter), 1)
                self.assertEqual(adapter.attempts, 1)
                self.assertEqual(main(args, adapter=adapter), 1)
                self.assertIn("quota exhausted", adapter.failure)
                launch.assert_called_once()
            self.assertFalse((runtime / "state.json").exists())
            self.assertEqual(list(vault.iterdir()), [])

    def test_capture_rejects_oversized_stdout_and_stderr_during_capture(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            exe = Path(sys.executable)
            for stream in ("stdout", "stderr"):
                script = (f"import sys; sys.{stream}.buffer.write(b'x' * (3 * 1024 * 1024)); "
                          f"sys.{stream}.flush(); import time; time.sleep(10)")
                with self.subTest(stream=stream), self.assertRaisesRegex(AgentError, "capture limit"):
                    _invoke(exe, root, root, [str(exe), "-c", script], prompt=b"", timeout=3)
            echoed = _invoke(exe, root, root,
                             [str(exe), "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                             prompt=b"synthetic", timeout=3)
            self.assertEqual((echoed.returncode, echoed.stdout, echoed.stderr), (0, b"synthetic", b""))

    def test_reconnect_matches_only_complete_service_messages(self):
        address = "wss://chatgpt.com/backend-api/codex/responses"
        notice = f"Reconnecting... 4/5 (unexpected status 403 Forbidden: <html>test, url: {address}, cf-ray: test-DME)"
        self.assertTrue(_is_native_reconnect(notice))
        self.assertTrue(_is_native_reconnect(f"Reconnecting... 2/5 ({address})"))
        for malformed in (notice + " unrelated", notice.replace("4/5", "6/5"),
                          notice.replace("403 Forbidden", "400 Bad Request")):
            with self.subTest(malformed=malformed):
                self.assertFalse(_is_native_reconnect(malformed))

    def test_only_one_completed_answer_without_tool_events(self):
        reconnect = {"type": "error", "message": "Reconnecting... 2/5 "
                     "(wss://chatgpt.com/backend-api/codex/responses)"}
        thread = {"type": "thread.started"}
        started = {"type": "turn.started"}
        answer = {"type": "item.completed", "item": {"type": "agent_message",
                                                    "text": '{"operations":[],"summary":"test"}'}}
        done = {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 4}}
        result = _read_events(_events(thread, started, reconnect, answer, done), 1.5)
        self.assertEqual(result.usage["input_tokens"], 7)
        self.assertEqual(result.batch["summary"], "test")
        tool = {"type": "item.started", "item": {"type": "command_execution"}}
        unexpected = {"type": "item.completed", "item": {"type": "error", "message": "tool error"}}
        unknown_item = {"type": "item.unknown", "item": {"type": "reasoning"}}
        for stream in (
            _events(thread, started, answer), _events(thread, started, tool, answer, done),
            _events(thread, started, answer, answer, done),
            _events(thread, unexpected, started, answer, done),
            _events(thread, started, unknown_item, answer, done),
            _events(thread, started, done, answer), _events(thread, answer, done),
            _events(thread, started, answer, done, done),
        ):
            with self.assertRaises(AgentError):
                _read_events(stream, 1)

    def test_native_https_fallback_requires_a_separate_valid_answer(self):
        prefix = "Falling back from WebSockets to HTTPS transport. "
        notice = prefix + "unexpected status 403 Forbidden"
        timeout = prefix + "request timed out"

        def fallback(message):
            return {"type": "item.completed", "item": {"type": "error", "message": message}}

        thread, turn = {"type": "thread.started"}, {"type": "turn.started"}
        answer = {"type": "item.completed", "item": {
            "type": "agent_message", "text": '{"operations":[],"summary":"HTTPS result"}',
        }}
        completed = {"type": "turn.completed"}
        with_html = (notice + ": <html>\n<head>blocked</head>, url: "
                     "wss://chatgpt.com/backend-api/codex/responses, cf-ray: test-DME")
        for message in (notice, timeout, with_html):
            with self.subTest(message=message):
                result = _read_events(_events(thread, turn, fallback(message), answer, completed), 1)
                self.assertEqual(result.batch["summary"], "HTTPS result")
        for message in (notice.replace("403 Forbidden", "401 Unauthorized"),
                        notice + ": unrelated failure", timeout + ": unrelated failure",
                        with_html.replace("chatgpt.com", "example.invalid")):
            with self.subTest(message=message), self.assertRaises(AgentError):
                _read_events(_events(thread, turn, fallback(message), answer, completed), 1)
        warning = fallback(timeout)
        tool = {"type": "item.started", "item": {"type": "command_execution"}}
        invalid = {"type": "item.completed", "item": {
            "type": "agent_message", "text": '{"operations":[]}',
        }}
        for events in ((warning, completed), (warning, answer), (warning, invalid, completed),
                       (warning, tool, answer, completed)):
            with self.subTest(events=events), self.assertRaises(AgentError):
                _read_events(_events(thread, turn, *events), 1)
        with TemporaryDirectory() as temp:
            job = Path(temp)
            stdout = _events(thread, turn, warning, answer, completed)
            with patch("ai_journal.demo_transport._invoke",
                       return_value=subprocess.CompletedProcess([], 1, stdout, b"")):
                with self.assertRaisesRegex(AgentError, "ChatGPT Codex demo failed"):
                    _run(job / "codex.exe", job, job / "auth", job / "catalog.json", b"{}")

    def test_reconnect_timeout_requires_valid_attempt_numbers_and_a_completed_answer(self):
        thread, turn = {"type": "thread.started"}, {"type": "turn.started"}
        answer = {"type": "item.completed", "item": {
            "type": "agent_message", "text": '{"operations":[],"summary":"HTTPS result"}',
        }}
        done = {"type": "turn.completed"}

        def timeout(attempt):
            return {"type": "error", "message": f"Reconnecting... {attempt} (request timed out)"}

        for attempt in ("1/5", "4/5", "5/5", "9/10"):
            with self.subTest(attempt=attempt):
                result = _read_events(_events(thread, turn, timeout(attempt), answer, done), 1)
                self.assertEqual(result.batch["summary"], "HTTPS result")
        for attempt in ("0/5", "1/0", "6/5", "-1/5", "01/5", "4/05", "4 /5"):
            with self.subTest(attempt=attempt), self.assertRaisesRegex(AgentError, "top-level error"):
                _read_events(_events(thread, turn, timeout(attempt), answer, done), 1)

        warning = timeout("4/5")
        tool = {"type": "item.completed", "item": {"type": "mcp_tool_call"}}
        invalid = {"type": "item.completed", "item": {
            "type": "agent_message", "text": '{"operations":[]}',
        }}
        for events in ((warning, answer), (warning, done), (warning, invalid, done),
                       (warning, tool, answer, done), (answer, done, warning)):
            with self.subTest(events=events), self.assertRaises(AgentError):
                _read_events(_events(thread, turn, *events), 1)

    def test_unknown_top_level_error_rejects_a_valid_turn_and_masks_details(self):
        stream = _events(
            {"type": "thread.started"}, {"type": "turn.started"},
            {"type": "error", "message": "Reconnecting... 2/5 (request timed out) "
             "Bearer fixture-secret; client_secret=fixture-credential; https://example.invalid/hidden"},
            {"type": "item.completed", "item": {
                "type": "agent_message", "text": '{"operations":[],"summary":""}',
            }},
            {"type": "turn.completed"},
        )
        with patch.dict("os.environ", {"AI_JOURNAL_DEMO_ERROR_DETAIL": "0"}):
            with self.assertRaisesRegex(AgentError, "^Codex rejected top-level error$"):
                _read_events(stream, 1)
        with patch.dict("os.environ", {"AI_JOURNAL_DEMO_ERROR_DETAIL": "1"}):
            with self.assertRaises(AgentError) as error:
                _read_events(stream, 1)
        detail = str(error.exception)
        self.assertIn("Codex rejected top-level error: Reconnecting", detail)
        self.assertIn("[redacted URL]", detail)
        for private in ("fixture-secret", "fixture-credential", "example.invalid"):
            self.assertNotIn(private, detail)

    def test_rejected_item_diagnostic_contains_only_recognized_event_types(self):
        thread, turn = {"type": "thread.started"}, {"type": "turn.started"}
        for item_type, label in (("error", "error"), ("command_execution", "command_execution"),
                                 ("private_marker", "unrecognized item type")):
            with self.subTest(item_type=item_type), self.assertRaises(AgentError) as error:
                _read_events(_events(thread, turn, {
                    "type": "item.completed",
                    "item": {"type": item_type, "message": "private_marker"},
                }), 0)
            self.assertEqual(str(error.exception),
                             f"Codex emitted an unexpected tool or item event: item.completed/{label}")

    def test_cli_rejects_external_paths_and_reports_missing_auth(self):
        diag = StringIO()
        with patch("ai_journal.demo.approved_codex", return_value=Path("codex.exe")), \
                patch("ai_journal.demo_transport.saved_chatgpt_home",
                      side_effect=AgentError("Saved ChatGPT login is unavailable")), redirect_stderr(diag):
            self.assertEqual(main(["demo"]), 1)
            with self.assertRaises(SystemExit) as error:
                main(["demo", "--vault", "personal"])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("Saved ChatGPT login is unavailable", diag.getvalue())


class _TestModel:
    """Unit-test substitute. The demo entry point has no path to this class."""

    def __init__(self):
        self.results = []
        self.failure = None

    def propose(self, snapshots, knowledge):
        snap, = snapshots
        message = snap["messages"][-1]
        ref = dict(source_id=snap["source_id"], snapshot_id=snap["snapshot_id"],
                   author=message["author"], quote=message["content"], locator=message["locator"])
        prior = knowledge[0] if knowledge else {}
        op = dict(action="revise" if knowledge else "create", content=message["content"],
                  knowledge_id=prior.get("knowledge_id"), expected_version=prior.get("version"),
                  kind="decision", status="user_decision", review_status="unreviewed", source_refs=[ref])
        batch = {"operations": [op], "summary": ""}
        self.results.append(ModelResult(batch, 0, {}))
        return batch


class Scenario(unittest.TestCase):
    def test_demo_reuses_real_python_pipeline_and_skips_third_model_call(self):
        model = _TestModel()
        stdout = StringIO()
        adapters = []

        def update(args, *, adapter=None):
            adapters.append(adapter)
            return main(args, adapter=adapter)

        with TemporaryDirectory() as directory, redirect_stdout(stdout):
            _scenario(Path(directory), model, update)
        self.assertEqual(adapters, [model, model, None])
        self.assertEqual(len(model.results), 2)
        _, vault_printout = stdout.getvalue().split("Model calls: 2; unchanged run: 0")
        self.assertIn("No changes", stdout.getvalue())
        self.assertIn("knowledge/", vault_printout)
        self.assertIn("daily/", vault_printout)
        self.assertIn(_INITIAL, vault_printout)
        self.assertIn(_REVISION, vault_printout)


if __name__ == "__main__":
    unittest.main()
