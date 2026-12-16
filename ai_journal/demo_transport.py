"""Run the built-in synthetic demo with the native ChatGPT Codex login."""

from dataclasses import dataclass
from hashlib import file_digest
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
from threading import Thread
from time import monotonic

from .agent import (
    AgentError, OUTPUT_SCHEMA, ProposalBatch, _MAX_MODEL_RESPONSE_BYTES, _prompt, _unique, parse_response,
)
from .source import SourceSnapshot, check_path

MODEL = "gpt-6.1-sol"
_CODEX_SHA256 = "a7e945068d6eee4c2f6ffbaf0e7532fb1f2fbee787f87c967c0303d81a19b03b"

_MAX_OUTPUT = _MAX_MODEL_RESPONSE_BYTES
_MAX_SETUP_OUTPUT = 4 * 1024 * 1024
_CAPTURE_CHUNK = 64 * 1024
_DISABLED = (
    "shell_tool", "code_mode", "send_message_to_user_async", "view_image",
    "image_generation", "browser_use", "browser_use_external", "computer_use",
    "apps", "plugins", "remote_plugin", "multi_agent", "multi_agent_v2", "hooks",
    "skill_mcp_dependency_install", "tool_suggest", "goals", "sleep_tool",
    "shell_snapshot", "shell_snapshot_v2", "memories", "statsig_gates",
    "workspace_dependencies",
)
_SYSTEM_ENV = {
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT",
    "PROCESSOR_ARCHITECTURE", "PROGRAMDATA",
}
_CHATGPT_LOGIN = "Logged in using ChatGPT"


def approved_codex() -> Path:
    if os.name != "nt":
        raise AgentError("The real demo requires Windows with MXC")
    executable = shutil.which("codex.exe")
    if executable is None:
        raise AgentError("The verified Codex CLI 0.177.4 was not found on PATH")
    try:
        path = Path(executable).resolve(strict=True)
        with path.open("rb") as binary:
            digest = file_digest(binary, "sha256").hexdigest()
    except OSError:
        raise AgentError("Could not verify the Codex executable") from None
    if digest != _CODEX_SHA256:
        raise AgentError("Codex executable differs from the verified Windows CLI 0.177.4")
    return path


def _worker_env(executable: Path, job: Path, auth_home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _SYSTEM_ENV}
    env.update({key: str(job) for key in (
        "USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP",
    )})
    env.update(CODEX_HOME=str(auth_home), PATH=str(executable.parent))
    return env


def _path(path: Path) -> str:
    return json.dumps(path.as_posix(), ensure_ascii=False)


def _sandbox(executable: Path, job: Path, readable: tuple[Path, ...],
             *, demo_home: Path | None = None) -> list[str]:
    writable = (job,) if demo_home is None else (job, demo_home)
    rules = [*(f"{_path(path)}='write'" for path in writable),
             *(f"{_path(path)}='read'" for path in (executable, *readable))]
    profile = "permissions.journal-demo={filesystem={" + ",".join(rules) + "},network={enabled=true}}"
    return [
        str(executable), "-c", "windows.sandbox=mxc", "sandbox", "--include-managed-config",
        "--permission-profile", "journal-demo", "-c", profile, "--", str(executable),
    ]


def _invoke(executable: Path, job: Path, auth_home: Path, args: list[str],
            *, prompt: bytes | None = None, timeout: int = 15) -> subprocess.CompletedProcess:
    deadline = monotonic() + timeout
    results = Queue()
    stdout_limit = _MAX_OUTPUT if prompt is not None else _MAX_SETUP_OUTPUT

    def capture(label, stream, limit):
        try:
            captured = bytearray()
            with stream:
                while chunk := stream.read1(min(_CAPTURE_CHUNK, limit + 1 - len(captured))):
                    if len(captured) + len(chunk) > limit:
                        raise AgentError(f"Codex {label} exceeded the capture limit")
                    captured.extend(chunk)
            results.put((label, bytes(captured)))
        except (AgentError, OSError) as exc:
            results.put((label, exc))

    def send(stream):
        try:
            with stream:
                stream.write(prompt)
        except BrokenPipeError:
            pass
        except OSError as exc:
            results.put(("stdin", exc))
            return
        results.put(("stdin", None))

    process = None
    try:
        process = subprocess.Popen(
            args, cwd=job, env=_worker_env(executable, job, auth_home),
            stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        Thread(target=capture, args=("stdout", process.stdout, stdout_limit), daemon=True).start()
        Thread(target=capture, args=("stderr", process.stderr, _MAX_OUTPUT), daemon=True).start()
        if process.stdin is not None:
            Thread(target=send, args=(process.stdin,), daemon=True).start()
        output = {}
        for _ in range(2 if prompt is None else 3):
            label, value = results.get(timeout=max(0, deadline - monotonic()))
            if isinstance(value, Exception):
                raise value
            output[label] = value
        code = process.wait(timeout=max(0, deadline - monotonic()))
        return subprocess.CompletedProcess(args, code, output["stdout"], output["stderr"])
    except (Empty, subprocess.TimeoutExpired):
        raise AgentError("The MXC Codex process timed out") from None
    except OSError as exc:
        raise AgentError(f"Cannot read or start Codex under MXC ({type(exc).__name__})") from None
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()


def _login_command(executable: Path, job: Path, demo_home: Path) -> list[str]:
    return [*_sandbox(executable, job, (), demo_home=demo_home), "-c", f"log_dir={_path(job)}",
            "-c", 'cli_auth_credentials_store="file"', "login", "status"]


def _demo_home() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if not local or not Path(local).is_absolute():
        raise AgentError("LOCALAPPDATA must name an absolute local directory")
    home = Path(local) / "AIJournal-CodexDemo"
    primary = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    excluded = [primary, Path(__file__).resolve().parents[1], Path.home() / "OneDrive"]
    excluded.extend(Path(os.environ[key]) for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
                    if os.environ.get(key))
    check_path(home)
    home = home.resolve()
    if any(home.is_relative_to(root.resolve()) or root.resolve().is_relative_to(home)
           for root in excluded):
        raise AgentError("The demo CODEX_HOME overlaps the regular profile, repository or OneDrive")
    home.mkdir(exist_ok=True)
    return home


def saved_chatgpt_home(executable: Path, job: Path) -> Path:
    home = _demo_home()
    entry = home / "auth.json"
    check_path(entry)
    if not entry.is_file():
        raise AgentError("Sign in to ChatGPT in the separate demo CODEX_HOME first (see README)")
    result = _invoke(executable, job, home, _login_command(executable, job, home))
    lines = (result.stdout + b"\n" + result.stderr).decode("utf-8", errors="replace").splitlines()
    if result.returncode != 0 or _CHATGPT_LOGIN not in {line.strip() for line in lines}:
        raise AgentError(_failure(result, "Saved ChatGPT login is unavailable in MXC"))
    return home


def _text_only_catalog(raw: bytes) -> bytes:
    try:
        choices = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)["models"]
        model, = (model for model in choices if model["slug"] == MODEL)
        model.update(
            shell_type="disabled", apply_patch_tool_type=None, supports_search_tool=False,
            experimental_supported_tools=[], input_modalities=["text"], model_messages=None,
            base_instructions="Process the supplied synthetic evidence and return the requested JSON.",
        )
        return json.dumps({"models": [model]}, ensure_ascii=False).encode("utf-8")
    except (KeyError, TypeError, ValueError, RecursionError):
        raise AgentError("Cannot select the text-only model from the verified Codex catalog") from None


def _prepare_catalog(executable: Path, job: Path) -> Path:
    # Bundled lookup is offline, uses a fresh CODEX_HOME, and never loads auth.
    args = [*_sandbox(executable, job, ()), "debug", "models", "--bundled"]
    result = _invoke(executable, job, job, args)
    if result.returncode:
        raise AgentError(_failure(result, "Bundled Codex catalog is unavailable in MXC"))
    catalog = job / "text-only-models.json"
    catalog.write_bytes(_text_only_catalog(result.stdout))
    return catalog


def _command(executable: Path, job: Path, auth_home: Path, catalog: Path) -> list[str]:
    inner = f"filesystem={{{_path(job)}='read'}}"
    args = [
        *_sandbox(executable, job, (catalog,), demo_home=auth_home), "exec", "--json", "--ephemeral",
        "--ignore-user-config", "--ignore-rules", "--strict-config", "--skip-git-repo-check",
        "--color", "never", "--model", MODEL, "--output-schema", str(job / "schema.json"),
        "-c", f"model_catalog_json={_path(catalog)}", "-c", 'model_provider="openai"',
        "-c", 'cli_auth_credentials_store="file"', "-c", 'forced_login_method="chatgpt"',
        "-c", f"log_dir={_path(job)}", "-c", f"sqlite_home={_path(job)}",
        "-c", 'windows.sandbox="mxc"', "-c", 'approval_policy="never"',
        "-c", 'web_search="disabled"', "-c", "analytics.enabled=false",
        "-c", "feedback.enabled=false", "-c", "project_doc_max_bytes=0",
        "-c", "include_environment_context=false", "-c", "include_apps_instructions=false",
        "-c", "include_collaboration_mode_instructions=false",
        "-c", "include_permissions_instructions=false",
        "-c", "tools.update_plan.enabled=false",
        "-c", "tools.experimental_request_user_input.enabled=false",
        "-c", "mcp_servers={}", "-c", 'default_permissions="journal-tools"',
        "-c", "permissions.journal-tools={" + inner + ",network={enabled=false}}",
    ]
    for feature in _DISABLED:
        args.extend(("--disable", feature))
    return [*args, "-"]


_CODEX_WEBSOCKET = r"wss://chatgpt\.com/backend-api/codex/responses"
_HTTP_403 = "unexpected status 403 Forbidden"
_HTTP_403_HTML = re.escape(_HTTP_403) + (
    r":\s*<html(?:\s|>)[\s\S]*, url: " + _CODEX_WEBSOCKET + r"(?:, cf-ray: [a-zA-Z0-9-]+)?"
)


def _is_native_reconnect(message: object) -> bool:
    if not isinstance(message, str):
        return False
    retry = re.fullmatch(r"Reconnecting\.\.\. ([1-9][0-9]*)/([1-9][0-9]*) \(([\s\S]+)\)", message)
    if not retry:
        return False
    attempt, total, reason = retry.groups()
    if (len(attempt), attempt) > (len(total), total):
        return False
    return reason == "request timed out" or re.fullmatch(
        _CODEX_WEBSOCKET + "|" + _HTTP_403_HTML, reason
    ) is not None


def _is_native_https_fallback(message: object) -> bool:
    if not isinstance(message, str):
        return False
    prefix = "Falling back from WebSockets to HTTPS transport. "
    if not message.startswith(prefix):
        return False
    reason = message[len(prefix):]
    return reason in (_HTTP_403, "request timed out") or re.fullmatch(_HTTP_403_HTML, reason) is not None


def _failure(result: subprocess.CompletedProcess, operation: str) -> str:
    # Report status and failure category without echoing provider bodies or credentials.
    output = (result.stdout + b"\n" + result.stderr).decode("utf-8", errors="replace")
    status = re.findall(r"(?:unexpected status|HTTP(?: error)?)\s+(\d{3})\b", output)
    if status:
        detail = f"HTTP {status[-1]}"
    elif "failed to initialize in-process app-server client" in output and "os error 5" in output:
        detail = "failed to initialize in-process app-server client: Windows access denied (os error 5)"
    elif "os error 5" in output:
        detail = "Windows access denied (os error 5)"
    elif "Login required" in output or "Not logged in" in output:
        detail = "Codex reports no active login"
    else:
        detail = "Codex did not complete successfully"
    return f"{operation}: {detail} (exit {result.returncode})"


@dataclass(frozen=True)
class ModelResult:
    batch: ProposalBatch
    elapsed: float
    usage: dict[str, int]


def _redacted_error_message(value: object) -> str:
    if not isinstance(value, str):
        return "[message missing]"
    value = " ".join(value.split())
    masks = (
        (r"(?i)\b(?:bearer|basic)\s+[^\s,;]+", "[redacted authorization]"),
        (r"""(?ix)
             \b(?:authorization|cookie|set-cookie|[a-z_]*token|[a-z_]*api[_ -]?key|
             password|client[_ -]?secret|credential|session[_ -]?id)
             ["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^ ,;]+)
          """, "[redacted credential]"),
        (r"""(?i)\b(?:https?|wss?|file)://[^\s<>"']+""", "[redacted URL]"),
        (r"""(?i)(?:"(?:[a-z]:[\\/]|\\\\)[^"]*"|\x60(?:[a-z]:[\\/]|\\\\)[^\x60]*\x60|(?:[a-z]:[\\/]|\\\\)[^\s<>"']+)""",
         "[redacted path]"),
        (r"""(?<![\w/])/(?:[^/\s<>"']+/)+[^\s<>"']+""", "[redacted path]"),
        (r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "[redacted email]"),
        (r"\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|eyJ)[A-Za-z0-9._=-]+", "[redacted token]"),
        (r"(?<!\w)[A-Za-z0-9_+/=-]{28,}(?!\w)", "[redacted value]"),
    )
    for pattern, replacement in masks:
        value = re.sub(pattern, replacement, value)
    cleaned = "".join(char for char in value if char.isprintable())
    return cleaned[:800] + ("..." if len(cleaned) > 800 else "")


def _error_detail(message: object) -> str:
    if os.environ.get("AI_JOURNAL_DEMO_ERROR_DETAIL") != "1":
        return ""
    return ": " + _redacted_error_message(message)


def _read_events(raw: bytes, elapsed: float) -> ModelResult:
    answers = []
    phase = "thread"
    try:
        if len(raw) > _MAX_OUTPUT:
            raise ValueError
        for line in raw.decode("utf-8").splitlines():
            event = json.loads(line, object_pairs_hook=_unique)
            kind = event["type"]
            if phase == "thread" and kind == "thread.started":
                phase = "startup"
                continue
            if phase == "startup":
                if kind == "turn.started":
                    phase = "items"
                    continue
            if kind == "error":
                message = event.get("message")
                if phase in {"startup", "items"} and _is_native_reconnect(message):
                    continue
                raise AgentError("Codex rejected top-level error" + _error_detail(message))
            if phase != "items":
                raise AgentError("Codex events arrived outside a single ordered turn")
            if kind == "turn.completed":
                counters = event.get("usage", {})
                phase = "done"
                continue
            if kind not in {"item.started", "item.updated", "item.completed"}:
                raise AgentError("Codex reported an error or an unexpected event")
            item = event["item"]
            item_kind = item["type"]
            if (kind == "item.completed" and item_kind == "error"
                    and _is_native_https_fallback(item.get("message"))):
                continue
            if item_kind not in {"reasoning", "agent_message"}:
                diagnostic_types = ("error", "command_execution", "file_change",
                                    "mcp_tool_call", "web_search", "collab_tool_call")
                label = item_kind if item_kind in diagnostic_types else "unrecognized item type"
                detail = ""
                if item_kind == "error" and kind == "item.completed":
                    detail = _error_detail(item.get("message"))
                raise AgentError(f"Codex emitted an unexpected tool or item event: {kind}/{label}{detail}")
            if kind == "item.completed" and item["type"] == "agent_message":
                answers.append(item["text"].encode("utf-8"))
        if phase != "done" or len(answers) != 1:
            raise AgentError("Codex did not return exactly one completed JSON answer")
        usage = {key: value for key, value in counters.items()
                 if key in {"input_tokens", "cached_input_tokens", "output_tokens",
                            "reasoning_output_tokens"} and type(value) is int and value >= 0}
        return ModelResult(parse_response(answers[0]), elapsed, usage)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise AgentError("Malformed Codex JSON events") from None


def _run(executable: Path, job: Path, auth_home: Path, catalog: Path, prompt: bytes) -> ModelResult:
    (job / "schema.json").write_text(json.dumps(OUTPUT_SCHEMA), encoding="utf-8")
    started = monotonic()
    process = _invoke(executable, job, auth_home, _command(executable, job, auth_home, catalog),
                      prompt=prompt, timeout=150)
    if process.returncode:
        raise AgentError(_failure(process, "ChatGPT Codex demo failed"))
    return _read_events(process.stdout, monotonic() - started)


class DemoCodex:
    """Give the trusted coordinator only validated proposals and technical metrics."""

    def __init__(self, executable: Path, scratch: Path):
        self.executable = executable
        self.scratch = scratch
        configured = os.environ.get("AI_JOURNAL_DEMO_MAX_CALLS", "2")
        if not re.fullmatch(r"[0-9]{1,6}", configured):
            raise AgentError("AI_JOURNAL_DEMO_MAX_CALLS must be an integer from 0 to 999999")
        self.max_calls = int(configured)
        self.attempts = 0
        self.results: list[ModelResult] = []
        self.failure: str | None = None
        setup = scratch / "codex-setup"
        setup.mkdir()
        self.auth_home = saved_chatgpt_home(executable, setup)
        self.catalog = _prepare_catalog(executable, setup)

    def propose(self, snapshots: list[SourceSnapshot], knowledge: list[dict]) -> ProposalBatch:
        try:
            if self.attempts >= self.max_calls:
                raise AgentError(f"Demo model call quota exhausted ({self.attempts}/{self.max_calls})")
            if self.failure:
                raise AgentError("The demo stopped after a failed model call")
            job = self.scratch / f"codex-{self.attempts + 1}"
            job.mkdir()
            prompt = _prompt(snapshots, knowledge)
            self.attempts += 1
            result = _run(self.executable, job, self.auth_home, self.catalog, prompt)
            self.results.append(result)
            return result.batch
        except AgentError as exc:
            self.failure = str(exc)
            raise
        except OSError:
            self.failure = "Cannot prepare the private Codex demo directory"
            raise AgentError(self.failure) from None
