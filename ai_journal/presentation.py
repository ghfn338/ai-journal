"""Publish a disposable Obsidian view of a committed journal."""

import argparse
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import posixpath
import re
import sys
from urllib.parse import quote

from . import catalog
from .publication import Publication
from .source import check_path
from .state import LockBusy, locked_state
from .storage import View, _legacy_filenames, read_view

_HOME = Path("AI Journal.md")
_PROJECTS = Path("Проекты.md")
_PERSONAL = Path("Личные знания.md")
_DAILY = Path("Дневник.md")
_ATTENTION = Path("Требует внимания.md")
_HEX = r"[0-9a-f]{64}"
_CREATE = re.compile(r"(create|revise|Review) ([\w.-]+) v([1-9][0-9]*) — (.+)")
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


class _Pages:
    def __init__(self, runtime: Path, vault: Path, view: View):
        self.runtime, self.vault, self.view = runtime, vault, view
        self.topics = dict(view.topics)
        self.notes = {}
        self.project_pages = {}
        self.sections = defaultdict(lambda: defaultdict(list))
        self.pending = []
        self.days = defaultdict(list)
        self.conflicts = defaultdict(list)
        all_paths = {_HOME, _PROJECTS, _PERSONAL, _DAILY, _ATTENTION}
        cases = {path.as_posix().casefold() for path in all_paths}

        def register(path):
            name = path.as_posix().casefold()
            if name in cases:
                raise ValueError(f"Совпали пути представления: {path}")
            cases.add(name)
            all_paths.add(path)
            return path

        for key, name in _legacy_filenames(view).items():
            self.topics[key] = dict(title=name, filename=name, category=catalog.UNCATEGORIZED, placement="assigned")
        for key, history in view.notes.items():
            project = history[-1]["project"]
            topic = self.topics[key]
            category = catalog.safe_name(topic["category"], catalog.UNCATEGORIZED)
            filename = topic["filename"] + ".md"
            if topic["placement"] == "needs_review":
                folder = Path("Требует внимания", catalog.safe_name(project), category)
                self.pending.append(key)
            else:
                if project == catalog.PERSONAL:
                    folder = Path("Личные знания", category)
                else:
                    name = catalog.safe_name(project, "Проект")
                    if project not in self.project_pages:
                        self.project_pages[project] = register(Path("Проекты", name + ".md"))
                    folder = Path("Проекты", name, category)
                self.sections[project][topic["category"]].append(key)
            self.notes[key] = register(folder / filename)
        for key, conflict in sorted(view.conflicts.items()):
            self.conflicts[conflict.proposal["knowledge_id"]].append((key, conflict))
        for run_id, entry in view.journal.items():
            self.days[entry.started_at[:10]].extend(entry.events)
        self.daily = {day: register(Path("Дневник", day + ".md")) for day in self.days}
        self.paths = all_paths

    def link(self, page: Path, target: Path, label: str) -> str:
        if target not in self.paths:
            raise ValueError("Цель внутренней ссылки отсутствует")
        return f"[{_text(label)}]({quote(posixpath.relpath(target.as_posix(), page.parent.as_posix()))})"

    def note_link(self, page: Path, key: str) -> str:
        return self.link(page, self.notes[key], self.topics[key]["title"])

    def nav(self, page: Path) -> str:
        return self.link(page, _HOME, "AI Journal")

    def categories(self, page: Path, project: str) -> list[str]:
        lines = []
        for category, keys in sorted(self.sections[project].items()):
            lines.extend([f"## {_text(category)}", "\n".join(
                "- " + self.note_link(page, key) for key in sorted(keys, key=lambda k: self.topics[k]["title"]))])
        return lines or ["Знаний пока нет."]

    def note(self, key: str) -> str:
        page, history = self.notes[key], self.view.notes[key]
        current, topic = history[-1], self.topics[key]
        project = current["project"]
        needs_review = topic["placement"] == "needs_review"
        navigation = self.nav(page)
        if needs_review:
            navigation += " · " + self.link(page, _ATTENTION, "Требует внимания")
        elif project == catalog.PERSONAL:
            navigation += " · " + self.link(page, _PERSONAL, "Личные знания")
        else:
            navigation += " · " + self.link(page, self.project_pages[project], project)
        lines = [navigation, "## Предложение на проверке" if needs_review else "## Актуальное знание",
                 _quotation(current["content"]),
                 f"Версия {len(history)} · {_LABELS.get(current['status'], current['status'])} · "
                 f"{_LABELS.get(current['review_status'], current['review_status'])}",
                 "## Источники", _sources(self.runtime, current["source_refs"]), "## История изменений"]
        if len(history) == 1:
            lines.append("Предыдущих версий нет.")
        for version, op in reversed(list(enumerate(history[:-1], 1))):
            lines.extend([f"### Версия {version}", _quotation(op["content"]),
                          _sources(self.runtime, op["source_refs"])])
        for cid, conflict in self.conflicts[key]:
            opened = conflict.status == "open"
            lines.append(_callout("warning" if opened else "success",
                                  "Открытый конфликт" if opened else "Конфликт разрешён",
                                  [_text(conflict.proposal["content"])]))
            lines.append(_sources(self.runtime, conflict.proposal["source_refs"]))
            if cid in self.view.decisions:
                _, decision = self.view.decisions[cid]
                lines.extend(["**Источник решения пользователя**",
                              _sources(self.runtime, [decision.source_ref])])
        canonical = (self.vault / "knowledge" / f"{key}.md").as_uri()
        lines.append(_callout("info-", "Полные сведения", [f"[Каноническая заметка](<{canonical}>)"]))
        return "\n\n".join(lines) + "\n"

    def diary(self, day: str) -> str:
        page = self.daily[day]
        groups = defaultdict(list)
        for event in self.days[day]:
            change, dispute = _CREATE.fullmatch(event), _DISPUTE.fullmatch(event)
            if change and change[2] in self.notes:
                groups[change[1]].append(f"{self.note_link(page, change[2])} · "
                                         f"версия {change[3]} — {_text(change[4])}")
            elif dispute and dispute[3] in self.notes:
                heading = "open" if dispute[1] == "Open conflict" else "decision"
                description = {"keep": "Подтверждённое знание сохранено",
                               "revise": "Подтверждённое знание обновлено"}.get(dispute[4], dispute[4])
                groups[heading].append(f"{self.note_link(page, dispute[3])} — {_text(description)}")
            else:
                canonical = (self.vault / "daily" / f"{day}.md").as_uri()
                groups["other"].append(f"[Событие в исходном журнале](<{canonical}>)")
        lines = [self.nav(page) + " · " + self.link(page, _DAILY, "Ежедневный дневник")]
        for key, title in (("create", "Новые знания"), ("revise", "Изменения"),
                           ("Review", "Предложения на проверке"), ("open", "Конфликты, открытые в этот день"),
                           ("decision", "Решения по конфликтам"), ("other", "Другие события")):
            if groups[key] or key in {"create", "revise"}:
                lines.extend([f"## {title}", "\n".join("- " + item for item in groups[key]) or "Нет."])
        return "\n\n".join(lines) + "\n"

    def render(self) -> dict[str, bytes]:
        intro = self.nav
        pages = {path: self.note(key) for key, path in self.notes.items()}
        for project, path in self.project_pages.items():
            pages[path] = "\n\n".join([intro(path), *self.categories(path, project)]) + "\n"
        pages[_PROJECTS] = "\n\n".join([intro(_PROJECTS), "\n".join(
            "- " + self.link(_PROJECTS, path, project) for project, path in sorted(self.project_pages.items())
        ) or "Проектов нет."]) + "\n"
        pages[_PERSONAL] = "\n\n".join([intro(_PERSONAL), *self.categories(_PERSONAL, catalog.PERSONAL)]) + "\n"
        pages[_DAILY] = "\n\n".join([intro(_DAILY), "\n".join(
            "- " + self.link(_DAILY, self.daily[day], day) for day in sorted(self.daily, reverse=True)
        ) or "Записей пока нет."]) + "\n"
        pages.update({path: self.diary(day) for day, path in self.daily.items()})
        pending = ["- " + self.note_link(_ATTENTION, key) for key in self.pending]
        conflicts = [_callout("warning", "Открытый конфликт",
                              [self.note_link(_ATTENTION, key), _text(conflict.proposal["content"])])
                     for key, items in self.conflicts.items() for _, conflict in items if conflict.status == "open"]
        pages[_ATTENTION] = "\n\n".join([intro(_ATTENTION), "## Принадлежность на проверке",
                                         "\n".join(pending) or "Нет.", "## Открытые конфликты",
                                         "\n\n".join(conflicts) or "Нет."]) + "\n"
        pages[_HOME] = "\n\n".join([
            "Пользовательское представление · сформировано " + datetime.now().astimezone().isoformat(timespec="seconds"),
            "\n".join("- " + self.link(_HOME, path, path.stem) for path in (_PROJECTS, _PERSONAL, _DAILY, _ATTENTION)),
        ]) + "\n"
        return {path.as_posix(): text.encode("utf-8") for path, text in pages.items()}


def publish(runtime: Path, vault: Path, output: Path, *, rebuild: bool = False) -> Path:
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
            raise ValueError("Незавершённая транзакция канонической базы")
        view, hashes = read_view(runtime, vault)
        output.mkdir(parents=True, exist_ok=True)
        identity = sha256(str(output).casefold().encode("utf-8")).hexdigest()
        journal = runtime / "presentation" / identity
        check_path(journal)
        journal.mkdir(parents=True, exist_ok=True)
        publication = Publication(output, journal)
        publication.recover()
        revision = sha256(json.dumps(["persistent-v1", str(runtime), str(vault),
                         sorted((p.as_posix(), h) for p, h in hashes.items())]).encode()).hexdigest()
        current = publication.current()
        if rebuild and current is not None:
            publication.rebuild_missing_set(current)
            current = None
        if current is not None and current["revision"] == revision:
            publication.verify(current["files"])
        else:
            publication.apply(current, revision, _Pages(runtime, vault, view).render())
        return output / _HOME


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m ai_journal present", allow_abbrev=False)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args(argv)
    try:
        print(publish(args.runtime, args.vault, args.output, rebuild=args.rebuild))
        return 0
    except (OSError, ValueError, LockBusy, KeyError, TypeError, IndexError) as exc:
        print(f"Представление не опубликовано: {exc}", file=sys.stderr)
        return 1
