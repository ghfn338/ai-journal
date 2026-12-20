"""Local user decisions over already validated, transactionally stored proposals."""
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from . import catalog, presentation, source, state, storage
from .__main__ import _current, _now
from .commit import commit_session
from .desktop_real import desktop_layout
from .validate import ValidationRejection, saved_sources, validate_batch


_PAGE = 40


class ReviewError(ValueError):
    pass


def _require(ok, code):
    if not ok:
        raise ReviewError(code)


def _receipt(value):
    return source._digest(source._canonical(value))


def _layout(root, scope, host):
    if scope == "offline":
        _require(host is None, "review_unavailable")
        branch = source._root(str(root)) / "synthetic-offline"
        return branch, branch / "AI Journal Vault", None
    _require(scope == "desktop", "review_unavailable")
    return desktop_layout(root, host)


def _proposal(view, key):
    _require(isinstance(key, str) and re.fullmatch(r"K-[a-f0-9]{64}", key), "review_stale")
    _require(key not in view.reviewed and view.topics.get(key, {}).get("placement") == "needs_review",
             "review_stale")
    return view.notes[key][-1]


def _target(view, key, project):
    _require(isinstance(key, str) and key in view.notes and key not in view.reviewed
             and view.topics.get(key, {}).get("placement") != "needs_review"
             and view.notes[key][-1]["project"] == project, "review_stale")
    _require(not any(c.status == "open" and c.proposal["knowledge_id"] == key
                     for c in view.conflicts.values()), "review_open_conflict")
    return view.notes[key][-1]


def _ticket(view, key):
    return _receipt([view.notes[key], view.topics.get(key)])


def _label(view, key):
    topic = view.topics.get(key)
    return topic["title"] if topic else catalog.legacy_title(view.notes[key][0]["content"])


def _page(rows, request):
    offset = request.get("offset", 0)
    _require(type(offset) is int and 0 <= offset <= 2**53 - 1, "review_unavailable")
    rows.sort(key=lambda row: (row["title"].casefold(), row["id"]))
    return {"type": "review_page", "items": rows[offset:offset + _PAGE], "total": len(rows)}


def _decide(session, runtime, view, hashes, request):
    key, choice = request["id"], request["choice"]
    proposal = _proposal(view, key)
    _require(request["ticket"] == _ticket(view, key), "review_stale")
    _require(choice in ("accept", "revise", "reject"), "review_unavailable")
    try:
        snapshots = list(saved_sources(runtime, proposal).values())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReviewError("review_invalid_sources") from exc
    project = proposal["project"]
    records = [record for record in _current(view, project) if record["knowledge_id"] != key]
    conflicts = [conflict for conflict in view.conflicts.values() if conflict.proposal["project"] == project]
    operations = []
    if choice != "reject":
        op = {field: proposal[field] for field in ("kind", "status", "source_refs")}
        op.update(review_status="unreviewed", content=catalog.review_text(proposal["content"])[0])
        if choice == "accept":
            topic = view.topics[key]
            op.update(action="create", knowledge_id=None, expected_version=None, placement="assigned",
                      title=topic["title"], category=topic["category"])
        else:
            target = request.get("target")
            _target(view, target, project)
            _require(request.get("target_ticket") == _ticket(view, target), "review_stale")
            op.update(action="revise", knowledge_id=target, expected_version=len(view.notes[target]))
        operations.append(op)
    batch = validate_batch({"operations": operations, "summary": ""}, snapshots, records,
                           conflicts=conflicts, archived_review_ids=frozenset(view.reviewed) | {key})
    decision = storage.ReviewDecision(key, choice, batch.operations[0]["knowledge_id"] if operations else None)
    run = state.Run(run_id=uuid4().hex, started_at=_now(), finished_at=_now(), status="succeeded",
                    input_snapshots={}, error=None)
    previous = state.read_state(runtime)
    artifacts = storage.prepare(runtime, view, batch, run, review=decision).artifacts
    session.commit_review(previous, run, artifacts, {item.target: hashes.get(item.target) for item in artifacts},
                          {item.target: source._digest(item.staged.read_bytes()) for item in artifacts})


def execute(root, request):
    _require(isinstance(request, dict), "review_unavailable")
    action = request.get("action")
    branch, output, host = _layout(root, request.get("scope"), request.get("host_vault"))
    runtime, canonical = branch / "runtime", branch / "canonical"
    source.check_path(canonical)
    if not canonical.is_dir():
        _require(action == "list", "review_unavailable")
        return _page([], request)
    with commit_session(runtime, canonical) as session:
        view, hashes = storage.read_view(runtime, canonical)
        key = request.get("id")
        if action == "list":
            labels, _ = presentation._project_labels(runtime)
            rows = [{"id": key, "title": _label(view, key),
                     "project": labels.get(view.notes[key][-1]["project"], {}).get("name",
                                           view.notes[key][-1]["project"])}
                    for key, topic in view.topics.items()
                    if topic["placement"] == "needs_review" and key not in view.reviewed]
            result = _page(rows, request)
            if view.reviewed:
                try:
                    result["publication_pending"] = not presentation.verified_home(runtime, canonical, output)
                except (OSError, ValueError, KeyError, TypeError):
                    result["publication_pending"] = True
            return result
        if action == "publish":
            _require(bool(view.reviewed) if key is None else isinstance(key, str) and key in view.reviewed,
                     "review_stale")
        elif action == "decide":
            _decide(session, runtime, view, hashes, request)
        else:
            proposal = _proposal(view, key)
            project = proposal["project"]
            if action == "detail":
                try:
                    saved_sources(runtime, proposal)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ReviewError("review_invalid_sources") from exc
                content, reason = catalog.review_text(proposal["content"])
                return {"type": "review_detail", "id": key, "title": _label(view, key), "content": content,
                        "reason": reason, "ticket": _ticket(view, key), "sources": proposal["source_refs"]}
            if action == "targets":
                query = request.get("query", "")
                _require(isinstance(query, str) and len(query) <= 120, "review_unavailable")
                blocked = {conflict.proposal["knowledge_id"] for conflict in view.conflicts.values()
                           if conflict.status == "open"}
                rows = [{"id": record["knowledge_id"], "title": _label(view, record["knowledge_id"]),
                         "version": record["version"]}
                        for record in _current(view, project)
                        if record.get("placement") != "needs_review" and record["knowledge_id"] not in blocked
                        and query.casefold() in _label(view, record["knowledge_id"]).casefold()]
                return _page(rows, request)
            if action == "target":
                target = request.get("target")
                current = _target(view, target, project)
                return {"type": "review_target", "id": target, "title": _label(view, target),
                        "version": len(view.notes[target]), "content": current["content"],
                        "ticket": _ticket(view, target), "sources": current["source_refs"]}
            raise ReviewError("review_unavailable")
    try:
        presentation.publish(runtime, canonical, output, link_scope=host)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return {"type": "review_saved", "published": False}
    return {"type": "review_saved", "published": True}


def main():
    try:
        raw = sys.stdin.buffer.readline(65_537)
        _require(raw.endswith(b"\n") and len(raw) <= 65_536, "review_unavailable")
        result = execute(Path(sys.argv[1]), json.loads(raw))
    except ReviewError as exc:
        result = {"type": "failure", "code": str(exc)}
    except ValidationRejection as exc:
        result = {"type": "failure", "code": "review_validation_failed", "reason": exc.reason}
    except state.LockBusy:
        result = {"type": "failure", "code": "review_busy"}
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        result = {"type": "failure", "code": "review_unavailable"}
    data = json.dumps(result, ensure_ascii=False).encode("utf-8")
    if len(data) > 512 * 1024:
        data = b'{"type":"failure","code":"review_details_too_large"}'
    sys.stdout.buffer.write(data + b"\n")
    return result["type"] == "failure"


if __name__ == "__main__":
    sys.exit(main())
