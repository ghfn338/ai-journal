"""Display metadata for exact fragments in an already prepared Obsidian preview."""
from datetime import datetime, timezone
import json
import sys

from ai_journal import chatbridge, source
from ai_journal.desktop_batches import fragments
from ai_journal.desktop_real import plain_messages


def _date(value):
    try:
        if type(value) in (int, float):
            return datetime.fromtimestamp(value, timezone.utc).isoformat()
        if isinstance(value, str) and len(value) <= 40:
            stamp = datetime.fromisoformat(value)
            if stamp.utcoffset() is not None:
                return stamp.astimezone(timezone.utc).isoformat()
        return ""
    except (ValueError, OSError, OverflowError):
        return ""


def _message_dates(pages):
    dates = {}
    for page in reversed(pages):
        for item in page:
            stamp = _date(item.get("create_time"))
            key = item["id"]
            dates.setdefault(source._digest(key.encode()), stamp)
            content = item["content"]
            if content["content_type"] == "multimodal_text" and isinstance(content.get("parts"), list):
                for number, part in enumerate(content["parts"]):
                    if isinstance(part, str):
                        dates.setdefault(source._digest(f"{key}:text-part:{number}".encode()), stamp)
    return dates


def labels(options):
    ids = options["ids"]
    if (not isinstance(ids, list) or len(ids) > 1000
            or any(not isinstance(pair, list) or len(pair) != 2
                   or not all(chatbridge.matches(chatbridge.DIGEST, value) for value in pair) for pair in ids)):
        raise ValueError("Invalid preview identifiers")
    wanted = dict(ids)
    found = {}
    if not wanted:
        return found
    vault = chatbridge.export_vault(options["vault"])
    chatbridge.verify_build(vault)
    computer = chatbridge.choose_history(vault, options["computer"])
    data, revision = chatbridge.history(vault, computer)
    account = options["account"]
    _, _, known, _, _ = chatbridge.inventory_of(chatbridge.account_views(data)[account])

    def collect(chat, project, pages):
        if len(found) == len(wanted):
            return
        row = known.get(chat, {}).get("item", {})
        if row.get("gizmo_id") != project:
            return
        name = row.get("title")
        title = " ".join(name.split())[:140] if isinstance(name, str) else ""
        legacy_key = source._digest(f"chatbridge:{account}:{chat}".encode())
        dates = _message_dates(pages)
        for message in plain_messages(pages):
            message_id = message["message_id"]
            for number, text in enumerate(fragments(message["content"])):
                key = source._digest(f"chatbridge-fragment-v1:{legacy_key}:{message_id}:{number}".encode())
                source_id = source._digest(key.encode())
                if source_id not in wanted:
                    continue
                entry = {"platform": "chatbridge-local", "project": project,
                         "origin_ref": f"chatbridge-local:{legacy_key}"}
                raw = {"complete": True, "messages": [message | {"content": text}]}
                snapshot = source.normalize_messages(key, entry, raw)
                if source._digest(source._canonical(snapshot)) == wanted[source_id]:
                    found[source_id] = {"group": legacy_key, "title": title, "date": dates.get(message_id, "")}

    report = chatbridge.preflight(vault, computer, account=account, raw_root=options["raw_root"],
                                  projects=[options["project"]], limits=chatbridge.BATCH_LIMITS,
                                  on_chat=collect, chat_ids=options.get("chat_ids"))
    if (report["issues"] or not report["local_inventory_counts_match"] or not report["last_local_run_reported_ok"]
            or chatbridge.history(vault, computer)[1] != revision):
        return {}
    return found


if __name__ == "__main__":
    try:
        line = sys.stdin.buffer.readline(160 * 1024 + 1)
        if not line.endswith(b"\n") or len(line) > 160 * 1024:
            raise ValueError("Invalid preview frame")
        print(json.dumps(labels(json.loads(line)), ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print("{}")
