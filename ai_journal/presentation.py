"""Publish a disposable Obsidian view of a committed journal."""

import argparse
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import unicodedata
from urllib.parse import quote
from uuid import uuid4

from .commit import _read, _replace, _sync, _write
from .source import check_path
from .state import LockBusy, locked_state
from .storage import View, read_view

_HOME = Path("AI Journal.md")
_VIEW = Path("Представление AI Journal")
_OWNER = "ai-journal-presentation-v1"
_MANIFEST = Path(".manifest.json")
_FOLDERS = {"Знания", "Дневники", "Проекты"}
_HEX = r"[0-9a-f]{64}"
_MARKER = re.compile(r"<!-- " + _OWNER + r" (" + _HEX + r") -->")
_CREATE = re.compile(r"(create|revise) ([\w.-]+) v([1-9][0-9]*) — (.+)")
_DISPUTE = re.compile(r"(Open conflict|Decision) ([\w.-]+) on ([\w.-]+) — (.+)")
_LABELS = {
    "user_decision": "Решение пользователя", "user_report": "Сообщение пользователя",
    "ai_recommendation": "Рекомендация модели", "hypothesis": "Гипотеза",
    "verified_result": "Подтверждённый результат", "correction": "Уточнение",
    "unreviewed": "Без проверки", "needs_review": "Требует проверки",
}
_AUTHORS = {"user": "Пользователь", "assistant": "Ассистент", "system": "Система", "tool": "Инструмент"}


def _escape(value: str) -> str:
    return re.sub(r"([\\\x60*_{}\[\]()<>#+!|~&^])", r"\\\1", value)


def _text(value: str) -> str:
    return _escape(" ".join(value.split()))


def _titles(values: dict[str, str], default: str) -> dict[str, str]:
    titles = {}
    used = set()
    for key, value in sorted(values.items()):
        base = unicodedata.normalize("NFC", " ".join(value.split()))
        base = re.split(r"(?<=[.!?])\s+", base, maxsplit=1)[0]
        base = re.sub(r'[<>:"/\\|?*#\[\]^%]|[\x00-\x1f\x7f]', " ", base)
        base = " ".join(base.split()).strip(" .") or default
        if len(base) > 58:
            head = base[:34].rsplit(" ", 1)[0] if " " in base[:34] else base[:34]
            tail = base[-21:]
            if " " in tail:
                tail = tail.split(" ", 1)[1]
            base = f"{head} … {tail}"
        if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]", base.split(".")[0], re.I):
            base = f"{default} {base}"
        title, count = base, 2
        while title.casefold() in used:
            title = f"{base} ({count})"
            count += 1
        titles[key] = title
        used.add(title.casefold())
    return titles


def _callout(style: str, title: str, lines: list[str]) -> str:
    kind, collapsed = style.rstrip("-"), style.endswith("-")
    suffix = "-" if collapsed else ""
    return "\n".join([f"> [!{kind}]{suffix} {title}", *(("> " + line) if line else ">" for line in lines)])


def _quotation(value: str) -> str:
    return "\n".join("> " + _escape(line) for line in value.splitlines())


def _sources(runtime: Path, refs: list[dict]) -> str:
    lines = []
    for ref in refs:
        snapshot = ref["snapshot_id"]
        if not re.fullmatch(_HEX, snapshot):
            raise ValueError("Недопустимый идентификатор снимка")
        uri = (runtime / "snapshots" / f"{snapshot}.json").as_uri()
        author = _AUTHORS.get(ref["author"], "Автор источника")
        lines.append(f"- [Снимок источника](<{uri}>) · {author} · реплика {ref['locator']}")
        lines.append(_quotation(ref["quote"]))
    return "\n\n".join(lines)


def _metadata(op: dict, version: int) -> list[str]:
    lines = [f"- ID знания: {_text(op['knowledge_id'])}", f"- Версия: {version}",
             f"- Ожидаемая версия: {op['expected_version'] or '—'}",
             f"- Проект: {_text(op['project'])}", f"- Операция: {_text(op['action'])}",
             f"- Тип: {_text(op['kind'])}", f"- Статус: {_text(op['status'])}",
             f"- Проверка: {_text(op['review_status'])}"]
    lines.extend(f"- ID источника: {_text(ref['source_id'])} · ID снимка: {_text(ref['snapshot_id'])}"
                 f" · локатор: {ref['locator']} · автор: {_text(ref['author'])}"
                 for ref in op["source_refs"])
    return lines


class _Pages:
    def __init__(self, runtime: Path, vault: Path, view: View, generation: Path, formed: str):
        self.runtime, self.vault, self.view = runtime, vault, view
        self.generation, self.formed = generation, formed
        self.titles = _titles({key: history[-1]["content"] for key, history in view.notes.items()}, "Знание")
        self.projects = _titles({history[-1]["project"]: history[-1]["project"]
                                 for history in view.notes.values()}, "Проект")
        self.notes = {key: generation / "Знания" / f"{title}.md" for key, title in self.titles.items()}
        self.project_pages = {project: generation / "Проекты" / f"{title}.md"
                              for project, title in self.projects.items()}
        self.days = defaultdict(list)
        for run_id, entry in view.journal.items():
            self.days[entry.started_at[:10]].append((run_id, entry.events))
        self.daily = {day: generation / "Дневники" / f"{day}.md" for day in self.days}
        self.note_days = defaultdict(set)
        for day, runs in self.days.items():
            for _, events in runs:
                for event in events:
                    change = _CREATE.fullmatch(event)
                    dispute = _DISPUTE.fullmatch(event)
                    if change:
                        self.note_days[change[2]].add(day)
                    elif dispute:
                        self.note_days[dispute[3]].add(day)
        self.paths = {_HOME, *self.notes.values(), *self.project_pages.values(), *self.daily.values()}
        self.conflicts = defaultdict(list)
        for key, conflict in sorted(view.conflicts.items()):
            self.conflicts[conflict.proposal["knowledge_id"]].append((key, conflict))

    def link(self, source: Path, target: Path, title: str) -> str:
        if target not in self.paths:
            raise ValueError("Цель внутренней ссылки отсутствует")
        relative = posixpath.relpath(target.as_posix(), source.parent.as_posix())
        return f"[{_text(title)}]({quote(relative)})"

    def note_link(self, source: Path, key: str) -> str:
        return self.link(source, self.notes[key], self.titles[key])

    def navigation(self, page: Path) -> str:
        return self.link(page, _HOME, "AI Journal")

    def open_conflicts(self, page: Path) -> str:
        blocks = []
        for key, conflicts in self.conflicts.items():
            for _, conflict in conflicts:
                if conflict.status == "open":
                    blocks.append(_callout("warning", "Открытый конфликт", [
                        self.note_link(page, key), _text(conflict.proposal["content"])]))
        return "\n\n".join(blocks) or "Открытых конфликтов нет."

    def main(self) -> str:
        projects = [self.link(_HOME, path, project) for project, path in sorted(self.project_pages.items())]
        notes = [self.note_link(_HOME, key) for key in sorted(self.notes, key=self.titles.get)]
        days = [self.link(_HOME, self.daily[day], day) for day in sorted(self.daily, reverse=True)]
        return "\n\n".join([
            f"<!-- {_OWNER} {self.generation.name} -->",
            f"Пользовательское представление · сформировано {self.formed}",
            "## Проекты", "\n".join(f"- {item}" for item in projects) or "Проектов нет.",
            "## Актуальные знания", "\n".join(f"- {item}" for item in notes) or "Знаний пока нет.",
            "## Дневники", "\n".join(f"- {item}" for item in days) or "Записей пока нет.",
            "## Открытые конфликты", self.open_conflicts(_HOME),
        ]) + "\n"

    def note(self, key: str) -> str:
        page, history = self.notes[key], self.view.notes[key]
        current = history[-1]
        project = current["project"]
        nav = [self.navigation(page), self.link(page, self.project_pages[project], project)]
        nav.extend(self.link(page, self.daily[day], f"Дневник {day}")
                   for day in sorted(self.note_days[key], reverse=True))
        lines = [
            " · ".join(nav),
            "## Актуальное знание", _quotation(current["content"]),
            f"Версия {len(history)} · {_LABELS.get(current['status'], current['status'])} · "
            f"{_LABELS.get(current['review_status'], current['review_status'])}",
            "## Источники", _sources(self.runtime, current["source_refs"]),
            _callout("info-", "Технические сведения", [*_metadata(current, len(history)),
                     f"- [Каноническая заметка](<{(self.vault / 'knowledge' / (key + '.md')).as_uri()}>)"]),
            "## История изменений",
        ]
        if len(history) == 1:
            lines.append("Предыдущих версий нет.")
        for version, op in reversed(list(enumerate(history[:-1], 1))):
            lines.extend([f"### Версия {version}", _quotation(op["content"]),
                          _sources(self.runtime, op["source_refs"]),
                          _callout("info-", f"Сведения о версии {version}", _metadata(op, version))])
        for cid, conflict in self.conflicts[key]:
            proposal = conflict.proposal
            opened = conflict.status == "open"
            recorded = self.view.decisions.get(cid)
            lines.append(_callout("warning" if opened else "success",
                                  "Открытый конфликт" if opened else "Конфликт разрешён",
                                  [_text(proposal["content"])]))
            lines.append(_sources(self.runtime, proposal["source_refs"]))
            metadata = [f"- ID конфликта: {_text(cid)}", f"- Состояние: {conflict.status}",
                        *_metadata(proposal, proposal["expected_version"])]
            if recorded:
                day, decision = recorded
                metadata.extend([f"- Дата решения: {day}", f"- Действие: {_text(decision.choice)}",
                                 f"- ID решения: {_text(decision.conflict_id)}",
                                 f"- Ожидаемая версия решения: {decision.expected_version}",
                                 f"- ID источника решения: {_text(decision.source_ref['source_id'])}",
                                 f"- ID снимка решения: {_text(decision.source_ref['snapshot_id'])}",
                                 f"- Локатор решения: {decision.source_ref['locator']}",
                                 f"- Автор решения: {_text(decision.source_ref['author'])}"])
                lines.extend(["**Источник решения пользователя**",
                              _sources(self.runtime, [decision.source_ref])])
            lines.append(_callout("info-", "Сведения о конфликте", metadata))
        return "\n\n".join(lines) + "\n"

    def diary(self, day: str) -> str:
        page = self.daily[day]
        groups = defaultdict(list)
        runs = []
        for run_id, events in self.days[day]:
            runs.extend([f"- ID запуска: {_text(run_id)}", *(_text(event) for event in events)])
            for event in events:
                change = _CREATE.fullmatch(event)
                dispute = _DISPUTE.fullmatch(event)
                if change and change[2] in self.notes:
                    groups[change[1]].append(f"{self.note_link(page, change[2])} · "
                                              f"версия {change[3]} — {_text(change[4])}")
                elif dispute and dispute[3] in self.notes:
                    heading = "Конфликты, открытые в этот день" if dispute[1] == "Open conflict" else "Решения по конфликтам"
                    description = {"keep": "Подтверждённое знание сохранено",
                                   "revise": "Подтверждённое знание обновлено"}.get(dispute[4], dispute[4])
                    groups[heading].append(f"{self.note_link(page, dispute[3])} — {_text(description)}")
                else:
                    groups["Другие события"].append(_text(event))
        lines = [self.navigation(page)]
        for key, heading in (("create", "Новые знания"), ("revise", "Изменения"),
                             ("Конфликты, открытые в этот день", "Конфликты, открытые в этот день"),
                             ("Решения по конфликтам", "Решения по конфликтам"), ("Другие события", "Другие события")):
            if key in {"create", "revise"} or groups[key]:
                lines.extend([f"## {heading}", "\n".join(f"- {item}" for item in groups[key]) or "Нет."])
        lines.extend(["## Открытые конфликты сейчас", self.open_conflicts(page),
                      _callout("info-", "Технические сведения о запусках", [
                          f"- [Канонический дневник](<{(self.vault / 'daily' / (day + '.md')).as_uri()}>)",
                          *runs])])
        return "\n\n".join(lines) + "\n"

    def render(self) -> tuple[bytes, dict[Path, bytes]]:
        pages = {path: self.note(key) for key, path in self.notes.items()}
        for project, path in self.project_pages.items():
            notes = (self.note_link(path, key) for key in sorted(self.notes, key=self.titles.get)
                     if self.view.notes[key][-1]["project"] == project)
            pages[path] = f"{self.navigation(path)}\n\n## Актуальные знания\n\n" + "".join(f"- {link}\n" for link in notes)
        pages.update({path: self.diary(day) for day, path in self.daily.items()})
        return self.main().encode("utf-8"), {
            path.relative_to(self.generation): body.encode("utf-8") for path, body in pages.items()
        }


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _manifest(folder: Path) -> dict:
    raw = _read(folder / _MANIFEST)
    if raw is None:
        raise ValueError("Отсутствует манифест представления")
    manifest = json.loads(raw)
    if (type(manifest) is not dict or manifest.keys() != {"owner", "generation", "home", "files"}
            or manifest["owner"] != _OWNER or manifest["generation"] != folder.name
            or not isinstance(manifest["home"], str) or not re.fullmatch(_HEX, manifest["home"])
            or type(manifest["files"]) is not dict):
        raise ValueError("Неверный манифест представления")
    for name, digest in manifest["files"].items():
        path = Path(name)
        if (path.as_posix() != name or len(path.parts) != 2 or path.parts[0] not in _FOLDERS
                or path.suffix != ".md" or not isinstance(digest, str) or not re.fullmatch(_HEX, digest)):
            raise ValueError("Недопустимый путь в манифесте представления")
    index = _read(folder / ".index")
    marker = f"<!-- {_OWNER} {folder.name} -->".encode()
    if index is None or index.split(b"\n", 1)[0] != marker or _digest(index) != manifest["home"]:
        raise ValueError("Архив главной страницы изменён")
    return manifest


def _existing_manifest(folder: Path) -> dict:
    manifest = _manifest(folder)
    expected = {_MANIFEST, Path(".index"), *(Path(name) for name in manifest["files"])}
    actual = set()
    for child in folder.iterdir():
        check_path(child)
        if child.is_dir():
            if child.name not in {path.parts[0] for path in expected if len(path.parts) == 2}:
                raise ValueError("Посторонний каталог в комплекте")
            for file in child.iterdir():
                check_path(file)
                if not file.is_file():
                    raise ValueError("Посторонний объект в комплекте")
                actual.add(file.relative_to(folder))
        elif child.is_file():
            actual.add(child.relative_to(folder))
        else:
            raise ValueError("Посторонний объект в комплекте")
    if actual != expected:
        raise ValueError("Комплект содержит добавленные или отсутствующие файлы")
    for name, digest in manifest["files"].items():
        data = _read(folder / name)
        if data is None or _digest(data) != digest:
            raise ValueError("Страница комплекта изменена")
    index = _read(folder / ".index")
    if index is None or _digest(index) != manifest["home"]:
        raise ValueError("Архив главной страницы изменён")
    return manifest


def _prune(parent: Path, active: Path) -> int:
    removed = 0
    for folder in parent.iterdir():
        if folder == active or not re.fullmatch(_HEX, folder.name):
            continue
        try:
            check_path(folder)
            manifest = _existing_manifest(folder)
        except (OSError, ValueError):
            continue
        # Delete only the verified inventory, without following links or
        # recursively deleting anything added after inspection.
        for name, digest in manifest["files"].items():
            path = folder / name
            data = _read(path)
            if data is None or _digest(data) != digest:
                raise ValueError("Страница изменилась во время очистки")
            path.unlink()
        for directory in {Path(name).parts[0] for name in manifest["files"]}:
            (folder / directory).rmdir()
        (folder / ".index").unlink()
        (folder / _MANIFEST).unlink()
        folder.rmdir()
        removed += 1
    return removed


def _publish(runtime: Path, vault: Path, output: Path, view: View,
             hashes: dict[Path, str], prune: bool) -> Path:
    home = output / _HOME
    existing = _read(home)
    parent = output / _VIEW
    check_path(parent)
    parent.mkdir(exist_ok=True)
    revision = _digest(json.dumps([_OWNER, str(runtime), str(vault), sorted((p.as_posix(), h) for p, h in hashes.items())],
                                  ensure_ascii=False).encode("utf-8"))
    active = parent / revision
    check_path(active)
    if existing is not None:
        first = existing.decode("utf-8").split("\n", 1)[0]
        marker = _MARKER.fullmatch(first)
        if marker is None:
            raise ValueError("AI Journal.md уже существует и не принадлежит представлению")
        previous = parent / marker[1]
        check_path(previous)
        if _manifest(previous)["home"] != _digest(existing):
            raise ValueError("Главная страница представления была изменена")
        if previous == active:
            _existing_manifest(active)
            if prune:
                _prune(parent, active)
            return home

    formed = datetime.now().astimezone().isoformat(timespec="seconds")
    index, pages = _Pages(runtime, vault, view, _VIEW / revision, formed).render()
    manifest = {"owner": _OWNER, "generation": revision, "home": _digest(index),
                "files": {path.as_posix(): _digest(data) for path, data in pages.items()}}
    # A failed index replacement may leave a complete unreferenced set.
    # Use a fresh install directory name only for staging, not for the view.
    if active.exists():
        previous = _existing_manifest(active)
        if previous["files"] != manifest["files"]:
            raise ValueError("Обнаружен несовместимый комплект представления")
        # Reconstruct the identical index that was intended for this set.
        raw = _read(active / ".index")
        if raw is None or _digest(raw) != previous["home"]:
            raise ValueError("Невозможно восстановить главную страницу комплекта")
        index = raw
    else:
        stage = parent / (".stage-" + uuid4().hex)
        stage.mkdir()
        for path, data in pages.items():
            target = stage / path
            target.parent.mkdir(exist_ok=True)
            _write(target, data)
        _write(stage / ".index", index)
        _write(stage / _MANIFEST, json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
        for directory in {path.parent for path in pages}:
            _sync(stage / directory)
        _sync(stage)
        os.rename(stage, active)
        _sync(parent)
        _existing_manifest(active)
    _replace(home, index, None if existing is None else _digest(existing))
    if prune:
        _prune(parent, active)
    return home


def publish(runtime: Path, vault: Path, output: Path, *, prune: bool = False) -> Path:
    for path in (runtime, vault, output):
        if not path.is_absolute():
            raise ValueError("Укажите абсолютные пути")
        check_path(path)
    runtime, vault, output = runtime.resolve(strict=True), vault.resolve(strict=True), output.resolve()
    for left, right in ((runtime, vault), (runtime, output), (vault, output)):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError("Runtime, рабочий vault и пользовательский vault должны быть раздельными")
    check_path(runtime / "state.lock")
    with locked_state(runtime):
        pending = runtime / "pending.json"
        check_path(pending)
        if pending.exists():
            raise ValueError("Незавершённая транзакция: представление не опубликовано")
        view, hashes = read_view(runtime, vault)
        output.mkdir(parents=True, exist_ok=True)
        lock = output / ".ai-journal"
        check_path(lock / "state.lock")
        with locked_state(lock):
            return _publish(runtime, vault, output, view, hashes, prune)


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m ai_journal present", allow_abbrev=False)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--prune", action="store_true")
    args = parser.parse_args(argv)
    try:
        print(publish(args.runtime, args.vault, args.output, prune=args.prune))
        return 0
    except (OSError, ValueError, LockBusy, KeyError, TypeError, IndexError) as exc:
        print(f"Представление не опубликовано: {exc}", file=sys.stderr)
        return 1
