"""Read-only summary for the Obsidian update window."""
import json
from pathlib import Path
import re
import sys

from ai_journal import presentation, source, state, storage
from ai_journal.desktop_real import desktop_layout


def summarize(root, run_ids, host_vault=None):
    if (not isinstance(run_ids, list) or len(run_ids) > 20_000
            or not all(isinstance(run, str) and re.fullmatch(r"[0-9a-f]{32}", run) for run in run_ids)):
        raise ValueError("Invalid run identifiers")
    branch, output, _ = desktop_layout(root, host_vault)
    runtime, canonical = branch / "runtime", branch / "canonical"
    groups = {key: {"count": 0, "titles": []} for key in ("created", "revised", "attention")}
    days = set()
    visible = {key: [] for key in groups}
    with state.locked_state(runtime):
        if (runtime / "pending.json").exists():
            raise ValueError("Pending transaction")
        view, _ = storage.read_view(runtime, canonical)

        def add(group, key):
            title = view.topics.get(key, {}).get("title", "Запись без названия")
            item = groups[group]
            item["count"] += 1
            if title not in item["titles"] and len(item["titles"]) < 6:
                item["titles"].append(title[:120])
            if key not in visible[group] and len(visible[group]) < 6:
                visible[group].append(key)

        for run in dict.fromkeys(run_ids):
            receipt = runtime / "receipts" / (source._digest(run.encode("ascii")) + ".json")
            source.check_path(receipt)
            if not receipt.is_file():
                continue
            record = source._read(receipt, root=runtime)
            state.validate_run(record)
            if record["run_id"] != run or record["status"] != "succeeded":
                raise ValueError("Invalid receipt")
            entry = view.journal.get(run)
            if entry is None:
                continue
            days.add(entry.started_at[:10])
            for event in entry.events:
                if change := presentation._CREATE.fullmatch(event):
                    action, key, _, _ = change.groups()
                    add({"create": "created", "revise": "revised", "Review": "attention"}[action], key)
                elif conflict := presentation._DISPUTE.fullmatch(event):
                    action, conflict_id, key, _ = conflict.groups()
                    if action == "Open conflict" and view.conflicts[conflict_id].status == "open":
                        add("attention", key)
        try:
            published = bool(days and presentation.verified_home(runtime, canonical, output))
            if published:
                labels, _ = presentation._project_labels(runtime)
                renderer = presentation._Pages(runtime, canonical, view, labels)
                for group, keys in visible.items():
                    groups[group]["links"] = [
                        {"title": renderer.topics[key]["title"], "path": renderer.notes[key].as_posix()}
                        for key in keys
                    ]
        except (OSError, ValueError, KeyError, TypeError):
            published = False
    return {"type": "committed_summary", "groups": groups, "days": sorted(days, reverse=True)[:7],
            "published": published}


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.readline(1_048_577)
        if not raw.endswith(b"\n") or len(raw) > 1_048_576:
            raise ValueError("Invalid summary frame")
        request = json.loads(raw)
        if isinstance(request, dict):
            result = summarize(Path(sys.argv[1]), request["run_ids"], request["host_vault"])
        else:
            result = summarize(Path(sys.argv[1]), request)
        print(json.dumps(result, ensure_ascii=True))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        sys.exit(1)
