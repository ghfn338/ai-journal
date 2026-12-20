"""Single local update. No product transport has been approved."""
import argparse
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import sys
from uuid import uuid4

from . import source, state, storage
from .agent import Adapter
from .commit import commit_session
from .validate import CheckedBatch, Resolution, ValidationRejection, validate_batch


def _now() -> str:
    return datetime.now().astimezone().isoformat()


def _current(view: storage.View, project: str) -> list[dict]:
    fields = ("knowledge_id", "content", "project", "kind", "status", "review_status")
    return [dict({k: history[-1][k] for k in fields}, version=len(history),
                 **{k: v for k, v in view.topics.get(key, {}).items() if k != "filename"})
            for key, history in view.notes.items() if history[-1]["project"] == project and key not in view.reviewed]


def main(argv: list[str] | None = None, *, adapter: Adapter | None = None,
         resolutions: tuple[Resolution, ...] = (),
         progress: Callable[[str], None] | None = None,
         source_guard: Callable[[storage.View, list[source.SourceSnapshot]], None] | None = None,
         run_id: str | None = None,
         on_rejection: Callable[[dict[str, str | int]], None] | None = None,
         review_proposal: Callable | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "demo":
        demo_parser = argparse.ArgumentParser(prog="python -m ai_journal demo", allow_abbrev=False)
        demo_parser.parse_args(argv[1:])
        from .demo import run_demo
        return run_demo(main)
    if argv and argv[0] == "present":
        from .presentation import run
        return run(argv[1:])
    parser = argparse.ArgumentParser(allow_abbrev=False, epilog="Use demo or present for the synthetic workflows.")
    parser.add_argument("command", choices=["update"])
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--vault", required=True, type=Path)
    args = parser.parse_args(argv)
    def report(value: str) -> str:
        if progress is not None:
            progress(value)
        return value

    phase = "configuration"
    try:
        report(phase)
        settings = source.load_settings(args.config)
        runtime = settings.runtime
        vault = args.vault.absolute()
        phase = report("lock or recovery")
        with commit_session(runtime, vault) as session:
            start = _now()
            phase = report("checkpoint or managed Markdown")
            source.check_path(runtime / "state.json")
            previous = state.read_state(runtime)
            view, hashes = storage.read_view(runtime, vault)
            phase = report("source missing, unsafe or incomplete")
            inputs = source.load_sources(settings)
            changed = state.select_changed(previous, inputs)
            if not changed and not resolutions:
                print("No changes")
                return 0
            if source_guard is not None:
                source_guard(view, inputs)
            if changed and adapter is None:
                print("T-03 blocked: isolated Codex transport unavailable", file=sys.stderr)
                return 1

            batches = []
            phase = report("decision validation")
            projects = {s["project"] for s in changed}
            projects.update(view.conflicts[d.conflict_id].proposal["project"] for d in resolutions)
            for project in sorted(projects):
                selected = [s for s in changed if s["project"] == project]
                records = _current(view, project)
                conflicts = [c for c in view.conflicts.values()
                             if c.proposal["project"] == project]
                decisions = [d for d in resolutions
                             if any(c.conflict_id == d.conflict_id for c in conflicts)]
                proposal = {"operations": [], "summary": ""}
                if selected:
                    phase = report("adapter")
                    proposal = deepcopy(adapter.propose(deepcopy(selected), deepcopy(records)))
                phase = report("proposal validation")
                if selected and review_proposal is not None:
                    proposal = review_proposal(proposal, selected, records, conflicts)
                authorized = selected
                if decisions:
                    authorized = [s for s in inputs if s["project"] == project]
                    offered = {s["snapshot_id"] for s in selected}
                    for op in proposal["operations"]:
                        if any(ref["snapshot_id"] not in offered for ref in op["source_refs"]):
                            raise ValueError("Unoffered model reference")
                    for decision in decisions:
                        approved = decision.approved_revision
                        if approved is not None and approved not in proposal["operations"]:
                            proposal["operations"].append(approved)
                batches.append(validate_batch(proposal, authorized, records,
                                              conflicts=conflicts, resolutions=decisions,
                                              archived_review_ids=frozenset(view.reviewed)))
            batch = CheckedBatch(tuple(o for b in batches for o in b.operations),
                                 tuple(c for b in batches for c in b.conflicts),
                                 tuple(d for b in batches for d in b.close_intents), "")
            if len(batch.close_intents) != len(resolutions):
                raise ValueError("Unknown decision")
            phase = report("Markdown staging")
            run = state.Run(run_id=run_id or uuid4().hex, status="succeeded", started_at=start,
                            finished_at=_now(), error=None,
                            input_snapshots={s["source_id"]: s["fingerprint"] for s in changed})
            artifacts = storage.prepare(runtime, view, batch, run).artifacts
            expected = {a.target: hashes.get(a.target) for a in artifacts}
            staged = {a.target: sha256(a.staged.read_bytes()).hexdigest() for a in artifacts}
            phase = report("transaction (retry to recover)")
            session.commit(previous, run, settings.required, inputs, artifacts, expected, staged)
        print("Updated", *(str(a.target) for a in artifacts if a.target.parent == Path("daily")))
        return 0
    except Exception as error:
        if on_rejection is not None and isinstance(error, ValidationRejection):
            on_rejection(error.diagnostic())
        print("Update failed:", phase, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
