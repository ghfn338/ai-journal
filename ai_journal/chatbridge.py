"""Read-only compatibility check for pinned ChatBridge local exports."""
import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import ntpath
from pathlib import Path, PureWindowsPath
import re
import sys

from . import source


PLUGIN = ".obsidian/plugins/ai-chatbridge"
VERSION = "0.58.5"
BUILD_HASHES = {
    VERSION: ("b634e73e49e29437c4514f2262091185e73644ece6857101ac5a880be23e6",),
    "0.65.6": (
        "235c2d6c476263ca5ebed381f75025ed58fc229a80eba690cf85311a938321de",
        "4a5e81a0d27673905d4dc90b8e9caeb6eb62cd71ef1628a131b66b0410c67136",
    ),
    "0.65.9": ("f72663a63f3ab95acabf783b90620ec2463967e6d662fcdc2d0b1f8494ccd867",),
}
PROJECT = re.compile(r"g-p-[0-9a-z]{16,64}", re.ASCII)
CHAT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.ASCII)
ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,100}", re.ASCII)
DIGEST = re.compile(r"[a-f0-9]{64}", re.ASCII)
CURSOR = re.compile(r"[0-9A-Za-z-]{8,64}", re.ASCII)
PAGE_LIMIT = 4 * 1024 * 1024
HISTORY_LIMIT = 8 * 1024 * 1024
READ_BUDGET = 32 * 1024 * 1024
MAX_CANDIDATES = 200
MAX_PAGES = 32


@dataclass(frozen=True)
class ReadLimits:
    page_bytes: int = PAGE_LIMIT
    pages_per_chat: int = MAX_PAGES
    total_bytes: int = READ_BUDGET
    chat_bytes: int = READ_BUDGET


# Pinned ChatBridge permits up to 200 older pages plus the first.
# The byte caps bound a page, one captured chat, and a complete local scan separately.
BATCH_LIMITS = ReadLimits(16 * 1024**2, 201, 256 * 1024**2, 48 * 1024**2)


class PreflightError(ValueError):
    """Message is a fixed diagnostic code, never export data."""

    def __init__(self, code, **details):
        super().__init__(code)
        self.details = details


def require(condition, code):
    if not condition:
        raise PreflightError(code)


def object_field(value, code):
    require(isinstance(value, dict), code)
    return value


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def relative(value, code="unsafe_path"):
    require(isinstance(value, str) and value and not PureWindowsPath(value).anchor, code)
    parts = value.replace("\\", "/").split("/")
    require(all(part not in {"", ".", ".."} and not part.endswith((" ", "."))
                and not ntpath.isreserved(part) and not re.search(r'[<>:"|?*\x00-\x1f]', part)
                for part in parts), code)
    return "/".join(parts)


def file_key(value):
    if isinstance(value, str):
        return ntpath.normpath(value).casefold()
    return None


def reject_constant(value):
    raise ValueError("Non-JSON numeric constant")


def parse_json(raw, code):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=source._unique,
                          parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise PreflightError(code) from None
    return object_field(data, code)


def read_local(root, name, cap, code):
    try:
        path = source._listed(root, relative(name))
        return source._read_bytes(path, root=root, limit=cap)
    except (OSError, ValueError):
        raise PreflightError(code) from None


def export_vault(value):
    try:
        root = source._root(value)
        require(root.is_dir(), "vault_not_found")
        plugin = root / PLUGIN
        source.check_path(plugin)
        require(plugin.is_dir(), "chatbridge_not_installed")
        return root
    except FileNotFoundError:
        raise PreflightError("vault_not_found") from None
    except PreflightError:
        raise
    except (OSError, ValueError, TypeError):
        raise PreflightError("vault_path_unsafe") from None


def choose_history(vault, override):
    if override:
        return override
    directory = vault / PLUGIN / "computers"
    try:
        source.check_path(directory)
        names = []
        for number, entry in enumerate(directory.iterdir()):
            require(number < 256, "computer_history_unavailable")
            if entry.suffix.lower() == ".json" and not entry.name.startswith("_"):
                names.append(entry.name)
                require(len(names) == 1, "multiple_computer_histories")
    except (FileNotFoundError, NotADirectoryError):
        raise PreflightError("computer_history_not_found") from None
    except PreflightError:
        raise
    except (OSError, ValueError):
        raise PreflightError("computer_history_unavailable") from None
    require(bool(names), "computer_history_not_found")
    return names[0]


def shared_settings(vault):
    raw = read_local(vault, f"{PLUGIN}/data.json", 64 * 1024, "chatbridge_settings_unavailable")
    data = parse_json(raw, "chatbridge_settings_invalid")
    require(data.get("storage") == 2 and isinstance(data.get("chatgpt"), list),
            "chatbridge_settings_invalid")
    return data, sha256(raw).hexdigest()


def configured_raw_root(settings, account):
    matches_account = [row["web"] for row in settings["chatgpt"]
                       if isinstance(row, dict) and str(row.get("id")) == account
                       and isinstance(row.get("web"), dict)]
    require(len(matches_account) == 1, "account_path_ambiguous")
    web = matches_account[0]
    enabled = settings.get("rawRootOn")
    require(type(enabled) is bool, "raw_root_undetermined")
    if enabled:
        return relative(settings.get("rawRoot"), "unsafe_configured_raw_root")
    require(not web.get("customProjectFolders"), "raw_root_undetermined")
    return relative(web.get("rawFolder") or web.get("folder"), "raw_root_undetermined")


def approved_raw_root(vault, raw_root):
    root = relative(raw_root, "missing_or_unsafe_raw_root")
    require(not any(part.startswith(".") for part in root.split("/")), "unsafe_raw_root")
    try:
        folder = source._root(str(vault.joinpath(*root.split("/"))))
        require(folder.is_dir(), "raw_root_not_found")
        require(folder.is_relative_to(vault) and folder != vault, "unsafe_raw_root")
    except PreflightError:
        raise
    except (OSError, ValueError):
        raise PreflightError("unsafe_raw_root") from None
    return root


def verify_build(vault, expected_hash=None):
    raw = read_local(vault, f"{PLUGIN}/manifest.json", 16 * 1024, "manifest_unavailable")
    manifest = parse_json(raw, "invalid_manifest")
    require(manifest.get("id") == "ai-chatbridge", "invalid_manifest")
    version = manifest.get("version")
    if not isinstance(version, str) or version not in BUILD_HASHES:
        safe_version = version if isinstance(version, str) and re.fullmatch(r"\d{1,4}(?:\.\d{1,4}){1,3}", version) else None
        raise PreflightError("unsupported_chatbridge_version", detected_version=safe_version,
                             supported_versions=list(BUILD_HASHES))
    code = read_local(vault, f"{PLUGIN}/main.js", PAGE_LIMIT, "build_unavailable")
    approved = BUILD_HASHES[version] if expected_hash is None else (expected_hash,)
    if sha256(code).hexdigest() not in approved:
        raise PreflightError("unsupported_chatbridge_build", detected_version=version,
                             supported_versions=list(BUILD_HASHES))
    return version


def history(vault, computer_file):
    name = relative(computer_file, "invalid_computer_file")
    require("/" not in name and name.lower().endswith(".json") and not name.startswith("_"),
            "invalid_computer_file")
    raw = read_local(vault, f"{PLUGIN}/computers/{name}", HISTORY_LIMIT, "history_unavailable")
    data = parse_json(raw, "invalid_history")
    require(type(data.get("v")) is int and data["v"] == 1
            and isinstance(data.get("computer"), str) and data["computer"] + ".json" == name,
            "unsupported_history")
    return data, sha256(raw).hexdigest()


def inventory_of(web):
    progress = object_field(web.get("chatProgress"), "missing_chat_progress")
    inventories = object_field(web.get("inventories"), "missing_inventory")
    key = progress.get("inventoryKey")
    require(isinstance(key, str) and key, "missing_inventory_key")
    if key.startswith("session:"):
        session = object_field(inventories.get("session"), "inventory_mismatch")
        require(session.get("key") == key, "inventory_mismatch")
        inv = session.get("inventory")
    else:
        inv = object_field(inventories.get("accounts"), "missing_inventory").get(key)
    inv = object_field(inv, "missing_inventory")
    scope = inv.get("scope")
    require(isinstance(scope, str) and progress.get("scope") == scope, "inventory_scope_mismatch")
    try:
        scope_values = json.loads(scope)
    except (ValueError, RecursionError):
        raise PreflightError("invalid_inventory_scope") from None
    require(isinstance(scope_values, list) and len(scope_values) >= 4
            and type(scope_values[0]) is bool and isinstance(scope_values[1], list)
            and all(isinstance(item, str) for item in scope_values[1])
            and isinstance(scope_values[2], str) and isinstance(scope_values[3], list)
            and all(matches(PROJECT, item) for item in scope_values[3]), "invalid_inventory_scope")
    require(type(inv.get("generation")) is int and inv["generation"] >= 0, "invalid_inventory_generation")
    known = object_field(inv.get("known"), "missing_inventory_rows")
    queue = object_field(inv.get("queue"), "missing_inventory_queue")
    return progress, inv["generation"], known, queue, scope_values


def account_views(data):
    accounts = object_field(data.get("accounts"), "invalid_history_accounts")
    return {key.removeprefix("chatgpt:"): value["web"] for key, value in accounts.items()
            if key.startswith("chatgpt:") and matches(ACCOUNT, key.removeprefix("chatgpt:"))
            and isinstance(value, dict) and isinstance(value.get("web"), dict)}


def owned_paths(views):
    """Track collisions from index metadata without opening any raw files."""
    owners, historical = {}, set()
    for account, view in views.items():
        index = object_field(view.get("index", {}), "invalid_chat_index")
        for chat, entry in index.items():
            entry = object_field(entry, "invalid_index_entry")
            versions = entry.get("versions", [])
            require(isinstance(versions, list), "invalid_index_versions")
            older = entry.get("older", [])
            require(isinstance(older, list), "invalid_index_pages")
            for name in (entry.get("json"), *older):
                key = file_key(name)
                if key is not None:
                    owners.setdefault(key, set()).add((account, chat))
            for version in versions:
                record = object_field(version, "invalid_index_versions")
                files = record.get("files", [])
                require(isinstance(files, list), "invalid_index_versions")
                historical.update(key for name in files if (key := file_key(name)) is not None)
    return owners, historical


def project_catalog(data):
    result = []
    for account, web in sorted(account_views(data).items()):
        try:
            _, generation, known, _, scope = inventory_of(web)
        except PreflightError as exc:
            result.append({"account": account, "projects": [], "issue": str(exc)})
            continue
        counts = Counter(row["item"]["gizmo_id"] for row in known.values()
                         if isinstance(row, dict) and row.get("generation") == generation
                         and isinstance(row.get("item"), dict)
                         and matches(PROJECT, row["item"].get("gizmo_id")))
        allowed = set(scope[3]) if scope[1] else set(counts)
        cache = web.get("projectCatalog")
        rows = cache.get("rows") if isinstance(cache, dict) else None
        names = {}
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and matches(PROJECT, row.get("id")):
                    name = row.get("name")
                    if isinstance(name, str) and name.strip() and len(name) <= 160 and name.isprintable():
                        names.setdefault(row["id"], set()).add(name.strip())
        result.append({"account": account, "projects": [
            {"id": project, "inventory_chats": counts[project],
             **({"name": next(iter(names[project]))} if len(names.get(project, ())) == 1 else {})}
            for project in sorted(allowed)]})
    return result


def chat_catalog(data, account, project):
    require(matches(ACCOUNT, account) and matches(PROJECT, project), "invalid_explicit_selection")
    views = account_views(data)
    require(account in views, "unknown_chatgpt_account")
    web = views[account]
    _, generation, known, queue, scope = inventory_of(web)
    if scope[1]:
        require(project in scope[3], "project_outside_inventory_scope")
    index = object_field(web.get("index"), "missing_chat_index")
    pending = object_field(web.get("pendingCaptures", {}), "invalid_pending_captures")
    deleted = object_field(web.get("deletedChats", {}), "invalid_deleted_chats")
    rows = []
    for chat, record in known.items():
        if not (matches(CHAT, chat) and isinstance(record, dict) and type(record.get("generation")) is int
                and record["generation"] == generation and record.get("archived") is not True):
            continue
        item = record.get("item")
        if (not isinstance(item, dict) or item.get("id") != chat or item.get("gizmo_id") != project
                or item.get("is_archived") is True or chat in queue or chat in pending or chat in deleted
                or not isinstance(index.get(chat), dict)):
            continue
        name = item.get("title")
        title = " ".join(name.split())[:120] if isinstance(name, str) and name.isprintable() else ""
        rows.append({"id": chat, "title": title})
    return rows


def explicit_chat_ids(value):
    if value is None:
        return None
    require(isinstance(value, list) and 0 < len(value) <= MAX_CANDIDATES
            and all(matches(CHAT, chat) for chat in value)
            and len(set(value)) == len(value), "invalid_chat_selection")
    return set(value)


def positive_iso(value):
    if not isinstance(value, str):
        return False
    try:
        moment = datetime.fromisoformat(value)
        return moment.tzinfo is not None and moment.timestamp() > 0
    except (ValueError, OSError, OverflowError):
        return False


def finite_number(value):
    return type(value) is int and 0 <= value < 10**13 or type(value) is float and 0 <= value < 10**13


def check_page(raw, *, chat, project, primary, index_time, previous, messages, cursors, captured, version):
    page = parse_json(raw, "invalid_raw_json")
    require((not primary and "conversation_id" not in page) or page.get("conversation_id") == chat,
            "raw_chat_mismatch")
    require((not primary and "gizmo_id" not in page) or page.get("gizmo_id") == project, "raw_project_mismatch")
    require(page.get("is_archived") is not True, "archived_chat")
    if primary:
        require(finite_number(page.get("create_time")) and finite_number(page.get("update_time"))
                and page["create_time"] <= page["update_time"], "invalid_raw_timestamps")
        if version == VERSION:
            require(int(page["update_time"]) == int(datetime.fromisoformat(index_time).timestamp()),
                    "raw_revision_mismatch")
        # In 0.65.x the index revision is taken from the list, not the detail endpoint.
        # The current inventory revision and the pinned SHA-256 bind the raw bytes.
    pagination = object_field(page.get("page_info"), "invalid_pagination")
    require(type(pagination.get("has_previous_page")) is bool and previous, "invalid_pagination")
    follows = pagination["has_previous_page"]
    if follows:
        cursor = pagination.get("start_cursor")
        require(matches(CURSOR, cursor) and cursor not in cursors, "invalid_pagination_cursor")
        cursors.add(cursor)
    require(isinstance(page.get("messages"), list), "invalid_messages")
    for msg in page["messages"]:
        require(isinstance(msg, dict) and isinstance(msg.get("id"), str) and 0 < len(msg["id"]) <= 200
                and isinstance(msg.get("author"), dict) and isinstance(msg["author"].get("role"), str)
                and isinstance(msg.get("content"), dict) and isinstance(msg["content"].get("content_type"), str),
                "invalid_message")
        key = msg["id"]
        try:
            digest = sha256(source._canonical(msg)).hexdigest()
        except (ValueError, RecursionError):
            raise PreflightError("invalid_message") from None
        require(key not in messages or messages[key] == digest, "conflicting_duplicate_message")
        messages[key] = digest
    if captured is not None:
        captured.append(page["messages"])
    return follows


def read_export_page(root, name, budget, page_limit=None, chat_budget=None):
    page_limit = PAGE_LIMIT if page_limit is None else page_limit
    chat_budget = budget if chat_budget is None else chat_budget
    available = min(budget[0], chat_budget[0], page_limit)
    require(budget[0] > 0, "preflight_read_budget")
    require(chat_budget[0] > 0, "preflight_chat_budget")
    try:
        path = source._listed(root, relative(name))
    except (OSError, ValueError):
        raise PreflightError("raw_missing_or_unsafe") from None
    try:
        raw = source._read_bytes(path, root=root, limit=available)
    except source.InputSizeLimitError as exc:
        # The verified descriptor provided the size before any page bytes were read.
        if exc.size > page_limit:
            code = "preflight_page_size_limit"
        elif chat_budget is not budget and exc.size > chat_budget[0]:
            code = "preflight_chat_budget"
        else:
            code = "preflight_read_budget"
        raise PreflightError(code) from None
    except (OSError, ValueError):
        # The read may have started. Reserve its maximum to keep the total bounded.
        budget[0] -= available
        if chat_budget is not budget:
            chat_budget[0] -= available
        raise PreflightError("raw_missing_or_unsafe") from None
    budget[0] -= len(raw)
    if chat_budget is not budget:
        chat_budget[0] -= len(raw)
    return raw


def match_files(vault, raw_root, chat, project, entry, row, owner, claims, budget, captured, version, limits):
    require(positive_iso(row.get("update_time")) and entry.get("updated_at") == row["update_time"],
            "stale_index_entry")
    require(entry.get("archive") is None and entry.get("archiveMove") is None
            and entry.get("archiveObservation") is not True, "archived_chat")
    first = relative(entry.get("json"))
    require(first.lower().endswith(".json"), "invalid_raw_filename")
    older = entry.get("older", [])
    require(isinstance(older, list), "invalid_index_pages")
    require(len(older) < limits.pages_per_chat, "preflight_page_count_limit")
    hashes = entry.get("pageHashes")
    require(isinstance(hashes, list) and len(hashes) == 1 + len(older)
            and all(matches(DIGEST, digest) for digest in hashes), "missing_or_invalid_page_hashes")
    candidates = [first]
    for number, name in enumerate(older, 1):
        actual = relative(name)
        require(actual == f"{first[:-5]} (older {number}).json", "ambiguous_page_path")
        candidates.append(actual)
    approved = [name.removeprefix(raw_root + "/") for name in candidates]
    require(all(path != name for path, name in zip(approved, candidates)), "raw_outside_approved_root")
    owners, historical = claims
    require(all(file_key(name) not in historical for name in candidates), "historical_raw_file")
    require(all(owners.get(file_key(name)) == {owner} for name in candidates), "ambiguous_raw_owner")
    folder = vault.joinpath(*raw_root.split("/"))
    messages, cursors = {}, set()
    previous = True
    chat_budget = [limits.chat_bytes]
    for number, (name, digest) in enumerate(zip(approved, hashes)):
        require(previous, "extra_pagination_page")
        raw = read_export_page(folder, name, budget, limits.page_bytes, chat_budget)
        require(sha256(raw).hexdigest() == digest, "raw_hash_mismatch")
        previous = check_page(raw, chat=chat, project=project, primary=number == 0,
                              index_time=entry["updated_at"], previous=previous,
                              messages=messages, cursors=cursors, captured=captured, version=version)
    require(not previous, "missing_pagination_page")
    return len(candidates), len(messages)


def check_selection(vault, raw_root, data, account, selected, verified, version, limits, on_chat, chats):
    views = account_views(data)
    require(account in views, "unknown_chatgpt_account")
    web = views[account]
    progress, generation, known, queue, scope = inventory_of(web)
    if scope[1]:
        require(selected <= set(scope[3]), "project_outside_inventory_scope")
    index = object_field(web.get("index"), "missing_chat_index")
    claims = owned_paths(views)
    pending = object_field(web.get("pendingCaptures", {}), "invalid_pending_captures")
    deleted = object_field(web.get("deletedChats", {}), "invalid_deleted_chats")
    issues = Counter()
    per_project = {project: {"candidates": 0, "verified": 0} for project in sorted(selected)}
    excluded = Counter()
    budget = [limits.total_bytes]
    verified_pages = verified_messages = candidates = 0
    for chat, value in known.items():
        if chats is not None and chat not in chats:
            excluded["unselected_chat"] += 1
            continue
        record = object_field(value, "invalid_inventory_row")
        require(type(record.get("generation")) is int, "invalid_inventory_generation")
        if record["generation"] != generation:
            excluded["old_generation"] += 1
            continue
        row = object_field(record.get("item"), "invalid_inventory_row")
        project = row.get("gizmo_id")
        if project is None:
            excluded["without_project"] += 1
            continue
        if not matches(PROJECT, project):
            excluded["unknown_project"] += 1
            continue
        if project not in selected:
            excluded["outside_selection"] += 1
            continue
        if record.get("archived") is True or row.get("is_archived") is True:
            excluded["archived"] += 1
            continue
        per_project[project]["candidates"] += 1
        candidates += 1
        try:
            require(candidates <= MAX_CANDIDATES, "too_many_candidates")
            require(matches(CHAT, chat) and row.get("id") == chat,
                    "ambiguous_chat_identity")
            require(chat not in deleted, "chat_marked_deleted")
            require(chat not in pending and chat not in queue, "pending_capture")
            entry = object_field(index.get(chat), "missing_index_entry")
            captured = [] if verified is not None or on_chat is not None else None
            pages, messages = match_files(vault, raw_root, chat, project, entry, row,
                                          (account, chat), claims, budget, captured, version, limits)
            if verified is not None:
                verified[chat] = (project, captured)
            if on_chat is not None:
                on_chat(chat, project, captured)
            per_project[project]["verified"] += 1
            verified_pages += pages
            verified_messages += messages
        except PreflightError as exc:
            issues[str(exc)] += 1
    empty_projects = sum(project["candidates"] == 0 for project in per_project.values())
    if empty_projects:
        issues["project_without_local_candidates"] = empty_projects
    last_runs = data.get("lastRuns")
    last = last_runs.get(f"web:chatgpt:{account}") if isinstance(last_runs, dict) else None
    return {
        "status": "awaiting_manual_acceptance", "real_model_use": "blocked",
        "projects": per_project, "excluded": dict(excluded),
        "verified_pages": verified_pages, "verified_messages": verified_messages,
        "checked_export_bytes": limits.total_bytes - budget[0],
        "issues": dict(issues),
        "local_inventory_counts_match": type(progress.get("saved")) is int
        and type(progress.get("total")) is int and progress["saved"] == progress["total"],
        "last_local_run_reported_ok": isinstance(last, dict) and last.get("outcome") == "ok"
        and type(last.get("leftForLater")) is int and last["leftForLater"] == 0,
        "project_completeness": "unconfirmed", "remote_freshness": "unconfirmed",
    }


def _source_directory(vault, raw_root):
    approved = approved_raw_root(vault, raw_root)
    directory = vault.joinpath(*approved.split("/"))
    generated = vault / "AI Journal"
    require(not (directory.is_relative_to(generated) or generated.is_relative_to(directory)),
            "raw_overlaps_journal")
    return approved


def preflight(vault, computer, *, account=None, raw_root=None, projects=(), expected_hash=None,
              verified=None, limits=None, on_chat=None, chat_ids=None, catalog_scope=None):
    chats = explicit_chat_ids(chat_ids)
    vault = export_vault(str(vault))
    version = verify_build(vault, expected_hash)
    computer = choose_history(vault, computer)
    data, digest = history(vault, computer)
    settings_digest = None
    if account is None:
        accounts = project_catalog(data)
        if not raw_root and accounts:
            try:
                settings, settings_digest = shared_settings(vault)
                for entry in accounts:
                    try:
                        _source_directory(vault, configured_raw_root(settings, entry["account"]))
                    except PreflightError as exc:
                        entry["source_issue"] = str(exc)
            except PreflightError as exc:
                for entry in accounts:
                    entry["source_issue"] = str(exc)
        result = {"status": "catalog_only", "real_model_use": "blocked", "version": version, "accounts": accounts}
        if catalog_scope is not None:
            rows = chat_catalog(data, *catalog_scope)
            require(len(rows) <= 1000
                    and len(json.dumps(rows, ensure_ascii=True, separators=(",", ":"))) <= 400 * 1024,
                    "too_many_catalog_chats")
            result["chats"] = rows
    else:
        require(matches(ACCOUNT, account) and bool(projects) and len(projects) <= 32
                and all(matches(PROJECT, project) for project in projects)
                and len(set(projects)) == len(projects), "invalid_explicit_selection")
        if chats is not None:
            require(len(projects) == 1, "invalid_explicit_selection")
            available = {row["id"] for row in chat_catalog(data, account, projects[0])}
            require(chats <= available, "selected_chat_unavailable")
        if not raw_root:
            settings, settings_digest = shared_settings(vault)
            raw_root = configured_raw_root(settings, account)
        raw_root = _source_directory(vault, raw_root)
        limits = limits or ReadLimits(PAGE_LIMIT, MAX_PAGES, READ_BUDGET, READ_BUDGET)
        result = check_selection(vault, raw_root, data, account, set(projects), verified, version, limits, on_chat, chats)
        result["version"] = version
        result["project_names"] = {entry["id"]: entry["name"]
                                   for item in project_catalog(data) if item["account"] == account
                                   for entry in item["projects"] if entry["id"] in projects and "name" in entry}
    _, current = history(vault, computer)
    require(current == digest, "history_changed_during_check")
    if settings_digest is not None:
        _, current_settings = shared_settings(vault)
        require(current_settings == settings_digest, "chatbridge_settings_changed")
    return result


def main():
    parser = argparse.ArgumentParser(description="Offline ChatBridge export preflight", allow_abbrev=False)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--computer")
    parser.add_argument("--account")
    parser.add_argument("--raw-root")
    parser.add_argument("--project", action="append", default=[])
    args = parser.parse_args()
    try:
        require(args.account is not None or (args.raw_root is None and not args.project), "invalid_explicit_selection")
        report = preflight(args.vault, args.computer, account=args.account, raw_root=args.raw_root,
                           projects=args.project)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        report = {"status": "rejected", "real_model_use": "blocked",
                  "issue": str(exc) if isinstance(exc, PreflightError) else "invalid_or_unsafe_export",
                  **(exc.details if isinstance(exc, PreflightError) else {})}
    print(json.dumps(report, ensure_ascii=True))
    return 1 if report["status"] == "rejected" or report.get("issues") else 0


if __name__ == "__main__":
    sys.exit(main())

