"""Controlled, local ChatBridge trial. Only the trusted Node worker can send a proposal."""
import argparse
import io
import json
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import re
from uuid import uuid4
import sys
from tempfile import TemporaryDirectory

from . import chatbridge, source
from .__main__ import _current, main as update
from .agent import AgentError, OUTPUT_SCHEMA
from .desktop import STAGES
from .desktop_matching import resolved_grounds
from .desktop_batches import (
    BatchAdapter, Planner, REQUEST_BYTES, ROUND_REQUESTS,
    RequestSizeError, adaptive_portion, model_metrics, planned_request_bytes, request_base,
)
from .commit import commit_session
from .state import locked_state, read_state, validate_run
from .storage import read_view
from .presentation import publish, remember_project_name, verified_home


def plain_messages(pages, counts=None):
    messages = []
    seen = set()
    for page in reversed(pages):
        for item in page:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            role = item["author"]["role"]
            if role in {"system", "tool", "developer"}:
                continue
            content = item["content"]
            kind = content["content_type"]
            metadata = item.get("metadata")
            if role == "assistant" and (
                kind in {"thoughts", "reasoning_recap", "model_editable_context"}
                or isinstance(metadata, dict) and metadata.get("is_visually_hidden_from_conversation") is True
                or isinstance(item.get("recipient"), str) and item["recipient"] != "all"
            ):
                continue
            parts = content.get("parts")
            if kind == "code" and role == "assistant" and isinstance(content.get("text"), str):
                parts = [content["text"]]
            visible = role in {"user", "assistant"}
            multimodal = visible and kind == "multimodal_text" and isinstance(parts, list)
            if multimodal:
                chatbridge.require(all(isinstance(part, str) or isinstance(part, dict)
                                       and part.get("content_type") == "image_asset_pointer" for part in parts),
                                   "unsupported_visible_message")
                if counts is not None:
                    counts[0] += sum(isinstance(part, dict) for part in parts)
                # Keep text on either side of a binary part in separate, exactly attributable spans.
                spans = [(number, part) for number, part in enumerate(parts) if isinstance(part, str)]
            else:
                chatbridge.require(visible and kind in {"text", "code"} and isinstance(parts, list)
                                   and all(isinstance(part, str) for part in parts), "unsupported_visible_message")
                spans = [(None, "\n".join(parts))]
            for number, text in spans:
                identity = item["id"] if number is None else f"{item['id']}:text-part:{number}"
                messages.append({"author": role, "content": text,
                                 "message_id": source._digest(identity.encode("utf-8"))})
    return messages


def desktop_layout(root, host_vault=None):
    secured = source._root(str(root))
    if host_vault is None:
        branch = secured / "real-trial"
        return branch, branch / "AI Journal Vault", None
    host = source._root(host_vault)
    chatbridge.require(not (host.is_relative_to(secured) or secured.is_relative_to(host)),
                       "export_overlaps_trial")
    source.check_path(host / ".obsidian")
    chatbridge.require((host / ".obsidian").is_dir(), "vault_not_found")
    path_key = str(host).casefold() if sys.platform == "win32" else str(host)
    return secured / "vaults" / source._digest(path_key.encode()), host / "AI Journal", host


def inspect_run(root, run_id, host_vault=None):
    """Report durable evidence for this run only. Never recover or send a request."""
    if not isinstance(run_id, str) or re.fullmatch(r"[0-9a-f]{32}", run_id) is None:
        raise chatbridge.PreflightError("invalid_run_id")
    branch, output, _ = desktop_layout(root, host_vault)
    runtime, canonical = branch / "runtime", branch / "canonical"
    result = {"type": "inspection", "run_id": run_id, "committed": False, "published": False}
    source.check_path(runtime / "state.lock")
    if not runtime.is_dir():
        return result
    with locked_state(runtime):
        source.check_path(runtime / "state.json")
        checkpoint = read_state(runtime)
        receipt = runtime / "receipts" / (source._digest(run_id.encode("ascii")) + ".json")
        source.check_path(receipt)
        if receipt.is_file():
            recorded = source._read(receipt, root=runtime)
            validate_run(recorded)
            if recorded["run_id"] != run_id or recorded["status"] != "succeeded":
                raise ValueError("Invalid trial receipt")
            result["committed"] = True
        if checkpoint["last_committed_run_id"] == run_id:
            result["committed"] = True
        if not result["committed"]:
            return result
        extras = runtime / "model-usage" / (run_id + ".json")
        try:
            source.check_path(extras)
            if extras.is_file():
                result["metrics"] = model_metrics(source._read(extras, root=runtime))
        except (OSError, ValueError):
            result["metrics_unavailable"] = True
        try:
            if not (runtime / "pending.json").exists():
                home = verified_home(runtime, canonical, output)
                if home is not None:
                    result.update(published=True, home=str(home))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return result


def save_run_evidence(runtime, folder_name, run_id, evidence):
    if not evidence:
        return
    folder = runtime / folder_name
    source.check_path(folder)
    folder.mkdir(exist_ok=True)
    source.check_path(folder)
    source._publish(folder / (run_id + ".json"), source._canonical(evidence))


def execute(root, options, emit, inbound, *, catalog=False, preview_one=False, series=False, request_limit=None,
            request_bytes_limit=None):
    keys = {"vault", "computer", "raw_root", "account", "project"}
    optional = {"host_vault", "list_chats"} if catalog else {"host_vault", "chat_ids"}
    if not isinstance(options, dict) or not keys <= options.keys() <= keys | optional:
        raise chatbridge.PreflightError("invalid_explicit_selection")
    if catalog:
        detail = options.get("list_chats") is True
        selection = (options["account"], options["project"]) if detail else None
        report = chatbridge.preflight(options["vault"], options["computer"],
                                      raw_root=options["raw_root"], catalog_scope=selection)
        event = {"type": "catalog", "version": report["version"]}
        event["chats" if detail else "accounts"] = report["chats" if detail else "accounts"]
        emit(event)
        return 0

    chatbridge.explicit_chat_ids(options.get("chat_ids"))
    chatbridge.require(not (preview_one and series) and
                       (request_limit is None or series and type(request_limit) is int
                        and 1 <= request_limit <= 2**53 - 1), "invalid_request_limit")
    request_bytes_limit = REQUEST_BYTES if request_bytes_limit is None else request_bytes_limit
    chatbridge.require(request_bytes_limit == REQUEST_BYTES, "invalid_request_limit")
    secured = source._root(str(root))
    branch, output, host = desktop_layout(secured, options.get("host_vault"))
    vault = source._root(options["vault"])
    chatbridge.require(not vault.is_relative_to(secured) and not secured.is_relative_to(vault),
                       "export_overlaps_trial")
    if host is not None and host != vault:
        chatbridge.require(not (host.is_relative_to(vault) or vault.is_relative_to(host)),
                           "export_overlaps_trial")
    runtime, canonical, job = (branch / name for name in ("runtime", "canonical", "job-lock"))
    source.check_path(output)
    for folder in (runtime, canonical, job):
        folder.mkdir(parents=True, exist_ok=True)
        source.check_path(folder)
    source.check_path(job / "state.lock")
    with locked_state(job), TemporaryDirectory(prefix="verified-", dir=branch) as directory:
        return run_portions(Path(directory), vault, runtime, canonical, output, options, emit, inbound,
                            preview_one, series, request_limit, request_bytes_limit, link_scope=host)


def run_portions(folder, vault, runtime, canonical, output, options, emit, inbound, preview_one, series, request_limit,
                 request_bytes_limit, *, link_scope=None):
    emit({"type": "progress", "stage": "recovery"})
    with commit_session(runtime, canonical):
        source.check_path(runtime / "state.json")
        previous = read_state(runtime)
        view, _ = read_view(runtime, canonical)
    project = options["project"]
    restricted = options.get("chat_ids") is not None
    base = request_base(options["project"], [])
    # Plan against the envelope without stored knowledge, then fit the relevant context of each portion.
    portion_bytes = max(1, request_bytes_limit - base)
    planner = Planner(folder, runtime, options["account"], previous, portion_bytes)
    emit({"type": "progress", "stage": "sources"})
    images = [0]

    def collect(chat, project, pages):
        chat_images = [0]
        messages = plain_messages(pages, chat_images)
        images[0] += chat_images[0]
        planner.chat(chat, project, messages, images=chat_images[0])

    report = chatbridge.preflight(
        vault, options["computer"], account=options["account"], raw_root=options["raw_root"],
        projects=[options["project"]], limits=chatbridge.BATCH_LIMITS,
        on_chat=collect, chat_ids=options.get("chat_ids"),
    )
    if report["issues"]:
        emit({"type": "failure", "code": "source_check_failed", "issues": report["issues"]})
        return 1
    chatbridge.require(report["local_inventory_counts_match"] and report["last_local_run_reported_ok"],
                       "local_sync_unconfirmed")

    project_name = report["project_names"].get(options["project"])
    scope_failed = False
    stage = "plans"

    def visible_keys(current_view):
        return {key for key, versions in current_view.notes.items()
                if versions[-1]["project"] == project
                and all(ref["source_id"] in planner.allowed
                        for version in versions for ref in version["source_refs"])}

    def context_records(current_view):
        records = _current(current_view, project)
        if not restricted:
            return records
        keys = visible_keys(current_view)
        return [record for record in records if record["knowledge_id"] in keys]

    targets = None
    resolved = {}

    def guard(current_view, inputs):
        nonlocal scope_failed, targets, resolved
        resolved = resolved_grounds(current_view, runtime, project, inputs)
        if restricted:
            if any(snap["source_id"] not in planner.allowed or snap["project"] != project for snap in inputs):
                scope_failed = True
                raise AgentError("Input outside the verified chat selection")
            targets = visible_keys(current_view)
            return
        for key, versions in current_view.notes.items():
            if key in current_view.reviewed:
                continue
            current = versions[-1]
            if current["project"] == options["project"] and any(
                ref["source_id"] not in planner.allowed for ref in current["source_refs"]
            ):
                scope_failed = True
                raise AgentError("Current project references a source outside the verified batch")

    try:
        guard(view, ())
    except AgentError:
        emit({"type": "failure", "code": "source_check_failed",
              "issues": {"previous_source_outside_selection": 1}})
        return 1

    def progress(phase):
        nonlocal stage
        stage = STAGES[phase]
        emit({"type": "progress", "stage": stage, "run_id": run_id})

    existing = context_records(view)
    portions = planner.portions
    # This inventory is prepared once. A paused series keeps the same verified local copies.
    limit = request_limit if request_limit is not None else len(portions)
    round_size = min(len(portions), limit if series else 1 if preview_one else ROUND_REQUESTS)
    failure = None
    stopped = False
    completed = 0
    if portions:
        try:
            first_fit, first_rest = adaptive_portion(folder, portions[0], options["project"], existing, request_bytes_limit)
        except RequestSizeError as exc:
            emit({"type": "failure", "code": "request_too_large", "stage": "plans",
                  "request_size": exc.details, "committed_batches": 0, "remaining_batches": len(portions)})
            return 1
        if first_rest is not None:
            portions[:1] = [first_fit, first_rest]
            limit = request_limit if request_limit is not None else len(portions)
            round_size = min(len(portions), limit if series else 1 if preview_one else ROUND_REQUESTS)

        def estimate(batch):
            return sum((planned_request_bytes(base, portion) + 2) // 3 for portion in batch)
        plan = {"type": "batch_plan", "planned_requests": len(portions), "round_requests": round_size,
              "verified_chats": sum(p["verified"] for p in report["projects"].values()),
              "changed_chats": planner.changed_chats, "export_bytes": report["checked_export_bytes"],
              "approx_input_tokens": estimate(portions), "approx_round_tokens": estimate(portions[:round_size]),
              "image_parts": images[0], "project_name": project_name}
        if preview_one:
            first = portions[0]
            snapshots = [source._normalize(folder, piece.key, piece.entry) | {
                "snapshot_id": piece.fingerprint, "fingerprint": piece.fingerprint}
                for piece in first.pieces]
            adapter = BatchAdapter(None, None, first, request_bytes_limit)
            try:
                instructions, context = adapter.prepare(snapshots, existing)
            except AgentError:
                emit({"type": "failure", "code": "request_too_large" if adapter.too_large
                      else "preview_changed"})
                return 1
            plan["preview"] = {"instructions": instructions.decode(), "context": context.decode(),
                               "schema": OUTPUT_SCHEMA}
        emit(plan)
        if inbound.readline(64) != b'{"continue":true}\n':
            emit({"type": "failure", "code": "cancelled"})
            return 1
    config = folder / "sources.json"
    pending = deque(portions)
    while pending and completed < round_size:
        with locked_state(runtime):
            current_view, _ = read_view(runtime, canonical)
        try:
            portion, remainder = adaptive_portion(folder, pending[0], options["project"],
                                                  context_records(current_view), request_bytes_limit)
        except RequestSizeError as exc:
            failure = {"type": "failure", "code": "request_too_large", "stage": "plans",
                       "request_size": exc.details}
            break
        if series:
            emit({"type": "batch_ready", "number": completed + 1})
            if inbound.readline(64) != b'{"continue":true}\n':
                stopped = True
                break
        config.write_bytes(source._canonical({"input_root": str(folder), "runtime": str(runtime),
                                              "chats": {piece.key: piece.entry for piece in portion.pieces}}))
        run_id = uuid4().hex
        emit({"type": "batch_started", "run_id": run_id})
        adapter = BatchAdapter(emit, inbound, portion, request_bytes_limit,
                               visible=(lambda: targets) if restricted else None,
                               resolved=lambda: resolved)
        rejection = {}
        capture = io.StringIO()
        with redirect_stdout(capture), redirect_stderr(io.StringIO()):
            status = update(["update", "--config", str(config), "--vault", str(canonical)],
                            adapter=adapter, progress=progress, source_guard=guard, run_id=run_id,
                            on_rejection=rejection.update, review_proposal=adapter.review_proposal)
        if status or not capture.getvalue().startswith("Updated"):
            failure = {"type": "failure", "code": "request_too_large" if adapter.too_large else "update_failed",
                       "stage": stage, "run_id": run_id}
            if adapter.request_size:
                failure["request_size"] = adapter.request_size
            if adapter.transport_failure:
                failure.update(code="model_request_failed", transport_failure=adapter.transport_failure)
                try:
                    save_run_evidence(runtime, "transport-failures", run_id, adapter.transport_failure)
                except (OSError, ValueError):
                    failure["diagnostic_not_saved"] = True
            elif adapter.invalid_proposal:
                failure["code"] = "proposal_invalid"
            elif stage == "validation":
                failure["code"] = "proposal_rejected"
                if rejection:
                    failure["validation"] = rejection
                    try:
                        save_run_evidence(runtime, "validation-rejections", run_id, {
                            "validation": rejection, "metrics": adapter.metrics,
                        })
                    except (OSError, ValueError):
                        failure["diagnostic_not_saved"] = True
            if scope_failed:
                failure = {"type": "failure", "code": "source_check_failed",
                           "issues": {"previous_source_outside_selection": 1}}
            break
        pending.popleft()
        if remainder is not None:
            pending.appendleft(remainder)
        completed += 1
        metrics_error = False
        try:
            save_run_evidence(runtime, "model-usage", run_id, adapter.metrics)
        except (OSError, ValueError):
            metrics_error = True
        emit({"type": "batch_progress", "run_id": run_id, "completed": completed,
              "remaining": len(pending), "metrics_unavailable": metrics_error})

    counts = {"committed_batches": completed, "remaining_batches": len(pending)}
    if failure and not completed:
        emit(failure | counts)
        return 1
    if stopped and not completed:
        emit({"type": "result", "changed": False, "stopped": True, **counts})
        return 0
    emit({"type": "progress", "stage": "presentation"})
    try:
        if project_name:
            remember_project_name(runtime, options["project"], project_name)
        home = publish(runtime, canonical, output, link_scope=link_scope)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        emit({"type": "failure", "code": "publication_failed", "stage": "presentation",
              "canonical_updated": bool(completed), **counts})
        return 1
    if failure:
        emit(failure | counts)
        return 1
    emit({"type": "result", "home": str(home), "changed": bool(completed), "stopped": stopped, **counts})
    return 0


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--catalog", action="store_true")
    parser.add_argument("--preview-one", action="store_true")
    parser.add_argument("--series-limit")
    parser.add_argument("--inspect-run", action="store_true")
    args = parser.parse_args()
    stream = sys.stdout

    def emit(event):
        print(json.dumps(event, ensure_ascii=True, separators=(",", ":")), file=stream, flush=True)

    try:
        frame_limit = 32 * 1024
        line = sys.stdin.buffer.readline(frame_limit + 1)
        chatbridge.require(line.endswith(b"\n") and len(line) <= frame_limit, "invalid_explicit_selection")
        options = json.loads(line)
        if args.inspect_run:
            fields = options if isinstance(options, dict) else {}
            emit(inspect_run(args.root, fields.get("run_id"), fields.get("host_vault")))
            return 0
        series = args.series_limit is not None
        limit = None
        if series and args.series_limit != "all":
            chatbridge.require(re.fullmatch(r"[1-9][0-9]{0,15}", args.series_limit) is not None,
                               "invalid_request_limit")
            limit = int(args.series_limit)
        return execute(args.root, options, emit, sys.stdin.buffer,
                       catalog=args.catalog, preview_one=args.preview_one, series=series, request_limit=limit)
    except chatbridge.PreflightError as exc:
        emit({"type": "failure", "code": "source_check_failed", "issues": {str(exc): 1}, **exc.details})
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, RecursionError):
        emit({"type": "failure", "code": "source_check_failed", "issues": {"invalid_or_unsafe_export": 1}})
    return 1


if __name__ == "__main__":
    sys.exit(main())

