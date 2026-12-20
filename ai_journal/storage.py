"""Prepare Markdown under a trusted runtime. No live storage or checkpoint access."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
import json
from hashlib import sha256
from . import catalog
from .source import check_path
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


@dataclass(frozen=True)
class ReviewDecision:
    proposal: str
    choice: str
    result: str | None = None


_REVIEW_DECISION = re.compile(r"Review decision (K-[a-f0-9]{64}) (accept|revise|reject) (K-[a-f0-9]{64}|-)")


@dataclass
class View:
    # Index zero is version one, last is current.
    notes: dict[str, tuple[CheckedOperation, ...]] = field(default_factory=dict)
    conflicts: dict[str, Conflict] = field(default_factory=dict)
    close_intents: dict[str, Resolution] = field(default_factory=dict)
    journal: dict[str, Entry] = field(default_factory=dict)
    decisions: dict[str, tuple[str, Resolution]] = field(default_factory=dict)
    topics: dict[str, catalog.Topic] = field(default_factory=dict)
    reviewed: dict[str, ReviewDecision] = field(default_factory=dict)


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


def _legacy_filenames(view: View) -> dict[str, str]:
    used: dict[str, set[str]] = {}
    names = {}
    for key, history in sorted(view.notes.items()):
        if key not in view.topics:
            project = history[-1]["project"]
            names[key] = catalog.reserve_name(catalog.legacy_title(history[0]["content"]),
                                              used.setdefault(project, set()))
    return names


def _merge(view: View, batch: CheckedBatch, start: str,
           review: ReviewDecision | None = None) -> Entry:
    events = []
    targets = set()
    changes = {}
    occupied: dict[tuple[str, str, str], set[str]] = {}
    legacy = _legacy_filenames(view)
    for key, filename in legacy.items():
        project = view.notes[key][-1]["project"]
        occupied.setdefault((project, catalog.normalized(catalog.UNCATEGORIZED), "assigned"), set()).add(
            catalog.normalized(filename))
    for key, topic in view.topics.items():
        project = view.notes[key][-1]["project"]
        scope = (project, catalog.normalized(topic["category"]), topic["placement"])
        occupied.setdefault(scope, set()).add(catalog.normalized(topic["filename"]))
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
        if action == "create" and "title" in op:
            title, category, placement = (op[field] for field in ("title", "category", "placement"))
            scope = (op["project"], catalog.normalized(category), placement)
            filename = catalog.reserve_name(title, occupied.setdefault(scope, set()))
            view.topics[key] = dict(title=title, category=category, placement=placement, filename=filename)
            op = {field: value for field, value in op.items() if field not in view.topics[key]}
        changes[key] = op
        targets.add(key)
        event = "Review" if view.topics.get(key, {}).get("placement") == "needs_review" else action
        events.append(f"{event} {key} v{len(history)+1} — {op['content']}")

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
    if review is not None:
        decision = _record_review(view, f"Review decision {review.proposal} {review.choice} {review.result or '-'}")
        if (set(changes) != ({decision.result} if decision.result else set())
                or (decision.result and changes[decision.result]["action"]
                    != ("create" if decision.choice == "accept" else "revise"))):
            raise ValueError("Inconsistent review decision")
        events.append(f"Review decision {review.proposal} {review.choice} {review.result or '-'}")
    return Entry(start, batch, tuple(events), tuple(sorted(targets)))


FORMAT = "<!-- ai-journal: escaped-v1 -->"
TOPIC_PREFIX = "<!-- ai-journal: topic-v1 "


def _inline(value: str) -> str:
    if "\r" in value or "\n" in value or value.startswith('"'):
        return json.dumps(value, ensure_ascii=False)
    return value


def _decode(value: str) -> str:
    return json.loads(value) if value.startswith('"') else value


def _quote(value: str, encode) -> str:
    return "\n".join("> " + encode(line) for line in value.split("\n"))


def _reference(root: Path, ref: Reference, encode) -> str:
    snapshot = _identifier(ref["snapshot_id"])
    uri = (root / "snapshots" / f"{snapshot}.json").as_uri()
    return (f"- Source: {ref['source_id']}\n- Snapshot: [{snapshot}](<{uri}>)\n"
            f"- Locator: {ref['locator']}\n- Author: {encode(ref['author'])}\n\n"
            + _quote(ref["quote"], encode))


def _body(root: Path, op: CheckedOperation, encode) -> str:
    return "\n\n".join([
        f"- Project: {encode(op['project'])}\n- Kind: {op['kind']}\n"
        f"- Status: {op['status']}\n- Review: {op['review_status']}",
        _quote(op["content"], encode), "Sources",
        *(_reference(root, ref, encode) for ref in op["source_refs"]),
    ])


def _note(root: Path, view: View, key: str, escaped: bool = True) -> str:
    encode = _inline if escaped else str
    history = view.notes[key]
    sections = [f"# {key}", f"## Current v{len(history)}", _body(root, history[-1], encode),
                "## Version history"]
    if escaped:
        sections.insert(1, FORMAT)
    if key in view.topics:
        sections.insert(2, TOPIC_PREFIX + json.dumps(view.topics[key], ensure_ascii=False, sort_keys=True) + " -->")
    for version, op in enumerate(history[:-1], 1):
        sections.extend([f"### v{version}", _body(root, op, encode)])
    for cid, conflict in view.conflicts.items():
        op = conflict.proposal
        if op["knowledge_id"] == key:
            intent = view.close_intents.get(cid)
            status = "resolved" if intent else conflict.status
            sections.extend([f"## Conflict {cid} ({status}) — v{op['expected_version']}",
                             _body(root, op, encode)])
            if cid in view.decisions:
                decided, intent = view.decisions[cid]
            elif intent:
                decided = next(_day(entry.started_at) for entry in view.journal.values()
                               if intent in entry.batch.close_intents)
            if intent:
                sections.extend([f"### Decision {decided} — {intent.choice}",
                                 _reference(root, intent.source_ref, encode)])
    return "\n\n".join(sections) + "\n"


def _guard(path: Path) -> None:
    check_path(path)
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


def prepare(runtime: Path, baseline: View, batch: CheckedBatch, run: Run, *,
            review: ReviewDecision | None = None) -> Prepared:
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
        if (review is not None or entry.batch != batch or entry.started_at != run["started_at"]
                or entry.input_snapshots != run["input_snapshots"]):
            raise ValueError("Run ID reused")
        if rid != next(reversed(view.journal)):
            return Prepared(view, ())
    else:
        entry = _merge(view, deepcopy(batch), run["started_at"], review)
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


def _unquote(block: str, decode) -> str:
    return "\n".join(decode(line.removeprefix("> ")) for line in block.split("\n"))


def _read_ref(parts: list[str], decode) -> Reference:
    source, link, locator, author = parts.pop(0).split("\n")
    return Reference(source_id=source.removeprefix("- Source: "),
                     snapshot_id=link.split("[", 1)[1].split("]", 1)[0],
                     locator=int(locator.removeprefix("- Locator: ")),
                     author=decode(author.removeprefix("- Author: ")),
                     quote=_unquote(parts.pop(0), decode))


def _read_body(parts: list[str], key: str, action: str, version: int, decode) -> CheckedOperation:
    project, kind, status, review = [line.split(": ", 1)[1]
                                     for line in parts.pop(0).split("\n")]
    content = _unquote(parts.pop(0), decode)
    if parts.pop(0) != "Sources":
        raise ValueError("Missing sources")
    refs = [_read_ref(parts, decode)]
    while parts and parts[0].startswith("- Source: "):
        refs.append(_read_ref(parts, decode))
    return CheckedOperation(action=action, knowledge_id=key, expected_version=version or None,
                            project=decode(project), kind=kind, status=status,
                            review_status=review, content=content, source_refs=refs)


def _read_note(root: Path, view: View, key: str, text: str) -> None:
    parts = text.removesuffix("\n").split("\n\n")
    parts.pop(0)
    escaped = parts[0] == FORMAT
    if escaped:
        parts.pop(0)
    if escaped and parts[0].startswith(TOPIC_PREFIX):
        comment = parts.pop(0)
        if not comment.endswith(" -->"):
            raise ValueError("Invalid knowledge metadata marker")
        topic = json.loads(comment[len(TOPIC_PREFIX):-4])
        if not catalog.topic_fields(topic):
            raise ValueError("Invalid knowledge metadata")
        view.topics[key] = topic
    decode = _decode if escaped else str
    count = int(parts.pop(0).removeprefix("## Current v"))
    current = _read_body(parts, key, "create" if count == 1 else "revise", count - 1, decode)
    parts.pop(0)
    history = []
    while parts and parts[0].startswith("### v"):
        parts.pop(0)
        history.append(_read_body(parts, key, "revise" if history else "create", len(history), decode))
    view.notes[key] = (*history, current)
    while parts:
        _, _, cid, status, _, version = parts.pop(0).split()
        version = int(version[1:])
        op = _read_body(parts, key, "conflict", version, decode)
        if cid in view.conflicts or not 1 <= version <= count:
            raise ValueError("Invalid dispute")
        view.conflicts[cid] = Conflict(cid, op, status.strip("()"))
        if status == "(resolved)":
            _, _, day, _, choice = parts.pop(0).split()
            ref = _read_ref(parts, decode)
            approved = None
            if choice == "revise":
                approved = dict(view.notes[key][version])
                del approved["project"]
            view.decisions[cid] = day, Resolution(cid, key, version, choice, ref, approved)
        elif status != "(open)":
            raise ValueError("Unknown status")
    if _note(root, view, key, escaped) != text:
        raise ValueError("Unexpected knowledge format")


def _record_review(view: View, event: str) -> ReviewDecision:
    match = _REVIEW_DECISION.fullmatch(event)
    if match is None:
        raise ValueError("Invalid review decision")
    proposal, choice, result = match.groups()
    if (proposal in view.reviewed or view.topics.get(proposal, {}).get("placement") != "needs_review"
            or (choice == "reject") != (result == "-")
            or result != "-" and (result not in view.notes
                                   or view.topics.get(result, {}).get("placement") == "needs_review"
                                   or view.notes[result][-1]["project"] != view.notes[proposal][-1]["project"])):
        raise ValueError("Inconsistent review decision")
    decision = ReviewDecision(proposal, choice, None if result == "-" else result)
    view.reviewed[proposal] = decision
    return decision


def _read_daily(view: View, day: str, text: str) -> None:
    start = day + "T00:00:00+00:00"
    parts = text.removesuffix("\n").split("\n\n")
    if _day(start) != day or parts.pop(0) != "# " + day:
        raise ValueError("Invalid daily date")
    while parts[0].startswith("## Run "):
        rid = _identifier(parts.pop(0)[7:])
        events = []
        while parts[0].startswith("- "):
            event = parts.pop(0)[2:]
            if event.startswith("Review decision "):
                _record_review(view, event)
            events.append(event)
        if rid in view.journal or not events:
            raise ValueError("Invalid run")
        # Only dated events are needed for subsequent daily rendering.
        view.journal[rid] = Entry(start, CheckedBatch((), (), (), ""), tuple(events), ())
    if parts.pop(0) != "## Current open disputes" or not (
            parts == ["None"] or parts and all(p.startswith("- ") for p in parts)):
        raise ValueError("Unexpected daily format")


def read_view(runtime: Path, vault: Path) -> tuple[View, dict[Path, str]]:
    view = View()
    hashes = {}
    for folder in ("knowledge", "daily"):
        directory = vault / folder
        check_path(directory)
        if not directory.exists():
            continue
        for path in sorted(directory.iterdir()):
            if path.suffix != ".md":
                continue
            check_path(path)
            if not path.is_file():
                raise ValueError("Expected regular Markdown")
            data = path.read_bytes()
            hashes[path.relative_to(vault)] = sha256(data).hexdigest()
            if folder == "knowledge":
                _read_note(runtime, view, _identifier(path.stem), data.decode())
            else:
                _read_daily(view, path.stem, data.decode())
    return view, hashes
