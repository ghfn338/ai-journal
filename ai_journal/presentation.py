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
from urllib.parse import quote, unquote

from . import catalog
from .publication import Publication
from .source import _read_bytes as read_bytes, _unique, check_path
from .commit import _hash, _replace
from .state import LockBusy, locked_state
from .storage import _REVIEW_DECISION, View, _legacy_filenames, read_view

_HOME = Path("AI Journal.md")
_PROJECTS = Path("Проекты.md")
_PERSONAL = Path("Личные знания.md")
_DAILY = Path("Дневник.md")
_REVIEW_LABELS = {"accept": "Принято как новое знание", "revise": "Применено как обновление",
                  "reject": "Отклонено пользователем"}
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


def _project_labels(runtime):
    path = runtime / "project-labels.json"
    check_path(path)
    raw = read_bytes(path, root=runtime, limit=source_label_limit) if path.exists() else None
    labels = json.loads(raw, object_pairs_hook=_unique) if raw is not None else {}
    if not isinstance(labels, dict) or any(
        not isinstance(item, dict) or item.keys() != {"name", "folder"}
        or not _valid_project_name(item["name"]) or not _valid_project_name(item["folder"])
        or not _valid_project_folder(item["folder"])
        for item in labels.values()
    ):
        raise ValueError("Недопустимые названия проектов")
    if len({catalog.normalized(item["folder"]) for item in labels.values()}) != len(labels):
        raise ValueError("Совпали папки проектов")
    return labels, raw


source_label_limit = 64 * 1024


def _valid_project_name(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 160 and value.isprintable()


def _valid_project_folder(folder):
    return (len(folder) <= 70 and folder == folder.strip(" .")
            and not re.search(r'[<>:"/\\|?*#\[\]^%]', folder)
            and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]", folder.split(".")[0], re.I))


def remember_project_name(runtime: Path, project: str, name: str) -> None:
    """Register one verified display name while keeping its reading path stable."""
    if not _valid_project_name(project) or not _valid_project_name(name) or project == catalog.PERSONAL:
        raise ValueError("Недопустимое название проекта")
    check_path(runtime / "state.lock")
    with locked_state(runtime):
        labels, raw = _project_labels(runtime)
        if project in labels and labels[project]["name"] == name:
            return
        if project in labels:
            folder = labels[project]["folder"]
        else:
            used = {catalog.normalized(entry["folder"]) for entry in labels.values()}
            base = ("Проект " + name) if catalog.normalized(name).startswith("g-p-") else name
            folder = catalog.reserve_name(base, used, "Проект")
        labels[project] = {"name": name, "folder": folder}
        data = json.dumps(labels, ensure_ascii=False, sort_keys=True).encode()
        if len(data) > source_label_limit:
            raise ValueError("Слишком большой каталог названий")
        _replace(runtime / "project-labels.json", data, _hash(raw))


class _Pages:
    def __init__(self, runtime: Path, vault: Path, view: View, labels=None):
        self.runtime, self.vault, self.view = runtime, vault, view
        self.labels = labels or {}
        self.aliases = {}
        self.topics = dict(view.topics)
        self.notes = {}
        self.project_pages = {}
        self.sections = defaultdict(lambda: defaultdict(list))
        self.pending = []
        self.days = defaultdict(list)
        self.conflicts = defaultdict(list)
        self.fallbacks = {}
        used_folders = {catalog.normalized(label["folder"]) for label in self.labels.values()}
        for project in sorted({history[-1]["project"] for history in view.notes.values()}):
            if project not in self.labels and re.fullmatch(r"g-p-[a-z0-9]+", project):
                self.fallbacks[project] = catalog.reserve_name("Проект без названия", used_folders, "Проект")
        all_paths = {_HOME, _PROJECTS, _PERSONAL, _DAILY, _ATTENTION}
        cases = {path.as_posix().casefold() for path in all_paths}

        def register(path):
            name = path.as_posix().casefold()
            if name in cases:
                raise ValueError(f"Совпали пути представления: {path}")
            cases.add(name)
            all_paths.add(path)
            return path

        def alias(old, new):
            if old != new:
                self.aliases[old] = new

        for key, name in _legacy_filenames(view).items():
            self.topics[key] = dict(title=name, filename=name, category=catalog.UNCATEGORIZED, placement="assigned")
        for key, history in view.notes.items():
            project = history[-1]["project"]
            topic = self.topics[key]
            category = catalog.safe_name(topic["category"], catalog.UNCATEGORIZED)
            filename = topic["filename"] + ".md"
            legacy_folder = None
            folder_name = self.labels.get(project, {}).get("folder", self.fallbacks.get(project))
            if topic["placement"] == "needs_review":
                legacy_folder = Path("Требует внимания", catalog.safe_name(project), category)
                folder = Path("Требует внимания", folder_name, category) if folder_name else legacy_folder
                self.pending.append(key)
            else:
                if project == catalog.PERSONAL:
                    folder = Path("Личные знания", category)
                else:
                    legacy_name = catalog.safe_name(project, "Проект")
                    name = folder_name or legacy_name
                    legacy_folder = Path("Проекты", legacy_name, category)
                    if project not in self.project_pages:
                        self.project_pages[project] = register(Path("Проекты", name + ".md"))
                        alias(Path("Проекты", legacy_name + ".md"), self.project_pages[project])
                    folder = Path("Проекты", name, category)
                self.sections[project][topic["category"]].append(key)
            self.notes[key] = register(folder / filename)
            if legacy_folder is not None:
                alias(legacy_folder / filename, self.notes[key])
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

    def project_title(self, project):
        return self.labels.get(project, {}).get("name", self.fallbacks.get(project, project))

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
            navigation += " · " + self.link(page, self.project_pages[project], self.project_title(project))
        decision = self.view.reviewed.get(key)
        heading = "Рассмотренное предложение" if decision else (
            "Предложение на проверке" if needs_review else "Актуальное знание")
        lines = [navigation, "## " + heading,
                 _quotation(current["content"]),
                 f"Версия {len(history)} · {_LABELS.get(current['status'], current['status'])} · "
                 + (_REVIEW_LABELS[decision.choice] if decision else
                  _LABELS.get(current['review_status'], current['review_status'])),
                 "## Источники", _sources(self.runtime, current["source_refs"]), "## История изменений"]
        if decision and decision.result:
            lines.insert(2, self.note_link(page, decision.result))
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
            if review := _REVIEW_DECISION.fullmatch(event):
                key, choice, result = review.groups()
                link = self.note_link(page, result if result != "-" else key)
                groups["review_decision"].append(link + " — " + _REVIEW_LABELS[choice])
            elif change and change[2] in self.notes:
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
                           ("Review", "Предложения, поступившие на проверку"), ("review_decision", "Решения по предложениям"),
                           ("open", "Конфликты, открытые в этот день"),
                           ("decision", "Решения по конфликтам"), ("other", "Другие события")):
            if groups[key] or key in {"create", "revise"}:
                lines.extend([f"## {title}", "\n".join("- " + item for item in groups[key]) or "Нет."])
        return "\n\n".join(lines) + "\n"

    def render(self, retained=()) -> dict[str, bytes]:
        intro = self.nav
        pages = {path: self.note(key) for key, path in self.notes.items()}
        for project, path in self.project_pages.items():
            header = [intro(path)]
            if project in self.labels or project in self.fallbacks:
                header.append("## " + _text(self.project_title(project)))
            if re.fullmatch(r"g-p-[a-z0-9]+", project):
                header.append(f"<!-- ai-journal: project-id {project} -->")
            newline = chr(10)
            pages[path] = (newline * 2).join([*header, *self.categories(path, project)]) + newline
        for old in retained:
            if old in pages:
                raise ValueError("Путь перехода совпал с актуальной страницей")
            target = self.aliases[old]
            pages[old] = chr(10).join(["Эта страница переехала.", "",
                                       self.link(old, target, "Открыть актуальную страницу"), ""])
        pages[_PROJECTS] = "\n\n".join([intro(_PROJECTS), "\n".join(
            "- " + self.link(_PROJECTS, path, self.project_title(project)) for project, path in sorted(self.project_pages.items())
        ) or "Проектов нет."]) + "\n"
        pages[_PERSONAL] = "\n\n".join([intro(_PERSONAL), *self.categories(_PERSONAL, catalog.PERSONAL)]) + "\n"
        pages[_DAILY] = "\n\n".join([intro(_DAILY), "\n".join(
            "- " + self.link(_DAILY, self.daily[day], day) for day in sorted(self.daily, reverse=True)
        ) or "Записей пока нет."]) + "\n"
        pages.update({path: self.diary(day) for day, path in self.daily.items()})
        pending = ["- " + self.note_link(_ATTENTION, key) for key in self.pending if key not in self.view.reviewed]
        conflicts = [_callout("warning", "Открытый конфликт",
                              [self.note_link(_ATTENTION, key), _text(conflict.proposal["content"])])
                     for key, items in self.conflicts.items() for _, conflict in items if conflict.status == "open"]
        pages[_ATTENTION] = "\n\n".join([intro(_ATTENTION), "## Предложения на проверке",
                                         "Откройте команду Obsidian «AI Journal: Рассмотреть предложения».",
                                         "\n".join(pending) or "Нет.", "## Открытые конфликты",
                                         "\n\n".join(conflicts) or "Нет."]) + "\n"
        pages[_HOME] = "\n\n".join([
            "Пользовательское представление · сформировано " + datetime.now().astimezone().isoformat(timespec="seconds"),
            "\n".join("- " + self.link(_HOME, path, path.stem) for path in (_PROJECTS, _PERSONAL, _DAILY, _ATTENTION)),
        ]) + "\n"
        return {path.as_posix(): text.encode("utf-8") for path, text in pages.items()}


_REFERENCES = re.compile(r'\[\[([^\]\n]+)\]\]|\]\(\s*(<[^>\n]+>|[^)\n]+)\)|'
                         r'^\s*\[[^\]\n]+\]:\s*(<[^>\n]+>|\S+)|"file"\s*:\s*("(?:[^"\\]|\\.)*")', re.M)


def _alias_references(scope, output, owned, candidates):
    """Conservatively retain old pages referenced from unmanaged files in the Vault."""
    if not candidates:
        return set()
    fold = lambda value: unquote(value).replace("\\", "/").casefold()
    by_name = defaultdict(set)
    paths = {}
    for alias in candidates:
        for name in (alias.name, alias.stem):
            by_name[fold(name)].add(alias)
        paths[alias] = fold((output / alias).relative_to(scope).as_posix())
    retained = set()
    remain = 64 * 1024**2

    def inspect(file):
        nonlocal remain
        if file in owned:
            return
        data = read_bytes(file, root=scope, limit=min(remain, 4 * 1024**2))
        remain -= len(data)
        original = data.decode("utf-8-sig")
        text = fold(original)
        for alias, expected in paths.items():
            if expected in text or expected.removesuffix(".md") + "#" in text:
                retained.add(alias)
        for match in _REFERENCES.finditer(original):
            raw = next(group for group in match.groups() if group is not None)
            if match.lastindex == 4:
                raw = json.loads(raw)
            raw = raw.split("|", 1)[0].split("#", 1)[0].strip().strip("<>")
            ref = fold(raw)
            if "://" in ref:
                continue
            if "/" not in ref:
                retained.update(by_name.get(ref, ()))
            else:
                # A qualified link may be Vault-relative, note-relative or Obsidian's shortest path.
                relative = posixpath.normpath(posixpath.join(fold(file.parent.relative_to(scope).as_posix()), ref))
                for alias, expected in paths.items():
                    if any(candidate == value or candidate.endswith("/" + value)
                           for candidate in (expected, expected.removesuffix(".md"))
                           for value in (ref, relative)):
                        retained.add(alias)

    def fail(error):
        raise error

    try:
        for directory, folders, files in os.walk(scope, onerror=fail):
            parent = Path(directory)
            folders[:] = [name for name in folders if not name.startswith(".")]
            for name in folders:
                check_path(parent / name)
            for name in files:
                file = parent / name
                if file.suffix.casefold() in {".md", ".canvas", ".base"}:
                    inspect(file)
        bookmarks = scope / ".obsidian" / "bookmarks.json"
        if bookmarks.exists():
            inspect(bookmarks)
    except (OSError, ValueError, TypeError):
        return set(candidates)
    return retained


def _prune_legacy_dirs(output, aliases):
    directories = {parent for alias in aliases for parent in alias.parents
                   if len(parent.parts) >= 2 and parent.parts[1].startswith("g-p-")}
    for parent in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        try:
            check_path(output / parent)
            (output / parent).rmdir()
        except (OSError, ValueError):
            pass


def _revision(runtime, vault, hashes, labels):
    data = ["persistent-v2", str(runtime), str(vault), sorted((p.as_posix(), h) for p, h in hashes.items())]
    if labels:
        data.append(labels)
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _publication(runtime, output):
    identity = sha256(str(output).casefold().encode("utf-8")).hexdigest()
    journal = runtime / "presentation" / identity
    check_path(journal)
    return Publication(output, journal)


def verified_home(runtime: Path, vault: Path, output: Path) -> Path | None:
    """Read-only validation under the runtime lock already held by the caller."""
    for path in (runtime, vault, output):
        check_path(path)
    runtime, vault, output = (path.resolve(strict=True) for path in (runtime, vault, output))
    _, hashes = read_view(runtime, vault)
    labels, _ = _project_labels(runtime)
    publication = _publication(runtime, output)
    if publication.pending.exists():
        return None
    current = publication.current()
    if current is None or current["revision"] != _revision(runtime, vault, hashes, labels):
        return None
    publication.verify(current["files"])
    return output / _HOME if _HOME.as_posix() in current["files"] else None


def publish(runtime: Path, vault: Path, output: Path, *, rebuild: bool = False, link_scope: Path | None = None) -> Path:
    for path in (runtime, vault, output):
        if not path.is_absolute():
            raise ValueError("Укажите абсолютные пути")
        check_path(path)
    runtime, vault, output = runtime.resolve(strict=True), vault.resolve(strict=True), output.resolve()
    for left, right in ((runtime, vault), (runtime, output), (vault, output)):
        if left.is_relative_to(right) or right.is_relative_to(left):
            raise ValueError("Runtime, рабочий vault и пользовательский vault должны быть раздельными")
    scope = (link_scope or output).resolve()
    if not output.is_relative_to(scope):
        raise ValueError("Представление вне области проверки ссылок")
    check_path(runtime / "state.lock")
    with locked_state(runtime):
        pending = runtime / "pending.json"
        check_path(pending)
        if pending.exists():
            raise ValueError("Незавершённая транзакция канонической базы")
        view, hashes = read_view(runtime, vault)
        output.mkdir(parents=True, exist_ok=True)
        publication = _publication(runtime, output)
        publication.state.mkdir(parents=True, exist_ok=True)
        publication.recover()
        labels, _ = _project_labels(runtime)
        revision = _revision(runtime, vault, hashes, labels)
        current = publication.current()
        if rebuild and current is not None:
            publication.rebuild_missing_set(current)
            current = None
        renderer = _Pages(runtime, vault, view, labels)
        owned = {output / name for name in current["files"]} if current else set()
        previous_aliases = {alias for alias in renderer.aliases if output / alias in owned}
        retained = _alias_references(scope, output, owned, previous_aliases)
        if current is not None and current["revision"] == revision and retained == previous_aliases:
            publication.verify(current["files"])
        else:
            publication.apply(current, revision, renderer.render(retained))
            _prune_legacy_dirs(output, previous_aliases - retained)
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
