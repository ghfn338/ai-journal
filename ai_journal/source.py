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
import re
import stat
import sys
from dataclasses import dataclass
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


def check_path(path: Path) -> None:
    if ".." in path.parts:
        raise ValueError("Parent traversal")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
            raise ValueError("Linked path")


_MAX_INPUT_BYTES = 4 * 1024 * 1024


def _opened_path(fd: int) -> Path:
    """Resolve the actual file handle, with no pathname-based fallback."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        resolve = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        resolve.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
        resolve.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        size = resolve(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if not 0 < size < len(buffer):
            raise ValueError("Cannot determine opened file path")
        # FILE_NAME_NORMALIZED | VOLUME_NAME_DOS. Only accept local drive paths.
        native = buffer.value
        if not re.match(r"^\\\\\?\\[A-Za-z]:\\", native):
            raise ValueError("Expected a local drive for the opened file")
        return Path(native[4:])
    if sys.platform.startswith("linux"):
        return Path(os.readlink(f"/proc/self/fd/{fd}"))
    raise ValueError("Opened file verification is unavailable on this platform")


def _regular(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_ino != 0 and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


class InputSizeLimitError(ValueError):
    def __init__(self, size: int):
        super().__init__("JSON input exceeds the size limit")
        self.size = size


def _read_bytes(path: Path, *, root: Path | None = None, limit: int) -> bytes:
    path = path.absolute()
    check_path(path)
    selected = path.lstat()
    if not _regular(selected):
        raise ValueError("Expected an identifiable regular file with one link")
    expected = path.resolve(strict=True)
    if not os.path.samestat(selected, expected.lstat()):
        raise ValueError("Selected file path changed")
    if root is None:
        root = expected.parent
    if expected.parts[:len(root.parts)] != root.parts or expected == root:
        raise ValueError("Selected file outside approved root")
    with path.open("rb") as stream:
        fd = stream.fileno()
        opened = os.fstat(fd)
        actual = _opened_path(fd)
        # Exact canonical components also handle case-sensitive Windows directories.
        if (actual.parts != expected.parts or not _regular(opened)
                or not os.path.samestat(selected, opened)):
            raise ValueError("Opened file differs from selected file")
        if opened.st_size > limit:
            raise InputSizeLimitError(opened.st_size)
        raw = stream.read(opened.st_size)
        after = os.fstat(fd)
        if (len(raw) != opened.st_size or after.st_size != opened.st_size
                or after.st_mtime_ns != opened.st_mtime_ns or not _regular(after)):
            raise ValueError("File changed during read")
    return raw


def _read(path: Path, *, root: Path | None = None) -> dict[str, object]:
    raw = _read_bytes(path, root=root, limit=_MAX_INPUT_BYTES)
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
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
    check_path(path)
    # The runtime may not exist yet. Verify the nearest existing directory
    # before carrying any missing path components forward.
    for anchor in (path, *path.parents):
        try:
            selected = anchor.lstat()
        except FileNotFoundError:
            continue
        resolved = anchor.resolve(strict=True)
        if (not stat.S_ISDIR(selected.st_mode)
                or getattr(selected, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or selected.st_ino == 0 or not os.path.samestat(selected, resolved.lstat())):
            raise ValueError("Configured root path changed or is not a directory")
        return resolved / path.relative_to(anchor)
    raise ValueError("Cannot determine configured root")


def _listed(root: Path, name: str) -> Path:
    parts = _text(name).replace("\\", "/").split("/")
    if PureWindowsPath(name).anchor or any(
        not p or ":" in p or p.endswith((" ", ".")) or ntpath.isreserved(p) for p in parts
    ):
        raise ValueError("Invalid relative path")
    path = root.joinpath(*parts)
    check_path(path)
    resolved = path.resolve(strict=True)
    if resolved != path or resolved.parts[:len(root.parts)] != root.parts:
        raise ValueError("Source outside input root or linked")
    return resolved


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
    return normalize_messages(key, entry, _read(_listed(root, entry["path"]), root=root))


def normalize_messages(key: str, entry: dict, raw: dict) -> dict:
    chat = SourceChat(source_id=_digest(_text(key).encode("utf-8")), allowed=True,
                      platform=_text(entry["platform"]), project=_text(entry["project"]),
                      origin_ref=_text(entry["origin_ref"]))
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
                check_path(target)
                if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
                    raise FileExistsError("Snapshot conflict") from None
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class Settings:
    root: Path
    runtime: Path
    chats: dict[str, dict]

    @property
    def required(self) -> set[str]:
        return {_digest(key.encode("utf-8")) for key in self.chats}


def load_settings(config: Path) -> Settings:
    settings = _read(config)
    _fields(settings, {"input_root", "runtime", "chats"})
    root = _root(settings["input_root"])
    runtime = _root(settings["runtime"])
    chats = settings["chats"]
    if not isinstance(chats, dict) or not chats:
        raise ValueError("Expected a nonempty allowlist")
    return Settings(root, runtime, chats)


def load_sources(config: Path | Settings) -> list[SourceSnapshot]:
    settings = config if isinstance(config, Settings) else load_settings(config)
    directory = settings.runtime / "snapshots"
    check_path(directory)
    batch = []
    for key, entry in settings.chats.items():
        normalized = _normalize(settings.root, key, entry)
        data = _canonical(normalized)
        digest = _digest(data)
        batch.append((SourceSnapshot(**normalized, snapshot_id=digest, fingerprint=digest), data))

    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve(strict=True) != directory:
        raise ValueError("Unexpected snapshots directory link")
    for snapshot, data in batch:
        _publish(directory / (snapshot["snapshot_id"] + ".json"), data)
    return [snapshot for snapshot, _ in batch]
