"""Prepare Markdown under a trusted runtime. No live storage or checkpoint access."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
import shutil
from uuid import uuid4

from .state import Run
from .validate import CheckedBatch, CheckedOperation, Conflict, Reference, Resolution


@dataclass(frozen=True)
class Entry:
    started_at: str
    batch: CheckedBatch
    events: tuple[str, ...]
    targets: tuple[str, ...]
    input_snapshots: dict[str, str] = field(default_factory=dict)


@dataclass
class View:
    # Index zero is version one, last is current.
    notes: dict[str, tuple[CheckedOperation, ...]] = field(default_factory=dict)
    conflicts: dict[str, Conflict] = field(default_factory=dict)
    close_intents: dict[str, Resolution] = field(default_factory=dict)
    journal: dict[str, Entry] = field(default_factory=dict)


@dataclass(frozen=True)
class Artifact:
    staged: Path
    target: Path


@dataclass(frozen=True)
class Prepared:
    view: View
    artifacts: tuple[Artifact, ...]


def _identifier(value: str) -> str:
    if (not re.fullmatch(r"[\w-][\w.-]*", value) or value.endswith(".")
            or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]",
                            value.split(".")[0], re.I)):
        raise ValueError("Unsafe identifier")
    return value


def _day(start: str) -> str:
    stamp = datetime.fromisoformat(start)
    if stamp.utcoffset() is None:
        raise ValueError("Missing run offset")
    return stamp.date().isoformat()


def _merge(view: View, batch: CheckedBatch, start: str) -> Entry:
    events = []
    targets = set()
    changes = {}
    for op in batch.operations:
        key = _identifier(op["knowledge_id"])
        history = view.notes.get(key, ())
        action = op["action"]
        if action == "unchanged":
            if not history or op["expected_version"] not in (None, len(history)):
                raise ValueError("Stale unchanged")
            continue
        if (key in changes or action != ("revise" if history else "create")
                or op["expected_version"] != (len(history) or None)):
            raise ValueError("Inconsistent version")
        changes[key] = op
        targets.add(key)
        events.append(f"{action} {key} v{len(history)+1} — {op['content']}")

    for conflict in batch.conflicts:
        cid = _identifier(conflict.conflict_id)
        op = conflict.proposal
        key = _identifier(op["knowledge_id"])
        if (cid in view.conflicts or conflict.status != "open" or key in changes
                or key not in view.notes or op["expected_version"] != len(view.notes[key])):
            raise ValueError("Invalid conflict target")
        view.conflicts[cid] = conflict
        targets.add(key)
        events.append(f"Open conflict {cid} on {key} — {op['content']}")

    pending = set(view.close_intents)
    for intent in batch.close_intents:
        cid = _identifier(intent.conflict_id)
        key = _identifier(intent.knowledge_id)
        prior = view.close_intents.get(cid)
        if prior == intent:
            if key in changes and cid in pending:
                raise ValueError("Pending resolution cannot authorize another change")
            continue
        conflict = view.conflicts.get(cid)
        if (prior or not conflict or conflict in batch.conflicts or conflict.status != "open"
                or conflict.proposal["knowledge_id"] != key or key not in view.notes
                or intent.expected_version != len(view.notes[key])
                or conflict.proposal["expected_version"] != intent.expected_version
                or intent.choice != ("revise" if key in changes else "keep")):
            raise ValueError("Inconsistent resolution")
        view.close_intents[cid] = intent
        targets.add(key)
        events.append(f"Decision {cid} on {key} — {intent.choice}")

    for cid, conflict in view.conflicts.items():
        if (conflict.status == "open" and conflict.proposal["knowledge_id"] in changes
                and cid not in {i.conflict_id for i in batch.close_intents}):
            raise ValueError("Unresolved conflict")
    for key, op in changes.items():
        view.notes[key] = (*view.notes.get(key, ()), op)
    return Entry(start, batch, tuple(events), tuple(sorted(targets)))


def _quote(value: str) -> str:
    return "\n".join("> " + line for line in value.splitlines())


def _reference(root: Path, ref: Reference) -> str:
    snapshot = _identifier(ref["snapshot_id"])
    uri = (root / "snapshots" / f"{snapshot}.json").as_uri()
    return (f"- Source: {ref['source_id']}\n- Snapshot: [{snapshot}](<{uri}>)\n"
            f"- Locator: {ref['locator']}\n- Author: {ref['author']}\n\n"
            + _quote(ref["quote"]))


def _body(root: Path, op: CheckedOperation) -> str:
    return "\n\n".join([
        f"- Project: {op['project']}\n- Kind: {op['kind']}\n"
        f"- Status: {op['status']}\n- Review: {op['review_status']}",
        _quote(op["content"]), "Sources",
        *(_reference(root, ref) for ref in op["source_refs"]),
    ])


def _note(root: Path, view: View, key: str) -> str:
    history = view.notes[key]
    sections = [f"# {key}", f"## Current v{len(history)}", _body(root, history[-1]),
                "## Version history"]
    for version, op in enumerate(history[:-1], 1):
        sections.extend([f"### v{version}", _body(root, op)])
    for cid, conflict in view.conflicts.items():
        op = conflict.proposal
        if op["knowledge_id"] == key:
            intent = view.close_intents.get(cid)
            status = "resolved" if intent else conflict.status
            sections.extend([f"## Conflict {cid} ({status}) — v{op['expected_version']}",
                             _body(root, op)])
            if intent:
                decided = next(_day(entry.started_at) for entry in view.journal.values()
                               if intent in entry.batch.close_intents)
                sections.extend([f"### Decision {decided} — {intent.choice}",
                                 _reference(root, intent.source_ref)])
    return "\n\n".join(sections) + "\n"


def _guard(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("Linked staging component")


def _publish(root: Path, rid: str, files: dict[Path, bytes], *,
             verify_only: bool) -> tuple[Artifact, ...]:
    staging = root / "staging"
    dest = staging / rid
    _guard(staging)
    _guard(dest)
    artifacts = tuple(Artifact(dest / path, path) for path in files)
    if dest.exists():
        for item in artifacts:
            _guard(item.staged.parent)
            _guard(item.staged)
            if item.staged.read_bytes() != files[item.target]:
                raise ValueError("Run already staged with different content")
        return artifacts
    if verify_only:
        return ()
    staging.mkdir(parents=True, exist_ok=True)
    temp = staging / (".prepare-" + uuid4().hex)
    temp.mkdir()
    try:
        for target, data in files.items():
            path = temp / target
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        temp.rename(dest)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return artifacts


def prepare(runtime: Path, baseline: View, batch: CheckedBatch, run: Run) -> Prepared:
    """Supply a dedicated runtime and the complete prior view for this project."""
    root = runtime.absolute()
    _guard(root)
    rid = _identifier(run["run_id"])
    view = deepcopy(baseline)
    if run["status"] == "failed":
        return Prepared(view, ())
    day = _day(run["started_at"])
    entry = view.journal.get(rid)
    replay = entry is not None
    if entry:
        if (entry.batch != batch or entry.started_at != run["started_at"]
                or entry.input_snapshots != run["input_snapshots"]):
            raise ValueError("Run ID reused")
        if rid != next(reversed(view.journal)):
            return Prepared(view, ())
    else:
        entry = _merge(view, deepcopy(batch), run["started_at"])
        if not entry.events:
            return Prepared(view, ())
        entry.input_snapshots.update(deepcopy(run["input_snapshots"]))
        view.journal[rid] = entry

    keys = {_identifier(k).upper() for k in view.notes}
    if len(keys) != len(view.notes):
        raise ValueError("Ambiguous target names")
    files = {Path("knowledge") / f"{_identifier(key)}.md":
             _note(root, view, key).encode("utf-8") for key in entry.targets}
    lines = [f"# {day}"]
    for run_id, item in view.journal.items():
        if _day(item.started_at) == day:
            lines.append(f"## Run {run_id}")
            lines.extend("- " + " ".join(event.splitlines()) for event in item.events)
    lines.append("## Current open disputes")
    disputes = []
    for cid, conflict in view.conflicts.items():
        if conflict.status == "open" and cid not in view.close_intents:
            op = conflict.proposal
            key = _identifier(op["knowledge_id"])
            summary = " ".join(op["content"].splitlines())
            disputes.append(f"- {cid} on [{key}](../knowledge/{key}.md) "
                            f"— v{op['expected_version']} — {summary}")
    lines.extend(disputes or ["None"])
    files[Path("daily") / f"{day}.md"] = ("\n\n".join(lines) + "\n").encode("utf-8")
    return Prepared(view, _publish(root, rid, files, verify_only=replay))
