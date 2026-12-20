"""Deterministic labels and note metadata shared by storage and presentation."""

import re
import unicodedata
from typing import TypedDict

PERSONAL = "@personal"
UNCATEGORIZED = "Без категории"


class Topic(TypedDict):
    title: str
    category: str
    placement: str
    filename: str


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def safe_name(value: str, default: str = "Знание") -> str:
    value = unicodedata.normalize("NFC", value)
    value = re.sub(r'[<>:"/\\|?*#\[\]^%]|[\x00-\x1f\x7f]', " ", value)
    value = " ".join(value.split()).strip(" .") or default
    if len(value) > 58:
        head = value[:34].rsplit(" ", 1)[0]
        tail = value[-21:]
        if " " in tail:
            tail = tail.split(" ", 1)[1]
        value = f"{head} … {tail}"
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]", value.split(".")[0], re.I):
        value = f"{default} {value}"
    return value


def reserve_name(value: str, used: set[str], default: str = "Знание") -> str:
    base = safe_name(value, default)
    name, number = base, 2
    while normalized(name) in used:
        name = f"{base} ({number})"
        number += 1
    used.add(normalized(name))
    return name


def topic_fields(topic: object) -> bool:
    return (isinstance(topic, dict) and topic.keys() == {"title", "category", "placement", "filename"}
            and all(isinstance(topic[key], str) and bool(topic[key].strip())
                    and topic[key] == " ".join(topic[key].split())
                    for key in ("title", "category", "filename"))
            and len(topic["title"]) <= 120 and len(topic["category"]) <= 80
            and topic["placement"] in ("assigned", "needs_review")
            and len(topic["filename"]) <= 70
            and re.search(r'[<>:"/\\|?*#\[\]^%]|[\x00-\x1f\x7f]', topic["filename"]) is None
            and not topic["filename"].startswith(".") and not topic["filename"].endswith(".")
            and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9¹²³]",
                                 topic["filename"].split(".")[0], re.I))


_REVIEW_REASON = re.compile(
    r"(?:Предложено обновление|Возможный конфликт|Возможное совпадение|"
    r"Нужно проверить совпадение или изменение): [^\n]+\."
)


def review_text(content: str) -> tuple[str, str]:
    # Older review notes may end with the local matcher's explanation.
    body, separator, tail = content.rpartition("\n\n")
    if separator and body.strip() and _REVIEW_REASON.fullmatch(tail):
        return body, tail
    return content, "Нужно подтвердить принадлежность или соответствие существующему знанию."


def legacy_title(content: str) -> str:
    first = re.split(r"(?<=[.!?])\s+", " ".join(content.split()), maxsplit=1)[0]
    return safe_name(first)
