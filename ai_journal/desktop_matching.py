"""Local candidate retrieval and fail-closed review routing for desktop portions."""
import re
from collections import Counter, defaultdict

from . import agent, catalog
from .validate import ValidationRejection, _project, _target, saved_sources


# Lexical cues identify candidates. The validator and the quoted text establish provenance.
_STOP = set(("the and for with this that from have when into will were "
             "это для при или его она они оно что как так ещё вот уже было быть "
             "проект решения решение теперь нужно необходимо работаем").split())
_ALIASES = {
    "помп": "насос", "перекач": "насос", "лимит": "порог", "огранич": "порог",
    "вывод": "сня", "эксплуатац": "эксплуатац",
}
_CHANGE = re.compile(r"\b(?:раньше|прежн\w*|вместо|отмен\w*|замен\w*|измен\w*|больше не|теперь|"
                     r"previously|instead|replac\w*|revis\w*|no longer|formerly)\b", re.I)


_EXPLICIT_REVISION = re.compile(
    r"\b(?:отмен|замен|исправ|пересмотр|измен)\w*\s+"
    r"(?:(?:прежн\w*|предыдущ\w*|ранее (?:принят\w*|утвержден\w*))\s+)?"
    r"(?:решени|правил|порог|значени|настройк)\w*\b|"
    r"\b(?:прежн\w*|предыдущ\w*)\s+(?:решени|правил|порог|значени|настройк)\w*\s+"
    r"(?:отмен\w*|замен\w*|больше не действ\w*)\b|"
    r"\b(?:replace|supersede|revoke|revise)\w*\s+(?:(?:the|our|previous|old)\s+){0,3}"
    r"(?:decision|rule|setting|value|threshold)\b", re.I)
_TENTATIVE = re.compile(r"\b(?:гипотеза|возможно|предполож\w*|может быть|perhaps|possibly|what if)\b", re.I)
_DECISION = re.compile(r"\b(?:решил\w*|решено|утвержд\w*|принял\w*|согласовал\w*|decid\w*|approv\w*)\b", re.I)


def terms(text):
    words = re.findall(r"[^\W\d_]{3,}", text.casefold().replace("ё", "е"))
    return {next((alias for stem, alias in _ALIASES.items() if word.startswith(stem)), word[:5])
            for word in words if word not in _STOP}


def _grounds(operation, snapshots, *, archived=False):
    content = operation["content"]
    if archived:
        content, _ = catalog.review_text(content)
    identity = operation["kind"], operation["status"], " ".join(content.split())
    # A changed locator, timestamp or subquote of the same message adds no evidence.
    messages = set()
    for ref in operation["source_refs"]:
        msg = snapshots[ref["source_id"]]["messages"][ref["locator"]]
        messages.add((ref["source_id"], msg.get("message_id"), msg["author"], msg["content"]))
    return identity, frozenset(messages)


def resolved_grounds(view, runtime, project, inputs):
    offered = {item["source_id"] for item in inputs}
    resolved = defaultdict(list)
    for key in view.reviewed:
        proposal = view.notes[key][-1]
        if proposal["project"] != project:
            continue
        refs = [ref for ref in proposal["source_refs"] if ref["source_id"] in offered]
        if not refs:
            continue
        relevant = proposal | {"source_refs": refs}
        identity, grounds = _grounds(relevant, saved_sources(runtime, relevant), archived=True)
        resolved[identity].append(grounds)
    return resolved


class KnowledgeIndex:
    def __init__(self, records):
        self.records = {row["knowledge_id"]: row for row in records}
        self.title_length = {}
        self.title_index = defaultdict(set)
        self.body_index = defaultdict(set)
        for key, row in self.records.items():
            if row.get("placement") == "needs_review":
                continue
            title = terms(row.get("title", ""))
            self.title_length[key] = len(title)
            for word in title:
                self.title_index[word].add(key)
            for word in terms(row["content"]):
                self.body_index[word].add(key)

    def candidates(self, query):
        query = terms(query)
        result = []
        titles = Counter(key for word in query for key in self.title_index.get(word, ()))
        bodies = Counter(key for word in query for key in self.body_index.get(word, ()))
        anchors = Counter(key for word in query for key in
                          self.title_index.get(word, set()) | self.body_index.get(word, set()))
        for key, shared in anchors.items():
            title_hits, body_hits = titles[key], bodies[key]
            if shared >= 2:
                title_length = self.title_length[key]
                strong = (title_hits >= 2 and title_hits * 2 >= title_length) or (
                    title_hits == title_length == 1 and body_hits >= 2)
                result.append((key, strong, 3 * title_hits + body_hits))
        return sorted(result, key=lambda match: (-match[1], -match[2], match[0]))

    def relevant(self, query):
        return [self.records[key] for key, strong, _ in self.candidates(query) if strong]

    def competing_creations(self, proposal, candidates):
        """Require topic identity or closely matching claims, not general vocabulary."""
        title = terms(proposal["title"])
        content = terms(proposal["content"])
        rivals = []
        for key, _, _ in candidates:
            old = self.records[key]
            old_title, old_content = terms(old.get("title", "")), terms(old["content"])
            shared_content = len(content & old_content)
            same_title = title == old_title and (len(title) >= 2 or bool(title and shared_content >= 2))
            similar_claim = (len(title & old_title) >= 2 and shared_content >= 4
                             and 5 * shared_content >= 4 * len(content | old_content))
            if same_title or similar_claim:
                rivals.append(key)
        return rivals

    def review(self, proposal, snapshots, offered, blocked=(), *, visible=None, resolved=None):
        """Route uncertain proposals to the existing transactional review placement."""
        authorized = {snap["source_id"]: snap for snap in snapshots}
        seen_targets = set()
        operations = []
        exact = {row["content"]: row for row in self.records.values()}
        for operation, raw in enumerate(proposal["operations"], 1):
            key, action = raw["knowledge_id"], raw["action"]
            projects = set()
            for reference, ref in enumerate(raw["source_refs"], 1):
                try:
                    projects.add(_project(ref, authorized))
                except ValidationRejection as error:
                    error.operation, error.reference = operation, reference
                    raise
            if len(projects) != 1:
                raise ValidationRejection("mixed_project_references", "Mixed projects", operation=operation)
            project, = projects
            author = agent.AUTHOR_BY_STATUS.get(raw["status"])
            if author is not None and not any(ref["author"] == author for ref in raw["source_refs"]):
                raise ValidationRejection("missing_author_evidence", "Missing author evidence", operation=operation)
            evidence = " ".join(ref["quote"] for ref in raw["source_refs"])
            candidates = self.candidates(evidence)
            if action == "create":
                candidates = self.candidates(evidence + " " + raw["title"] + " " + raw["content"])
            strong = {candidate for candidate, proven, _ in candidates if proven}
            change = _CHANGE.search(evidence)
            if key is not None:
                if visible is not None and key not in visible:
                    error = ValidationRejection("knowledge_outside_chat_selection",
                                                "Target outside the selected conversations")
                    error.operation = operation
                    raise error
                try:
                    _target(self.records, key, raw["expected_version"], project)
                except ValidationRejection as error:
                    error.operation = operation
                    raise
                if key in seen_targets:
                    raise ValueError("Repeated target")
                seen_targets.add(key)
            if resolved:
                identity, grounds = _grounds(raw, authorized)
                if any(grounds <= old for old in resolved.get(identity, ())):
                    continue
            if action == "create":
                previous = exact.get(raw["content"])
                if previous and previous["status"] == raw["status"] and previous["kind"] == raw["kind"]:
                    operations.append(self.unchanged(raw, previous))
                    continue
                rivals = self.competing_creations(raw, candidates)
                if raw["placement"] == "needs_review" or (not rivals and not _EXPLICIT_REVISION.search(evidence)
                                                           and not previous):
                    operations.append(raw)
                    continue
            elif (key in offered and strong == {key} and key not in blocked
                  and (action != "revise" or not _TENTATIVE.search(evidence)
                       and (raw["status"] != "user_decision" or change or _DECISION.search(evidence)))
                  and self.records[key].get("placement") != "needs_review"):
                operations.append(raw)
                continue
            elif action == "unchanged" and key in offered and raw["content"] == self.records[key]["content"]:
                operations.append(raw)
                continue

            if key is not None:
                previous = self.records[key]
                target = f"{previous.get('title', 'Запись')} (версия {previous['version']})"
                caption = {"revise": "Предложено обновление", "conflict": "Возможный конфликт",
                           "unchanged": "Возможное совпадение"}[action]
                title = previous.get("title", "Уточнить соответствие")
                category = previous.get("category", "Сопоставление знаний")
            else:
                title, category = raw["title"], raw["category"]
                caption = "Нужно проверить совпадение или изменение"
                relevant = [candidate for candidate in rivals if visible is None or candidate in visible]
                target = ", ".join(self.records[candidate].get("title", "Запись") for candidate in relevant[:3])
                if not target:
                    target = "возможное совпадение с другой записью проекта" if rivals else "цель не определена"
            content = f"{raw['content']}\n\n{caption}: {target}."
            if previous := exact.get(content):
                if previous.get("placement") == "needs_review":
                    operations.append(self.unchanged(raw, previous))
                    continue
            operations.append({**raw, "action": "create", "knowledge_id": None, "expected_version": None,
                               "title": title[:120], "category": category[:80], "content": content,
                               "review_status": "needs_review", "placement": "needs_review"})
        return {**proposal, "operations": operations}

    @staticmethod
    def unchanged(raw, previous):
        return {key: value for key, value in {
            **raw, "action": "unchanged", "knowledge_id": previous["knowledge_id"],
            "expected_version": previous["version"],
        }.items() if key not in {"title", "category", "placement"}}
