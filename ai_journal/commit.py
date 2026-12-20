"""Single writer, trusted private runtime and stable local roots.

Requires atomic same-directory replacement and no concurrent edits (checks
cannot close the last check-to-rename race). File fsync everywhere, directory
fsync on POSIX. Process crashes can strand unreferenced temps or copy sets.
"""
import json
import os
import re
import stat
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from .state import (Checkpoint, Run, SourceSnapshot, State, candidate_state,
                    locked_state, read_state, select_changed)
from .storage import Artifact


class Change(TypedDict):
    target: str
    old: str | None  # None means absent
    new: str
    backup: str | None
    prepared: str


class PendingCommit(TypedDict):
    run_id: str
    vault: str
    previous: State
    candidate: State
    run: Run
    copies: str
    changes: list[Change]


def _require(ok: bool, detail: object) -> None:
    if not ok:
        raise ValueError(f"Commit check failed: {detail}")


def _identifier(name: str) -> None:
    _require(bool(re.fullmatch(r"[\w-][\w.-]*", name))
             and not name.endswith(".") and unicodedata.is_normalized("NFC", name)
             and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]",
                                  name.split(".")[0], re.I), name)


def _target(name: str, seen: set[str]) -> Path:
    path = Path(name)
    _require(path.as_posix() == name and len(path.parts) == 2
             and path.suffix == ".md" and name.casefold() not in seen, name)
    folder, _ = path.parts
    if folder == "daily":
        _require(date.fromisoformat(path.stem).isoformat() == path.stem, name)
    else:
        _require(folder == "knowledge", name)
        _identifier(path.stem)
    seen.add(name.casefold())
    return path


def _guard(path: Path, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
             and (stat.S_ISDIR(info.st_mode) if directory else
                  stat.S_ISREG(info.st_mode) and info.st_nlink == 1), path)
    return True


def _read(path: Path) -> bytes | None:
    _guard(path.parent, True)
    return path.read_bytes() if _guard(path) else None


def _hash(data: bytes | None) -> str | None:
    return None if data is None else sha256(data).hexdigest()


def _checked(path: Path, expected: str) -> bytes:
    data = _read(path)
    _require(data is not None and _hash(data) == expected, path)
    return data


def _sync(folder: Path) -> None:
    if os.name != "nt":
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write(path: Path, data: bytes, owned: list[Path] | None = None) -> None:
    with path.open("xb") as stream:
        if owned is not None:
            owned.append(path)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _replace(path: Path, data: bytes, expected: str | None) -> None:
    if not _guard(path.parent, True):
        path.parent.mkdir()
        _sync(path.parent.parent)
    temp = path.with_name(".commit-" + uuid4().hex)
    try:
        _write(temp, data)
        _require(_hash(_read(path)) == expected, path)
        os.replace(temp, path)
        _sync(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def _encode(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True).encode("utf-8")


def _copies(folder: Path, index: int, old: str | None) -> tuple[str | None, str]:
    return (None if old is None else f"{folder.name}/{index}.old",
            f"{folder.name}/{index}.new")


class Session:
    def __init__(self, runtime: Path, vault: Path, checkpoint: Checkpoint):
        self._root = runtime
        self._vault = vault
        self._checkpoint = checkpoint
        self._manifest = runtime / "pending.json"
        self._active = False

    def _state(self) -> State:
        _guard(self._root / "state.json")
        return read_state(self._root)

    def _validate(self, pending: PendingCommit) -> bool:
        run = pending["run"]
        rid = run["run_id"]
        _identifier(rid)
        candidate = candidate_state(pending["previous"], run)
        _require(pending.keys() == PendingCommit.__required_keys__
                 and pending["run_id"] == rid and pending["candidate"] == candidate
                 and pending["vault"] == str(self._vault), "manifest")
        current = self._state()
        committed = current == candidate
        _require(committed or current == pending["previous"], "checkpoint")
        receipt = _read(self._receipt(rid))
        _require(receipt is None or (committed and receipt == _encode(run)), "receipt")
        _require(bool(re.fullmatch("copies-[a-f0-9]{32}", pending["copies"])), "copies")
        folder = self._root / pending["copies"]
        _require(_guard(folder, True), folder)
        seen = set()
        _require(isinstance(pending["changes"], list), "changes")
        for i, item in enumerate(pending["changes"]):
            path = self._vault / _target(item["target"], seen)
            old, new = item["old"], item["new"]
            backup, prepared = _copies(folder, i, old)
            _require(item.keys() == Change.__required_keys__ and
                     (backup, prepared) == (item["backup"], item["prepared"]), path)
            if backup:
                _checked(self._root / backup, old)
            _checked(self._root / prepared, new)
            live = _hash(_read(path))
            _require(live == new or (not committed and live == old), path)
        return committed

    def _receipt(self, rid: str) -> Path:
        return self._root / "receipts" / (sha256(rid.encode()).hexdigest() + ".json")

    def _recover(self) -> None:
        raw = _read(self._manifest)
        if raw is None:
            return
        pending: PendingCommit = json.loads(raw)
        _require(raw == _encode(pending), "manifest encoding")
        if self._validate(pending):
            receipt = self._receipt(pending["run_id"])
            if _read(receipt) is None:
                _replace(receipt, _encode(pending["run"]), None)
        else:
            for item in pending["changes"]:
                path = self._vault / item["target"]
                if _hash(_read(path)) == item["old"]:
                    continue
                if item["backup"]:
                    data = _checked(self._root / item["backup"], item["old"])
                    _replace(path, data, item["new"])
                else:
                    _checked(path, item["new"])
                    path.unlink()
                    _sync(path.parent)
        self._retire(pending)

    def _retire(self, pending: PendingCommit) -> None:
        _require(_read(self._manifest) == _encode(pending), "manifest changed")
        self._manifest.unlink()
        _sync(self._root)
        for item in pending["changes"]:
            for name in (item["prepared"], item["backup"]):
                if name:
                    (self._root / name).unlink()
        (self._root / pending["copies"]).rmdir()

    def commit(self, previous: State, run: Run, required: set[str],
               selected: Sequence[SourceSnapshot], artifacts: Sequence[Artifact],
               expected: Mapping[Path, str | None], staged_hashes: Mapping[Path, str]) -> None:
        """One attempt per session. Supply trusted T-01 output and T-05a digests."""
        select_changed(previous, selected)
        offered = {s["source_id"]: s["fingerprint"] for s in selected}
        _require(bool(required) and required == offered.keys()
                 and run["input_snapshots"].items() <= offered.items(), "inputs")
        self._commit(previous, run, artifacts, expected, staged_hashes)

    def commit_review(self, previous: State, run: Run, artifacts: Sequence[Artifact],
                      expected: Mapping[Path, str | None], staged_hashes: Mapping[Path, str]) -> None:
        # A local decision never marks sources as processed.
        _require(run["input_snapshots"] == {} and any(a.target.parent == Path("daily")
                                                    for a in artifacts), "review inputs")
        self._commit(previous, run, artifacts, expected, staged_hashes)

    def _commit(self, previous: State, run: Run, artifacts: Sequence[Artifact],
                expected: Mapping[Path, str | None], staged_hashes: Mapping[Path, str]) -> None:
        _require(self._active, "inactive session")
        self._active = False
        previous, run = deepcopy((previous, run))
        candidate = candidate_state(previous, run)
        rid = run["run_id"]
        _identifier(rid)
        _require(self._state() == previous and _read(self._manifest) is None
                 and _read(self._receipt(rid)) is None, "stale run")
        _require(expected.keys() == staged_hashes.keys() == {a.target for a in artifacts},
                 "artifact inventory")
        staging = self._root / "staging" / rid
        _guard(staging.parent, True)
        _guard(staging, True)
        folder = self._root / ("copies-" + uuid4().hex)
        folder.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        owned: list[Path] = []
        try:
            changes: list[Change] = []
            seen = set()
            for i, artifact in enumerate(artifacts):
                name = artifact.target.as_posix()
                target = _target(name, seen)
                _require(str(artifact.staged) == str(staging / target), name)
                data = _checked(artifact.staged, staged_hashes[target])
                old = _read(self._vault / target)
                _require(_hash(old) == expected[target], name)
                backup, prepared = _copies(folder, i, expected[target])
                if backup:
                    _write(self._root / backup, old, owned)
                _write(self._root / prepared, data, owned)
                changes.append(Change(target=name, old=expected[target], new=staged_hashes[target],
                                      backup=backup, prepared=prepared))
            _sync(folder)
            _sync(self._root)
            pending = PendingCommit(run_id=rid, vault=str(self._vault), previous=previous,
                                    candidate=candidate, run=run, copies=folder.name, changes=changes)
            _require(not self._validate(pending), "checkpoint advanced")
            for item in changes:
                _require(_hash(_read(self._vault / item["target"])) == item["old"], item["target"])
            _replace(self._manifest, _encode(pending), None)
        except Exception:
            # replace may have succeeded even though publication raised.
            if _guard(self._root, True) and not _guard(self._manifest) and _guard(folder, True):
                for path in owned:
                    path.unlink(missing_ok=True)
                folder.rmdir()
            raise
        for item in changes:
            data = _checked(self._root / item["prepared"], item["new"])
            _replace(self._vault / item["target"], data, item["old"])
        _require(not self._validate(pending), "checkpoint advanced")
        for item in changes:
            _checked(self._vault / item["target"], item["new"])
        self._checkpoint.commit(previous, run)
        _sync(self._root)
        self._recover()


@contextmanager
def commit_session(runtime: Path, vault: Path) -> Iterator[Session]:
    for root in (runtime, vault):
        _require(root.is_absolute() and ".." not in root.parts, root)
        for parent in reversed(root.parents):
            _guard(parent, True)
        _guard(root, True)
    runtime, vault = runtime.resolve(), vault.resolve(strict=True)
    _require(not runtime.is_relative_to(vault) and not vault.is_relative_to(runtime), "roots")
    _guard(runtime / "state.lock")
    with locked_state(runtime) as checkpoint:
        session = Session(runtime, vault, checkpoint)
        session._recover()
        session._active = True
        try:
            yield session
        finally:
            session._active = False
