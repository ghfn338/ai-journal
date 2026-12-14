"""Local UTF-8 JSON adapter. Keep configuration, input and runtime outside Git.

sources.local.json (absolute roots, every listed chat required):
{"input_root":"C:/data/input","runtime":"C:/data/runtime","chats":{
 "demo":{"path":"demo.json","platform":"local","project":"P","origin_ref":"chat-1"}}}
demo.json:
{"complete":true,"messages":[{"author":"user","content":"Hello",
 "message_id":"1","timestamp":"2026-01-01T00:00Z"}]}

Only message_id and timestamp are optional. All text except content must be
nonblank. Membership grants permission. Keep the chat key stable and unique
across configurations sharing runtime. Its SHA-256 is the source_id.
Resolve a locator by indexing messages in snapshots/<snapshot_id>.json
(zero based). The filename stem hashes the exact stored bytes.
Snapshot publication requires hard-link support in the runtime filesystem.
"""

import hashlib
import json
import ntpath
import os
import tempfile
from pathlib import Path, PureWindowsPath
from typing import NotRequired, TypedDict


class SourceChat(TypedDict):
    source_id: str
    platform: str
    project: str
    origin_ref: str
    allowed: bool


class SourceMessage(TypedDict):
    source_id: str
    locator: int
    author: str
    content: str
    message_id: NotRequired[str]
    timestamp: NotRequired[str]
    fingerprint: str


class SourceSnapshot(SourceChat):
    complete: bool
    messages: list[SourceMessage]
    snapshot_id: str
    fingerprint: str


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _read(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise ValueError("Expected a regular file")
    try:
        data = json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("JSON nesting exceeds the parser limit") from exc
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data


def _fields(obj: dict, required: set[str], optional: tuple = ()) -> None:
    if not isinstance(obj, dict) or not required <= obj.keys() <= required.union(optional):
        raise ValueError("Unexpected or missing fields")


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonblank text")
    return value


def _root(value: object) -> Path:
    path = Path(_text(value))
    if not path.is_absolute():
        raise ValueError("Expected absolute root")
    return path.resolve()


def _listed(root: Path, name: str) -> Path:
    parts = _text(name).replace("\\", "/").split("/")
    if PureWindowsPath(name).anchor or any(
        not p or ":" in p or p.endswith((" ", ".")) or ntpath.isreserved(p) for p in parts
    ):
        raise ValueError("Invalid relative path")
    path = root.joinpath(*parts).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("Source outside input root")
    return path


def _message(raw: dict, source_id: str, index: int) -> SourceMessage:
    _fields(raw, {"author", "content"}, ("message_id", "timestamp"))
    if not isinstance(raw["content"], str):
        raise ValueError("Expected text content")
    for key in raw.keys() - {"content"}:
        _text(raw[key])
    return SourceMessage(**raw, source_id=source_id, locator=index,
                         fingerprint=_digest(_canonical(raw)))


def _normalize(root: Path, key: str, entry: dict) -> dict:
    _fields(entry, {"path", "platform", "project", "origin_ref"})
    chat = SourceChat(source_id=_digest(_text(key).encode("utf-8")), allowed=True,
                      platform=_text(entry["platform"]), project=_text(entry["project"]),
                      origin_ref=_text(entry["origin_ref"]))
    raw = _read(_listed(root, entry["path"]))
    _fields(raw, {"complete", "messages"})
    if raw["complete"] is not True or not isinstance(raw["messages"], list):
        raise ValueError("Expected a complete message array")
    messages = [_message(item, chat["source_id"], i)
                for i, item in enumerate(raw["messages"])]
    return dict(chat, complete=True, messages=messages)


def _publish(target: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            # Link only the closed, complete file. Concurrent creators cannot replace it.
            try:
                os.link(temp, target)
            except FileExistsError:
                if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
                    raise FileExistsError("Snapshot conflict") from None
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)


def load_sources(config: Path) -> list[SourceSnapshot]:
    """Return the full batch or raise ValueError (input) / OSError (filesystem)."""
    settings = _read(config)
    _fields(settings, {"input_root", "runtime", "chats"})
    root = _root(settings["input_root"])
    directory = _root(settings["runtime"]) / "snapshots"
    chats = settings["chats"]
    if not isinstance(chats, dict) or not chats:
        raise ValueError("Expected a nonempty allowlist")
    batch = []
    for key, entry in chats.items():
        normalized = _normalize(root, key, entry)
        data = _canonical(normalized)
        digest = _digest(data)
        batch.append((SourceSnapshot(**normalized, snapshot_id=digest, fingerprint=digest), data))

    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve(strict=True) != directory:
        raise ValueError("Unexpected snapshots directory link")
    for snapshot, data in batch:
        _publish(directory / (snapshot["snapshot_id"] + ".json"), data)
    return [snapshot for snapshot, _ in batch]
