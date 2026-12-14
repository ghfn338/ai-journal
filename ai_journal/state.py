"""Hold locked_state across recovery, selection, processing and final commit."""

import json
import os
import re
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal, TypedDict

from .source import SourceSnapshot

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class Run(TypedDict):
    run_id: str
    status: Literal["running", "succeeded", "failed"]
    started_at: str
    finished_at: str | None
    input_snapshots: dict[str, str]
    error: str | None  # Caller supplies a technical diagnostic without message text.


class State(TypedDict):
    last_committed_run_id: str | None
    source_fingerprints: dict[str, str]


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def _check_map(values: dict[str, str]) -> None:
    if not isinstance(values, dict) or not all(
        _digest(k) and _digest(v) for k, v in values.items()
    ):
        raise ValueError("Expected SHA-256 source and snapshot IDs")


def _fields(record: dict, schema: type) -> None:
    if not isinstance(record, dict) or record.keys() != schema.__required_keys__:
        raise ValueError(f"Invalid {schema.__name__} fields")


def _time(value: str) -> datetime:
    if not _text(value) or (stamp := datetime.fromisoformat(value)).tzinfo is None:
        raise ValueError("Expected timestamp with time zone")
    return stamp


def validate_run(run: Run) -> None:
    _fields(run, Run)
    status = run["status"]
    if not _text(run["run_id"]) or status not in ("running", "failed", "succeeded"):
        raise ValueError("Invalid run ID or status")
    _check_map(run["input_snapshots"])
    start = _time(run["started_at"])
    finish = run["finished_at"]
    if (finish is None) != (status == "running") or (
        finish is not None and _time(finish) < start
    ):
        raise ValueError("Invalid finish time")
    error = run["error"]
    if not (_text(error) if status == "failed" else error is None):
        raise ValueError("Invalid run diagnostic")


def _validate_state(state: State) -> None:
    _fields(state, State)
    last = state["last_committed_run_id"]
    if last is not None and not _text(last):
        raise ValueError("Invalid checkpoint run ID")
    _check_map(state["source_fingerprints"])


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def read_state(runtime: Path) -> State:
    try:
        data = (runtime / "state.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return State(last_committed_run_id=None, source_fingerprints={})
    state = json.loads(data, object_pairs_hook=_unique)
    _validate_state(state)
    return state


def select_changed(state: State, snapshots: Iterable[SourceSnapshot]) -> list[SourceSnapshot]:
    """Return entire T-01 snapshots in source ID order."""
    _validate_state(state)
    seen = set()
    changed = []
    for snapshot in snapshots:
        _fields(snapshot, SourceSnapshot)
        source = snapshot["source_id"]
        digest = snapshot["fingerprint"]
        if (snapshot["allowed"] is not True or snapshot["complete"] is not True
                or not isinstance(snapshot["messages"], list)
                or not _digest(source) or not _digest(digest)
                or snapshot["snapshot_id"] != digest or source in seen):
            raise ValueError("Invalid or duplicate source snapshot")
        seen.add(source)
        if state["source_fingerprints"].get(source) != digest:
            changed.append(snapshot)
    return sorted(changed, key=lambda item: item["source_id"])


def candidate_state(previous: State, run: Run) -> State:
    """The successful run covers exactly the processed input snapshots."""
    _validate_state(previous)
    validate_run(run)
    if run["status"] != "succeeded" or run["run_id"] == previous["last_committed_run_id"]:
        raise ValueError("Expected a new successful run")
    return State(last_committed_run_id=run["run_id"],
                 source_fingerprints=previous["source_fingerprints"] | run["input_snapshots"])


class LockBusy(RuntimeError):
    pass


class Checkpoint:
    def __init__(self, runtime: Path):
        self._runtime = runtime
        self._active = False

    def commit(self, previous: State, run: Run) -> None:
        """Call only after all other updates succeed, under the same lock."""
        if not self._active or read_state(self._runtime) != previous:
            raise RuntimeError("Inactive lock or stale checkpoint")
        data = json.dumps(candidate_state(previous, run), sort_keys=True)
        stream = tempfile.NamedTemporaryFile(dir=self._runtime, delete=False)
        path = Path(stream.name)
        try:
            with stream:
                stream.write(data.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self._runtime / "state.json")
        except BaseException:
            path.unlink(missing_ok=True)
            raise


@contextmanager
def locked_state(runtime: Path) -> Iterator[Checkpoint]:
    """Closing the descriptor releases the OS lock even on process death."""
    runtime = runtime.resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / "state.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (PermissionError, BlockingIOError) as exc:
            raise LockBusy("Cannot acquire runtime lock") from exc
        checkpoint = Checkpoint(runtime)
        checkpoint._active = True
        try:
            yield checkpoint
        finally:
            checkpoint._active = False
