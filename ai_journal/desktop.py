"""Desktop worker entry point. The source gate only permits built-in synthetic chats."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from . import source
from .__main__ import main as update
from .agent import AgentError, OUTPUT_SCHEMA, _matches, _prompt, parse_response
from .presentation import publish


PROJECTS = {
    "sensor-bench": ("Стенд испытаний датчиков", "Для синтетического стенда принят канал ALPHA."),
    "workshop": ("Учебная мастерская", "Для синтетической мастерской принято питание 12 В."),
    "coolant-pump-trial": (
        "Испытание насоса",
        "Решили завершать испытание синтетического насоса, если температура жидкости достигнет 65 °C.",
    ),
}
STAGES = {
    "configuration": "configuration",
    "lock or recovery": "recovery",
    "checkpoint or managed Markdown": "checkpoint",
    "source missing, unsafe or incomplete": "sources",
    "decision validation": "plans",
    "adapter": "model",
    "proposal validation": "validation",
    "Markdown staging": "staging",
    "transaction (retry to recover)": "commit",
}
MAX_FRAME = 1024 * 1024
MAX_ANSWER = 512 * 1024


class PipeAdapter:
    def __init__(self, emit, inbound, *, cloud):
        self.emit = emit
        self.inbound = inbound
        self.cloud = cloud

    def propose(self, snapshots, knowledge):
        for snapshot in snapshots:
            key = snapshot["origin_ref"].removeprefix("synthetic:")
            project, text = PROJECTS[key]
            messages = [(msg["author"], msg["content"]) for msg in snapshot["messages"]]
            if (snapshot["origin_ref"] != f"synthetic:{key}" or snapshot["platform"] != "synthetic"
                    or snapshot["project"] != project or messages != [("user", text)]):
                raise AgentError("Unexpected synthetic source")
        if self.cloud and knowledge:
            raise AgentError("Cloud trial requires a project without prior knowledge")
        instructions, _, context = _prompt(snapshots, knowledge).rpartition(b"\nDATA JSON\n")
        if not instructions or not context:
            raise AgentError("Invalid request context")
        return self.exchange(instructions, context)

    def exchange(self, instructions, context, *, record_usage=None, record_transport=None, **preview):
        self.emit({"type": "propose", "instructions": instructions.decode(),
                   "context": context.decode(), "schema": OUTPUT_SCHEMA, **preview})
        line = self.inbound.readline(MAX_FRAME + 1)
        if not line.endswith(b"\n") or len(line) > MAX_FRAME:
            raise AgentError("Invalid transport response frame")
        response = json.loads(line)
        if record_transport is not None and isinstance(response, dict) and set(response) == {"transport_failure"}:
            record_transport(response["transport_failure"])
            raise AgentError("Transport failed before returning a proposal")
        keys = {"text", "metrics"} if record_usage is not None else {"text"}
        if not isinstance(response, dict) or not {"text"} <= set(response) <= keys or not isinstance(response["text"], str):
            raise AgentError("Transport did not return a proposal")
        raw = response["text"].encode()
        if len(raw) > MAX_ANSWER:
            raise AgentError("Oversized proposal")
        batch = parse_response(raw)
        if not _matches(batch, OUTPUT_SCHEMA):
            raise AgentError("Full proposal schema required")
        if record_usage is not None:
            record_usage(response.get("metrics"))
        return batch


def run(root, projects, emit, inbound, *, cloud=False):
    if not projects or len(set(projects)) != len(projects) or not set(projects) <= PROJECTS.keys():
        raise ValueError("Select approved synthetic projects")
    secured = source._root(str(root))
    branch = secured / ("synthetic-cloud" if cloud else "synthetic-offline")
    output = secured / "synthetic-offline" / "AI Journal Vault"
    if cloud:
        output /= "Облачное испытание"
    folders = [branch / "runtime", branch / "canonical", output]
    for folder in folders:
        source.check_path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        source.check_path(folder)
    runtime, vault, output = folders
    stage = "configuration"

    def progress(phase):
        nonlocal stage
        stage = STAGES[phase]
        emit({"type": "progress", "stage": stage})

    with TemporaryDirectory(prefix="ai-journal-input-", dir=branch) as directory:
        input_dir = Path(directory)
        chats = {}
        for key in projects:
            project, text = PROJECTS[key]
            filename = key + ".json"
            (input_dir / filename).write_text(json.dumps({
                "complete": True, "messages": [{"author": "user", "content": text}],
            }), encoding="utf-8")
            chats[key] = {"path": filename, "platform": "synthetic", "project": project,
                          "origin_ref": f"synthetic:{key}"}
        config = input_dir / "sources.json"
        config.write_text(json.dumps({"input_root": str(input_dir), "runtime": str(runtime), "chats": chats}),
                          encoding="utf-8")
        adapter = PipeAdapter(emit, inbound, cloud=cloud)
        capture = io.StringIO()
        with redirect_stdout(capture), redirect_stderr(io.StringIO()):
            status = update(["update", "--config", str(config), "--vault", str(vault)],
                            adapter=adapter, progress=progress)
    if status:
        emit({"type": "failure", "code": "update_failed", "stage": stage})
        return 1
    changed = capture.getvalue().startswith("Updated")
    emit({"type": "progress", "stage": "presentation"})
    try:
        home = publish(runtime, vault, output)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        emit({"type": "failure", "code": "publication_failed", "stage": "presentation",
              "canonical_updated": changed})
        return 1
    emit({"type": "result", "home": str(home), "changed": changed})
    return 0


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--cloud", action="store_true")
    parser.add_argument("projects", nargs="+", choices=PROJECTS)
    args = parser.parse_args()
    stream = sys.stdout

    def emit(event):
        print(json.dumps(event, ensure_ascii=True, separators=(",", ":")), file=stream, flush=True)

    try:
        return run(args.root, args.projects, emit, sys.stdin.buffer, cloud=args.cloud)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        emit({"type": "failure", "code": "configuration_failed", "stage": "configuration"})
        return 1


if __name__ == "__main__":
    sys.exit(main())

