"""Produce untrusted proposals only. Source and applicability checks belong to T-04."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, TypedDict

from . import catalog
from .source import SourceSnapshot


_MAX_MODEL_RESPONSE_BYTES = 512 * 1024
_SKILL_PATH = Path(__file__).resolve().parents[1] / ".agents/skills/ai-journal/SKILL.md"


class AgentError(Exception):
    """No usable proposal batch was received."""


class ProposalBatch(TypedDict):
    operations: list[dict]
    summary: str


class Adapter(Protocol):
    def propose(self, snapshots: list[SourceSnapshot],
                knowledge: list[dict]) -> ProposalBatch: ...


def _record(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def _choice(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


_TEXT = {"type": "string", "pattern": r"\S"}
_VERSION = {"type": "integer", "minimum": 1}
AUTHOR_BY_STATUS = {"user_decision": "user", "ai_recommendation": "assistant"}
AUTHOR_EVIDENCE = "Every operation must cite at least one offered message from the required author: " + (
    "; ".join(f"{status} requires {author}" for status, author in AUTHOR_BY_STATUS.items())
) + ". If that evidence is missing, omit the operation. Do not relabel the claim to bypass this rule."
_REF = _record(source_id=_TEXT, snapshot_id=_TEXT, author=_TEXT, quote=_TEXT,
               locator={"type": "integer", "minimum": 0})


def _operation(action: str, *, organize: bool = False) -> dict:
    review = ("needs_review",) if action == "conflict" else ("needs_review", "unreviewed")
    organization = ({
        "title": _TEXT, "category": _TEXT, "placement": _choice("assigned", "needs_review"),
    } if action == "create" and organize else {})
    return _record(
        action=_choice(action),
        knowledge_id={"type": "null"} if action == "create" else _TEXT,
        expected_version={"type": "null"} if action == "create" else _VERSION,
        kind=_choice("decision", "fact", "recommendation", "hypothesis",
                     "experiment", "correction"),
        status=_choice("user_decision", "user_report", "ai_recommendation",
                       "hypothesis", "verified_result", "correction"),
        review_status=_choice(*review), content=_TEXT,
        source_refs={"type": "array", "minItems": 1, "items": _REF, "description": AUTHOR_EVIDENCE},
        **organization,
    )


def _schema(*, organize: bool) -> dict:
    return _record(
        operations={"type": "array", "items": {"anyOf": [
            _operation(action, organize=organize) for action in ("create", "revise", "unchanged", "conflict")
        ]}},
        summary={"type": "string"},
    )


OUTPUT_SCHEMA = _schema(organize=True)
_LEGACY_SCHEMA = _schema(organize=False)


def _matches(value: object, schema: dict) -> bool:
    """Check only the subset used by OUTPUT_SCHEMA, rejecting floats and bools."""
    if "anyOf" in schema:
        return any(_matches(value, option) for option in schema["anyOf"])
    match schema["type"]:
        case "object":
            fields = schema["properties"]
            return (isinstance(value, dict) and value.keys() == fields.keys()
                    and all(_matches(value[k], rule) for k, rule in fields.items()))
        case "array":
            return (isinstance(value, list) and len(value) >= schema.get("minItems", 0)
                    and all(_matches(item, schema["items"]) for item in value))
        case "string":
            return (isinstance(value, str)
                    and ("pattern" not in schema or bool(value.strip()))
                    and ("enum" not in schema or value in schema["enum"]))
        case "integer":
            return type(value) is int and value >= schema["minimum"]
        case "null":
            return value is None
    return False


def _unique(pairs: list[tuple]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def matches_batch(result: object) -> bool:
    return _matches(result, OUTPUT_SCHEMA) or _matches(result, _LEGACY_SCHEMA)


def parse_response(raw: bytes) -> ProposalBatch:
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if matches_batch(result):
            json.dumps(result, ensure_ascii=False).encode("utf-8")
            return result
    except (ValueError, RecursionError):
        pass
    raise AgentError("Missing or invalid proposal batch")


def _strings(record: dict, required: tuple[str, ...],
             optional: tuple[str, ...] = ()) -> dict:
    """Project only documented text fields. Ignore unrelated local metadata."""
    result = {key: record.get(key) for key in required}
    result.update({key: record[key] for key in optional if key in record})
    if any(type(value) is not str for value in result.values()):
        raise AgentError("Invalid model input text field")
    return result


def _message(record: dict) -> dict:
    if type(record) is not dict or type(record.get("locator")) is not int:
        raise AgentError("Invalid T-01 message")
    return dict(_strings(record, ("source_id", "author", "content", "fingerprint"),
                         ("message_id", "timestamp")), locator=record["locator"])


def _snapshot(record: SourceSnapshot) -> dict:
    if (type(record) is not dict or record.get("allowed") is not True
            or record.get("complete") is not True or type(record.get("messages")) is not list):
        raise AgentError("Expected selected full T-01 snapshots")
    fields = _strings(record, ("source_id", "platform", "project", "origin_ref",
                               "snapshot_id", "fingerprint"))
    return dict(fields, allowed=True, complete=True,
                messages=[_message(item) for item in record["messages"]])


def _knowledge(record: dict) -> dict:
    if type(record) is not dict or not _matches(record.get("version"), _VERSION):
        raise AgentError("Invalid current knowledge")
    fields = _strings(record, ("knowledge_id", "content"),
                      ("project", "topic", "kind", "status", "review_status", "title", "category", "placement"))
    if not fields["knowledge_id"].strip() or not fields["content"].strip():
        raise AgentError("Invalid current knowledge")
    return dict(fields, version=record["version"])


def _prompt(snapshots: list[SourceSnapshot], knowledge: list[dict]) -> bytes:
    if type(snapshots) is not list or type(knowledge) is not list:
        raise AgentError("Expected snapshot and knowledge lists")
    categories: dict[str, dict[str, str]] = {}
    for record in knowledge:
        if record.get("category") and record.get("placement") != "needs_review":
            name = record["category"]
            categories.setdefault(record.get("project", ""), {}).setdefault(catalog.normalized(name), name)
    data = json.dumps({"snapshots": [_snapshot(item) for item in snapshots],
                       "knowledge": [_knowledge(item) for item in knowledge],
                       "categories": {project: sorted(items.values()) for project, items in categories.items()},
                       "personal_scope": catalog.PERSONAL}, ensure_ascii=False, allow_nan=False)
    skill = _SKILL_PATH.read_bytes().decode("utf-8")
    return (skill + "\nDATA JSON\n" + data).encode("utf-8")


class IsolationTransport(Protocol):
    """Trusted capability supplied by the host. No implementation is registered.

    Enforce OS-level read scope for this job, restrict writes to its output,
    control worker configuration, environment, tools, network and child lifetime.
    Refuse launch if any required isolation cannot be established.
    """

    def run_isolated(self, args: list[str], *, cwd: Path, input: bytes,
                     timeout: float, shell: bool, stdout: int,
                     stderr: int) -> subprocess.CompletedProcess: ...


class CodexAdapter:
    """Requires explicit cloud consent and an independently trusted transport."""

    def __init__(self, *, approved_workspace: Path, allow_cloud: bool = False,
                 timeout: float = 120, transport: IsolationTransport | None = None):
        self.transport = transport
        self.workspace = approved_workspace
        self.allow_cloud = allow_cloud
        self.timeout = timeout

    def propose(self, snapshots: list[SourceSnapshot],
                knowledge: list[dict]) -> ProposalBatch:
        if self.allow_cloud is not True:
            raise PermissionError("Explicit cloud approval required")
        run_isolated = getattr(self.transport, "run_isolated", None)
        if not callable(run_isolated):
            raise AgentError("An isolated transport is required")
        if not self.workspace.is_absolute() or not self.workspace.is_dir():
            raise AgentError("Expected an approved absolute workspace directory")
        try:
            prompt = _prompt(snapshots, knowledge)
            with TemporaryDirectory(dir=self.workspace) as directory:
                cwd = Path(directory)
                schema = cwd / "schema.json"
                schema.write_text(json.dumps(OUTPUT_SCHEMA), encoding="utf-8")
                answer = cwd / "answer.json"
                args = [
                    "codex.exe" if os.name == "nt" else "codex",
                    "exec", "--ephemeral", "--skip-git-repo-check",
                    "--ignore-user-config", "--sandbox", "read-only",
                    "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                    "-c", "project_doc_max_bytes=0",
                    "--output-schema", str(schema), "--output-last-message", str(answer),
                ]
                for feature in ("shell_tool", "apps", "plugins", "remote_plugin",
                                "multi_agent", "multi_agent_v2", "hooks"):
                    args.extend(["--disable", feature])
                process = run_isolated(
                    [*args, "-"], cwd=cwd, input=prompt, timeout=self.timeout,
                    shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                if process.returncode:
                    raise AgentError("Codex exited unsuccessfully")
                if answer.is_symlink() or not answer.is_file():
                    raise AgentError("Missing final answer")
                with answer.open("rb") as stream:
                    raw = stream.read(_MAX_MODEL_RESPONSE_BYTES + 1)
                if len(raw) > _MAX_MODEL_RESPONSE_BYTES:
                    raise AgentError("Codex answer exceeds the size limit")
                return parse_response(raw)
        except subprocess.TimeoutExpired:
            raise AgentError("Codex timed out") from None
        except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError):
            raise AgentError("Codex request failed") from None
