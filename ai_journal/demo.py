"""A real Codex run over a fixed synthetic conversation and a disposable vault."""

from collections.abc import Callable
import json
from pathlib import Path
import shutil
import sys
from tempfile import gettempdir
from uuid import uuid4

from . import storage
from .agent import AgentError
from .demo_transport import DemoCodex, approved_codex
from .source import check_path

_PROJECT = "synthetic-telescope"
_INITIAL = "For the fictional telescope test, I have decided to use calibration profile ALPHA."
_REVISION = "I revoke the choice of ALPHA. The decision is final: use calibration profile BETA for the same fictional telescope test."
_Update = Callable[..., int]


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _chat(path: Path, *messages: str) -> None:
    _write_json(path, {"complete": True, "messages": [
        {"author": "user", "content": text} for text in messages
    ]})


def _expected(demo: DemoCodex, action: str) -> None:
    if demo.failure:
        raise AgentError(demo.failure)
    if not demo.results:
        raise AgentError("The demo returned no real model result")
    result = demo.results[-1]
    print(f"Model call {len(demo.results)} ({result.elapsed:.2f}s)")
    print(json.dumps(result.batch, ensure_ascii=False, indent=2))
    print("Usage:", json.dumps(result.usage) if result.usage else "unavailable")
    if [op["action"] for op in result.batch["operations"]] != [action]:
        raise AgentError(f"The model did not propose the expected demo action ({action})")


def _scenario(root: Path, model: DemoCodex, update: _Update) -> None:
    source, runtime, vault = (root / name for name in ("input", "runtime", "vault"))
    source.mkdir()
    vault.mkdir()
    config = root / "sources.local.json"
    chat = source / "demo.json"
    _write_json(config, {"input_root": str(source), "runtime": str(runtime), "chats": {
        "demo": {"path": chat.name, "platform": "local", "project": _PROJECT, "origin_ref": "demo-chat"},
    }})
    args = ["update", "--config", str(config), "--vault", str(vault)]

    for action, messages in (("create", (_INITIAL,)), ("revise", (_INITIAL, _REVISION))):
        _chat(chat, *messages)
        status = update(args, adapter=model)
        _expected(model, action)
        if status:
            raise AgentError(f"The Python update rejected the demo {action} run")

    view, _ = storage.read_view(runtime.resolve(strict=True), vault)
    histories = list(view.notes.values())
    if (len(histories) != 1 or len(histories[0]) != 2 or len(view.journal) != 2
            or len(model.results) != 2):
        raise AgentError("The demo did not produce a two-version history and two journal runs")
    history = histories[0]
    if not all(any(ref["locator"] == index for ref in version["source_refs"])
               for index, version in enumerate(history)):
        raise AgentError("The demo history did not retain both decision references")
    if "ALPHA" not in history[0]["content"].upper() or "BETA" not in history[1]["content"].upper():
        raise AgentError("The demo history did not identify ALPHA and BETA")

    paths = sorted((*vault.glob("knowledge/*.md"), *vault.glob("daily/*.md")))
    before = {path: path.read_bytes() for path in [*paths, runtime / "state.json"]}
    if update(args) or len(model.results) != 2 or model.failure:
        raise AgentError("The unchanged demo run did not skip the model")
    after = sorted((*vault.glob("knowledge/*.md"), *vault.glob("daily/*.md")))
    if after != paths or any(path.read_bytes() != data for path, data in before.items()):
        raise AgentError("The unchanged demo run changed its Markdown or checkpoint")
    print("Model calls: 2; unchanged run: 0")
    for path in paths:
        print(f"\n--- {path.relative_to(vault).as_posix()} ---")
        print(before[path].decode("utf-8"), end="")


def run_demo(update: _Update) -> int:
    try:
        executable = approved_codex()
        temporary = Path(gettempdir()).absolute()
        check_path(temporary)
        temporary = temporary.resolve(strict=True)
        root = temporary / ("ai-journal-demo-" + uuid4().hex)
        root.mkdir()
        try:
            _scenario(root, DemoCodex(executable, root), update)
        finally:
            if root.resolve(strict=True).parent != temporary:
                raise AgentError("Demo cleanup target is outside the temporary directory")
            shutil.rmtree(root)
        return 0
    except (AgentError, OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, AgentError) else type(exc).__name__
        print("Demo failed:", reason, file=sys.stderr)
        return 1
