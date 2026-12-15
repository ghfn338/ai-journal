"""Recoverable, per-file publication in a fixed Obsidian vault."""

import json
from pathlib import Path
import re
from uuid import uuid4

from .commit import _hash, _read, _replace, _sync, _write
from .source import _unique, check_path

ROOTS = {"Проекты", "Личные знания", "Дневник", "Требует внимания"}
TOP = {"AI Journal.md", *(name + ".md" for name in ROOTS)}
_HEX = r"[0-9a-f]{64}"


def _page(name: str) -> Path:
    path = Path(name)
    if (path.as_posix() != name or path.is_absolute() or path.drive
            or any(part.startswith(".") or part.endswith((" ", "."))
                   or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                   or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", part.split(".")[0], re.I)
                   for part in path.parts)
            or path.suffix != ".md"
            or (path.name not in TOP if len(path.parts) == 1 else path.parts[0] not in ROOTS)):
        raise ValueError("Недопустимый путь публикации")
    return path


def _json(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")


class Publication:
    """Called under the canonical runtime lock and the publication lock."""

    def __init__(self, output: Path, state: Path):
        self.output = output
        self.state = state
        self.inventory = state / "inventory.json"
        self.pending = state / "pending.json"

    def _file(self, path: Path) -> bytes | None:
        check_path(path)
        return _read(path)

    def _target(self, name: str) -> Path:
        path = self.output / _page(name)
        check_path(path)
        return path

    def _decode_inventory(self, data: dict) -> dict:
        if (type(data) is not dict or data.keys() != {"output", "revision", "files"}
                or data["output"] != str(self.output)
                or not isinstance(data["revision"], str) or not re.fullmatch(_HEX, data["revision"])
                or type(data["files"]) is not dict):
            raise ValueError("Недопустимый реестр представления")
        names = set()
        for name, digest in data["files"].items():
            _page(name)
            if not isinstance(digest, str) or not re.fullmatch(_HEX, digest) or name.casefold() in names:
                raise ValueError("Недопустимый файл реестра представления")
            names.add(name.casefold())
        return data

    def current(self) -> dict | None:
        raw = self._file(self.inventory)
        return self._decode_inventory(json.loads(raw, object_pairs_hook=_unique)) if raw is not None else None

    def verify(self, files: dict[str, str]) -> None:
        for name, digest in files.items():
            self._expect(name, digest)

    def _expect(self, name: str, digest: str | None) -> None:
        if _hash(self._file(self._target(name))) != digest:
            raise ValueError(f"Пользовательский или изменённый файл: {name}")

    def _apply(self, name: str, content: bytes | None, expected: str | None) -> None:
        path = self._target(name)
        if content is None:
            self._expect(name, expected)
            path.unlink()
            _sync(path.parent)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _replace(path, content, expected)

    @staticmethod
    def _changes(previous: dict | None, next_state: dict) -> list[str]:
        old = previous["files"] if previous is not None else {}
        new = next_state["files"]
        # Switch the main navigation last. Obsidian can still see an intermediate state.
        return sorted((name for name in old.keys() | new.keys() if old.get(name) != new.get(name)),
                      key=lambda name: (name == "AI Journal.md", name))

    def _retire(self, raw: bytes, backups: Path, count: int) -> None:
        if self._file(self.pending) != raw:
            raise ValueError("Журнал публикации изменён")
        self.pending.unlink()
        _sync(self.state)
        for index in range(count):
            file = backups / f"{index}.old"
            check_path(file)
            file.unlink(missing_ok=True)
        backups.rmdir()

    def recover(self) -> None:
        raw = self._file(self.pending)
        if raw is None:
            return
        record = json.loads(raw, object_pairs_hook=_unique)
        if (type(record) is not dict or record.keys() != {"previous", "next", "backups"}
                or not isinstance(record["backups"], str)
                or not re.fullmatch(r"draft-[0-9a-f]{32}", record["backups"])):
            raise ValueError("Недопустимый журнал публикации")
        previous = record["previous"]
        if previous is not None:
            self._decode_inventory(previous)
        next_state = self._decode_inventory(record["next"])
        inventory = self.current()
        if inventory not in (previous, next_state):
            raise ValueError("Реестр изменился во время публикации")
        committed = inventory == next_state
        old, new = previous["files"] if previous is not None else {}, next_state["files"]
        names = self._changes(previous, next_state)
        folder = self.state / record["backups"]
        check_path(folder)
        backups = []
        for index, name in enumerate(names):
            live = _hash(self._file(self._target(name)))
            if live != new.get(name) and (committed or live != old.get(name)):
                raise ValueError(f"Файл изменён после прерывания публикации: {name}")
            data = self._file(folder / f"{index}.old")
            if _hash(data) != old.get(name):
                raise ValueError("Резервная копия страницы повреждена")
            if not committed and live != old.get(name):
                backups.append((name, data, live))
        for name, data, live in reversed(backups):
            self._apply(name, data, live)
        self._retire(raw, folder, len(names))

    def rebuild_missing_set(self, previous: dict) -> None:
        # Authorize a fresh publication only after loss of the whole owned set.
        # A partially present or edited set has to retain its ownership record.
        for name in previous["files"]:
            self._expect(name, None)
        if self._file(self.inventory) != _json(previous):
            raise ValueError("Реестр изменился перед пересборкой")
        self.inventory.unlink()
        _sync(self.state)

    def apply(self, previous: dict | None, revision: str, pages: dict[str, bytes]) -> None:
        old = previous["files"] if previous is not None else {}
        new = {name: _hash(data) for name, data in pages.items()}
        next_state = self._decode_inventory({"output": str(self.output), "revision": revision, "files": new})
        names = self._changes(previous, next_state)
        self.verify(old)
        for name in new.keys() - old.keys():
            self._expect(name, None)

        folder = self.state / ("draft-" + uuid4().hex)
        folder.mkdir()
        owned = []
        try:
            for index, name in enumerate(names):
                data = self._file(self._target(name))
                if _hash(data) != old.get(name):
                    raise ValueError(f"Файл изменился во время подготовки: {name}")
                if data is not None:
                    _write(folder / f"{index}.old", data, owned)
            _sync(folder)
            _sync(self.state)
            raw = _json({"previous": previous, "next": next_state, "backups": folder.name})
            _replace(self.pending, raw, None)
        except Exception:
            if self._file(self.pending) is None:
                for path in owned:
                    path.unlink(missing_ok=True)
                folder.rmdir()
            raise
        for name in names:
            self._apply(name, pages.get(name), old.get(name))
        self.verify(new)
        for name in old.keys() - new.keys():
            self._expect(name, None)
        _replace(self.inventory, _json(next_state), _hash(_json(previous)) if previous is not None else None)
        self._retire(raw, folder, len(names))
