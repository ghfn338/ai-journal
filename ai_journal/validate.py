"""Pure T-04 checks. The caller supplies current state and authenticates decisions."""

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal, NotRequired, Sequence, TypedDict

from . import agent, catalog, source
from .agent import ProposalBatch
from .source import SourceSnapshot


class Reference(TypedDict):
    source_id: str
    snapshot_id: str
    locator: int
    author: str
    quote: str


class CheckedOperation(TypedDict):
    action: str
    knowledge_id: str
    expected_version: int | None
    project: str
    kind: str
    status: str
    review_status: str
    content: str
    source_refs: list[Reference]
    title: NotRequired[str]
    category: NotRequired[str]
    placement: NotRequired[str]


@dataclass(frozen=True)
class Conflict:
    conflict_id: str
    proposal: CheckedOperation
    status: Literal["open", "resolved"] = "open"


@dataclass(frozen=True)
class Resolution:
    conflict_id: str
    knowledge_id: str
    expected_version: int
    choice: Literal["keep", "revise"]
    source_ref: Reference
    approved_revision: dict | None = None  # Exact T-03 operation approved by the user.


@dataclass(frozen=True)
class CheckedBatch:
    operations: tuple[CheckedOperation, ...]
    conflicts: tuple[Conflict, ...]
    close_intents: tuple[Resolution, ...]
    summary: str


class ValidationRejection(ValueError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.operation: int | None = None
        self.reference: int | None = None

    def diagnostic(self) -> dict[str, str | int]:
        details: dict[str, str | int] = {"reason": self.reason}
        if self.operation is not None:
            details["operation"] = self.operation
        if self.reference is not None:
            details["reference"] = self.reference
        return details


_REASONS = {
    "Invalid T-03 batch": "batch_schema",
    "Invalid input lists": "input_lists",
    "Invalid or duplicate source": "invalid_source_snapshot",
    "Invalid message": "invalid_source_message",
    "Invalid snapshot fingerprint": "invalid_snapshot_fingerprint",
    "Invalid reference": "reference_schema",
    "Invalid conflict": "invalid_conflict_state",
    "Invalid conflict target": "invalid_conflict_target",
    "Ambiguous open conflicts": "ambiguous_open_conflicts",
    "Expected trusted resolution": "untrusted_resolution",
    "Unknown or closed conflict": "unknown_or_closed_conflict",
    "Invalid or repeated resolution": "invalid_or_repeated_resolution",
    "Invalid choice or revision": "invalid_resolution_choice",
    "Duplicate knowledge ID": "duplicate_knowledge_id",
    "Invalid project": "invalid_project",
    "Mixed projects": "mixed_project_references",
    "Missing author evidence": "missing_author_evidence",
    "Knowledge ID collision": "knowledge_already_exists",
    "Organization label too long": "organization_label_too_long",
    "The item's scope needs user review": "placement_requires_review",
    "Repeated target": "repeated_target",
    "Ambiguous project for duplicate check": "ambiguous_duplicate_project",
    "Duplicate content": "duplicate_content",
    "Repeated conflict": "repeated_conflict",
    "Missing matching approval": "missing_matching_approval",
    "Missing approved revision": "missing_approved_revision",
}


def _require(condition: bool, message: str, reason: str | None = None) -> None:
    if not condition:
        raise ValidationRejection(reason or _REASONS[message], message)


def _selected(snapshots: list[SourceSnapshot]) -> dict[str, SourceSnapshot]:
    selected = {}
    for item in snapshots:
        snap = agent._snapshot(item)
        sid = snap["source_id"]
        _require(bool(re.fullmatch("[0-9a-f]{64}", sid)) and sid not in selected
                 and all(snap[k].strip() for k in ("project", "platform", "origin_ref")),
                 "Invalid or duplicate source")
        for i, msg in enumerate(snap["messages"]):
            raw = {k: v for k, v in msg.items() if k not in ("source_id", "locator", "fingerprint")}
            _require(msg == source._message(raw, sid, i), "Invalid message")
        body = {k: v for k, v in snap.items() if k not in ("snapshot_id", "fingerprint")}
        _require(snap["snapshot_id"] == snap["fingerprint"] == source._digest(source._canonical(body)),
                 "Invalid snapshot fingerprint")
        selected[sid] = snap
    return selected


def _project(ref: Reference, selected: dict[str, SourceSnapshot]) -> str:
    _require(agent._matches(ref, agent._REF), "Invalid reference")
    snap = selected.get(ref["source_id"])
    _require(snap is not None, "Unknown source or locator", "source_not_offered")
    _require(snap["snapshot_id"] == ref["snapshot_id"], "Unknown source or locator", "snapshot_mismatch")
    i = ref["locator"]
    _require(i < len(snap["messages"]), "Unknown source or locator", "locator_out_of_range")
    msg = snap["messages"][i]
    _require(msg["author"] == ref["author"], "Invalid author or quote", "author_mismatch")
    _require(ref["quote"] in msg["content"], "Invalid author or quote", "quote_not_verbatim")
    return snap["project"]


def saved_sources(runtime: Path, proposal: CheckedOperation) -> dict[str, SourceSnapshot]:
    """Validate citations against the immutable snapshots named by the proposal."""
    snapshots = {}
    for ref in proposal["source_refs"]:
        sid = ref["snapshot_id"]
        _require(isinstance(sid, str) and bool(re.fullmatch(r"[a-f0-9]{64}", sid)),
                 "Invalid snapshot fingerprint")
        if sid not in snapshots:
            snap = source._read(runtime / "snapshots" / (sid + ".json"), root=runtime)
            snapshots[sid] = snap | {"snapshot_id": sid, "fingerprint": sid}
    selected = _selected(list(snapshots.values()))
    for ref in proposal["source_refs"]:
        _require(_project(ref, selected) == proposal["project"], "Invalid project")
    return selected


def _target(current: dict, key: str, version: int, project: str) -> None:
    _require(type(key) is str and key in current, "Unknown or stale target", "unknown_knowledge")
    _require(type(version) is int and current[key]["version"] == version,
             "Unknown or stale target", "version_mismatch")
    _require(current[key].get("project") == project, "Unknown or stale target", "knowledge_project_mismatch")


def _decisions(conflicts: Sequence[Conflict], resolutions: Sequence[Resolution],
               current: dict, selected: dict) -> tuple[set[str], set[str], dict]:
    known, blocked, decisions = {}, set(), {}
    for conflict in conflicts:
        _require(type(conflict) is Conflict and type(conflict.conflict_id) is str
                 and bool(conflict.conflict_id.strip()) and conflict.conflict_id not in known
                 and conflict.status in ("open", "resolved"), "Invalid conflict")
        op = conflict.proposal
        _require(type(op) is dict and op.get("action") == "conflict"
                 and type(op.get("knowledge_id")) is str
                 and agent._matches(op.get("expected_version"), agent._VERSION)
                 and type(op.get("project")) is str, "Invalid conflict target")
        known[conflict.conflict_id] = conflict
        key = op["knowledge_id"]
        if conflict.status == "open" and current.get(key, {}).get("version") == op["expected_version"]:
            _require(key not in blocked, "Ambiguous open conflicts")
            blocked.add(key)
    for decision in resolutions:
        _require(type(decision) is Resolution and type(decision.conflict_id) is str,
                 "Expected trusted resolution")
        conflict = known.get(decision.conflict_id)
        _require(conflict is not None and conflict.status == "open", "Unknown or closed conflict")
        op = conflict.proposal
        key = decision.knowledge_id
        project = _project(decision.source_ref, selected)
        _target(current, key, decision.expected_version, project)
        _require(key == op["knowledge_id"] and decision.expected_version == op["expected_version"]
                 and project == op["project"] and decision.source_ref["author"] == "user"
                 and key not in decisions, "Invalid or repeated resolution")
        approved = decision.approved_revision
        _require((decision.choice == "keep" and approved is None)
                 or (decision.choice == "revise" and agent._matches(approved, agent._operation("revise"))
                     and decision.source_ref in approved["source_refs"]), "Invalid choice or revision")
        decisions[key] = decision
    return set(known), blocked, decisions


def _metadata_changed(previous: dict, revision: dict) -> bool:
    fields = agent._operation("revise")["properties"]
    return any(agent._matches(previous.get(k), fields[k]) and previous[k] != revision[k]
               for k in ("kind", "status"))


def validate_batch(batch: ProposalBatch, snapshots: list[SourceSnapshot], knowledge: list[dict],
                   *, conflicts: Sequence[Conflict] = (), resolutions: Sequence[Resolution] = (),
                   archived_review_ids: frozenset[str] = frozenset()) -> CheckedBatch:
    """Return independent checked data or raise ValueError. No persistence or semantic inference."""
    _require(agent.matches_batch(batch), "Invalid T-03 batch")
    source._canonical(batch)  # Also reject invalid UTF-8, as in parse_response.
    _require(type(snapshots) is list and type(knowledge) is list, "Invalid input lists")
    try:
        selected = _selected(snapshots)
        records = [agent._knowledge(item) for item in knowledge]
    except agent.AgentError as error:
        raise ValidationRejection("invalid_validator_inputs", "Invalid T-03 inputs") from error
    current = {item["knowledge_id"]: item for item in records}
    _require(len(current) == len(records), "Duplicate knowledge ID")
    projects = {snap["project"] for snap in selected.values()}
    projects.update(r["project"] for r in records if "project" in r)
    _require(all(p.strip() for p in projects), "Invalid project")
    # Only fill the private copies returned by agent._knowledge.
    if len(projects) == 1:
        project = projects.pop()
        for record in records:
            record.setdefault("project", project)
    known, blocked, decisions = _decisions(conflicts, resolutions, current, selected)
    # Literal text collisions do not establish semantic equivalence.
    existing = {}
    for key, item in current.items():
        existing.setdefault((item.get("project"), item["content"]), set()).add(key)
    categories: dict[tuple[str, str], str] = {}
    for record in current.values():
        if record.get("category") and record.get("placement") != "needs_review":
            name = record["category"]
            categories.setdefault((record.get("project", ""), catalog.normalized(name)), name)
    proposed, touched, matched = set(), set(), set()
    operations, opened = [], []
    for operation, raw in enumerate(deepcopy(batch["operations"]), 1):
        try:
            refs = raw["source_refs"]
            projects = set()
            for reference, ref in enumerate(refs, 1):
                try:
                    projects.add(_project(ref, selected))
                except ValidationRejection as error:
                    error.reference = reference
                    raise
            _require(len(projects) == 1, "Mixed projects")
            project = projects.pop()
            author = agent.AUTHOR_BY_STATUS.get(raw["status"])
            _require(author is None or any(r["author"] == author for r in refs), "Missing author evidence")
            action, key = raw["action"], raw["knowledge_id"]
            identity = (project, raw["content"])
            if action == "create":
                key = "K-" + source._digest(source._canonical(identity))
                if key in archived_review_ids:
                    # An archived proposal keeps its old path. New evidence has its own ID.
                    key = "K-" + source._digest(source._canonical([identity, raw.get("placement"), refs]))
                _require(key not in archived_review_ids, "Knowledge ID collision")
                _require(key not in current, "Knowledge ID collision")
                if "title" in raw:
                    raw["title"] = " ".join(raw["title"].split())
                    raw["category"] = " ".join(raw["category"].split())
                    _require(len(raw["title"]) <= 120 and len(raw["category"]) <= 80, "Organization label too long")
                    raw["category"] = catalog.safe_name(raw["category"], catalog.UNCATEGORIZED)
                    category_key = (project, catalog.normalized(raw["category"]))
                    if raw["placement"] == "assigned":
                        raw["category"] = categories.setdefault(category_key, raw["category"])
                    else:
                        raw["category"] = categories.get(category_key, raw["category"])
                        raw["review_status"] = "needs_review"
            else:
                _target(current, key, raw["expected_version"], project)
                _require(current[key].get("placement") != "needs_review" or action == "unchanged",
                         "The item's scope needs user review")
            _require(key not in touched, "Repeated target")
            touched.add(key)
            if action in ("create", "revise"):
                _require((None, raw["content"]) not in existing, "Ambiguous project for duplicate check")
                owners = existing.get(identity)
                if owners:
                    _require(action == "revise" and owners == {key}
                             and _metadata_changed(current[key], raw), "Duplicate content")
                _require(identity not in proposed, "Duplicate content")
                proposed.add(identity)
            checked = CheckedOperation(**{**raw, "knowledge_id": key, "project": project})
            if action == "conflict":
                cid = "C-" + source._digest(source._canonical([project, key, raw["expected_version"],
                                                              raw["content"]]))
                _require(key not in blocked and cid not in known, "Repeated conflict")
                opened.append(Conflict(cid, checked))
            else:
                if action == "revise" and key in blocked:
                    _require(key in decisions and decisions[key].approved_revision == raw,
                             "Missing matching approval")
                    matched.add(key)
                operations.append(checked)
        except ValidationRejection as error:
            error.operation = operation
            raise
    _require(matched == {k for k, d in decisions.items() if d.choice == "revise"},
             "Missing approved revision")
    return CheckedBatch(tuple(operations), tuple(opened), deepcopy(tuple(decisions.values())),
                        batch["summary"])
