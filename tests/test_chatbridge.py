from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai_journal import chatbridge, source


PROJECT = "g-p-0123456789abcdef"
OTHER = "g-p-fedcba9876543210"
CHAT = "11111111-1111-4111-8111-111111111111"
TIME = "2026-12-16T18:00:00Z"
EPOCH = datetime.fromisoformat(TIME).timestamp()
BUILD = b"synthetic build marker"
BASE = "Raw export/chat.json"
OLDER = "Raw export/chat (older 1).json"


class ChatBridgeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / "vault"
        self.plugin = self.vault / chatbridge.PLUGIN
        self.history = self.plugin / "computers/Test-machine.json"
        self.preferences = {"storage": 2, "rawRootOn": True, "rawRoot": "Raw export",
                            "chatgpt": [{"id": "trial", "web": {}}]}
        self.write(self.plugin / "data.json", self.preferences)
        self.write(self.plugin / "manifest.json", {"id": "ai-chatbridge", "version": chatbridge.VERSION})
        (self.plugin / "main.js").write_bytes(BUILD)
        scope = json.dumps([False, ["test project"], "recent", [PROJECT, OTHER]])
        self.index = {}
        self.inv = {"scope": scope, "generation": 3, "known": {}, "queue": {}}
        self.web = {"index": self.index, "inventories": {"accounts": {"test-list": self.inv}},
                    "chatProgress": {"scope": scope, "inventoryKey": "test-list", "saved": 1, "total": 1}}
        self.data = {"v": 1, "computer": "Test-machine", "accounts": {"chatgpt:trial": {"web": self.web}},
                     "lastRuns": {"web:chatgpt:trial": {"outcome": "ok", "leftForLater": 0}}}
        self.msg = {"id": "test-message", "author": {"role": "user"},
                    "content": {"content_type": "text", "parts": ["SYNTHETIC PRIVATE MARKER"]}}
        self.primary = {"conversation_id": CHAT, "gizmo_id": PROJECT, "create_time": EPOCH - 10,
                        "update_time": EPOCH, "page_info": {"has_previous_page": False},
                        "messages": [self.msg]}
        self.add_chat(CHAT, PROJECT, BASE)
        self.set_pages()

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    def add_chat(self, chat, project, path, generation=3):
        self.inv["known"][chat] = {
            "generation": generation, "item": {"id": chat, "gizmo_id": project, "update_time": TIME}}
        self.index[chat] = {"json": path, "updated_at": TIME}

    def set_pages(self, older=None):
        self.index[CHAT]["older"] = [OLDER] if older is not None else []
        self.index[CHAT]["pageHashes"] = [self.write(self.vault / BASE, self.primary)]
        if older is not None:
            self.index[CHAT]["pageHashes"].append(self.write(self.vault / OLDER, older))

    def run_check(self, **options):
        self.write(self.history, self.data)
        args = {"account": "trial", "raw_root": "Raw export", "projects": [PROJECT],
                "expected_hash": sha256(BUILD).hexdigest()}
        return chatbridge.preflight(self.vault, "Test-machine.json", **(args | options))

    def expect_issue(self, code):
        report = self.run_check()
        self.assertEqual(report["issues"], {code: 1})
        self.assertEqual(report["projects"][PROJECT]["verified"], 0)
        self.assertEqual(report["real_model_use"], "blocked")

    def test_preview_labels_match_verified_fragments_without_changing_sources(self):
        import io
        from ai_journal import desktop_real
        from obsidian.preview import labels

        self.inv["known"][CHAT]["item"]["title"] = "Synthetic chat title"
        self.msg["create_time"] = EPOCH - 10
        self.set_pages()
        self.write(self.history, self.data)
        app = self.root / "preview-runtime"
        opts = {"vault": str(self.vault), "computer": "", "raw_root": "",
                "account": "trial", "project": PROJECT}
        original = chatbridge.verify_build
        events = []
        with patch.object(chatbridge, "verify_build",
                          side_effect=lambda vault, *_: original(vault, sha256(BUILD).hexdigest())):
            self.assertEqual(desktop_real.execute(app, opts, events.append, io.BytesIO(), preview_one=True), 1)
            plan, = [e for e in events if e["type"] == "batch_plan"]
            snapshot, = json.loads(plan["preview"]["context"])["snapshots"]
            key = snapshot["source_id"]
            overlay = labels(opts | {"ids": [[key, snapshot["snapshot_id"]], ["0" * 64, "1" * 64]]})
            self.assertEqual(set(overlay), {key})
            self.assertEqual(overlay[key]["title"], "Synthetic chat title")
            self.assertEqual(overlay[key]["date"], "2026-12-16T17:59:50+00:00")
            self.assertEqual(labels(opts | {"ids": [[key, "0" * 64]]}), {})
        self.assertEqual(events[-1]["code"], "cancelled")
        self.assertFalse((app / "real-trial/runtime/state.json").exists())

    def test_chat_scope_controls_reads_model_context_and_checkpoint(self):
        import io
        from ai_journal import desktop_real, state, storage

        b, c, d, e, foreign = [f"{n}" * 8 + "-" + f"{n}" * 4 + "-" + f"{n}" * 4
                               + "-" + f"{n}" * 4 + "-" + f"{n}" * 12 for n in "2345a"]
        contents = {
            CHAT: "Термический предел насоса выбран 65 градусов.",
            b: "Термический предел насоса утверждён. HIDDEN_B.",
            c: "Протокол упаковки использует картон.",
            d: "Рабочие столы изготавливаются из сосны.",
            e: "Часы выставки с девяти до семнадцати.",
            foreign: "FOREIGN_PROJECT_MARKER",
        }
        leaves = {}
        for index, (chat, text) in enumerate(contents.items()):
            project = OTHER if chat == foreign else PROJECT
            name = f"Raw export/selection-{index}.json"
            self.add_chat(chat, project, name)
            self.inv["known"][chat]["item"]["title"] = f"Conversation {index}"
            page = dict(self.primary, conversation_id=chat, gizmo_id=project)
            page["messages"] = [{**self.msg, "content": {"content_type": "text", "parts": [text]}}]
            self.index[chat]["pageHashes"] = [self.write(self.vault / name, page)]
            leaves[chat] = Path(name).name
        self.web["chatProgress"].update(saved=len(contents), total=len(contents))
        self.write(self.history, self.data)
        with patch.object(source, "_read_bytes", wraps=source._read_bytes) as read:
            catalog = self.run_check(account=None, catalog_scope=("trial", PROJECT))
            self.assertEqual({row["id"] for row in catalog["chats"]}, set(contents) - {foreign})
            self.assertEqual(catalog["chats"][0]["title"], "Conversation 0")
            self.assertFalse(any(call.kwargs["root"].name == "Raw export" for call in read.call_args_list))
            read.reset_mock()
            report = self.run_check(chat_ids=[CHAT])
            self.assertFalse(report["issues"])
            self.assertEqual({call.args[0].name for call in read.call_args_list
                              if call.kwargs["root"].name == "Raw export"}, {leaves[CHAT]})
        for scope, error in (([], "invalid_chat_selection"), ([CHAT, CHAT], "invalid_chat_selection"),
                             ([CHAT, foreign], "selected_chat_unavailable")):
            with self.subTest(scope=scope):
                with self.assertRaisesRegex(chatbridge.PreflightError, error):
                    self.run_check(chat_ids=scope)

        app = self.root / "app"
        opts = {"vault": str(self.vault), "computer": "", "raw_root": "", "account": "trial", "project": PROJECT}
        refs = {}
        original = chatbridge.verify_build

        def execute(scope, expected, *, wrong_ref=None, wrong_target=None):
            events, sent = [], []
            pipe = io.BytesIO()
            def emit(event):
                events.append(event)
                pos = pipe.tell()
                if event["type"] in {"batch_plan", "batch_ready"}:
                    pipe.write(b'{"continue":true}\n')
                if event["type"] == "propose":
                    context = json.loads(event["context"])
                    self.assertNotIn(contents[foreign], event["context"])
                    if b not in (scope or []) and scope is not None:
                        self.assertNotIn("HIDDEN_B", event["context"])
                    snapshot, = context["snapshots"]
                    message, = snapshot["messages"]
                    text = message["content"]
                    chat, = [key for key, value in contents.items() if value == text]
                    sent.append(chat)
                    ref = {**{k: snapshot[k] for k in ("source_id", "snapshot_id")},
                           **{k: message[k] for k in ("locator", "author")}, "quote": text}
                    refs[chat] = ref
                    proposal = {"kind": "decision", "status": "user_decision", "review_status": "unreviewed",
                                "content": text, "source_refs": [ref if wrong_ref is None else wrong_ref]}
                    if wrong_target:
                        proposal.update(action="revise", knowledge_id=wrong_target, expected_version=1)
                    else:
                        proposal.update(action="create", knowledge_id=None, expected_version=None, placement="assigned",
                                        title=f"Tема {leaves[chat]}", category="Испытания")
                    answer = {"operations": [proposal], "summary": ""}
                    pipe.write((json.dumps({"text": json.dumps(answer)}) + "\n").encode())
                pipe.seek(pos)
            with patch.object(chatbridge, "verify_build",
                              side_effect=lambda vault, *_: original(vault, sha256(BUILD).hexdigest())):
                code = desktop_real.execute(app, opts | {"chat_ids": scope}, emit, pipe, series=True)
            self.assertEqual(sent, expected)
            return code, events

        self.assertEqual(execute([b], [b])[0], 0)
        runtime = app / "real-trial/runtime"
        canonical = app / "real-trial/canonical"
        checkpoint = state.read_state(runtime)
        before, _ = storage.read_view(runtime, canonical)
        hidden_key, = before.notes
        for invalid in ({"wrong_ref": refs[b]}, {"wrong_target": hidden_key}):
            code, events = execute([CHAT], [CHAT], **invalid)
            self.assertEqual(code, 1)
            self.assertEqual(events[-1]["validation"]["reason"],
                             "source_not_offered" if "wrong_ref" in invalid else "knowledge_outside_chat_selection")
            self.assertEqual(state.read_state(runtime), checkpoint)
            self.assertEqual(storage.read_view(runtime, canonical)[0], before)
        self.assertEqual(execute([CHAT], [CHAT])[0], 0)
        self.assertEqual(execute([c, d], [c, d])[0], 0)
        self.assertEqual(execute(None, [e])[0], 0)
        final = state.read_state(runtime)
        self.assertEqual(set(final["source_fingerprints"]), {refs[chat]["source_id"] for chat in set(contents) - {foreign}})
        current, _ = storage.read_view(runtime, canonical)
        self.assertEqual(current.notes[hidden_key], before.notes[hidden_key])
        self.assertEqual(len(current.notes), 5)
        self.assertEqual(execute(None, [])[0], 0)
        self.assertEqual(state.read_state(runtime), final)

    def test_shared_vault_keeps_export_and_user_files_separate(self):
        import io
        from ai_journal import desktop_real, state
        from obsidian.summary import summarize

        self.write(self.history, self.data)
        app = self.root / "app"
        app.mkdir()
        output = self.vault / "AI Journal"
        output.mkdir()
        (self.vault / "AI Journal.md").write_bytes(b"user home")
        (output / "my page.md").write_bytes(b"user page")
        self.write(output / "untrusted.json", {"message": "MUST_NOT_REENTER"})
        before = {path: path.read_bytes() for path in (self.plugin / "data.json", self.history,
                   self.vault / BASE, self.vault / "AI Journal.md", output / "my page.md", output / "untrusted.json")}
        original = chatbridge.verify_build
        selected = {"vault": str(self.vault), "computer": "", "raw_root": "", "account": "trial",
                    "project": PROJECT, "host_vault": str(self.vault)}

        def execute(options, *, catalog=False, reject_model=False):
            events = []
            inbound = io.BytesIO()

            def emit(event):
                events.append(event)
                position = inbound.tell()
                if event["type"] in {"batch_plan", "batch_ready"}:
                    inbound.write(b'{"continue":true}\n')
                elif event["type"] == "propose":
                    self.assertFalse(reject_model)
                    snap, = json.loads(event["context"])["snapshots"]
                    msg, = snap["messages"]
                    self.assertNotIn("MUST_NOT_REENTER", event["context"])
                    proposal = {"action": "create", "knowledge_id": None, "expected_version": None,
                                "kind": "decision", "status": "user_decision", "review_status": "unreviewed",
                                "content": msg["content"], "title": "Test knowledge", "category": "Tests",
                                "placement": "assigned", "source_refs": [{
                                    "source_id": snap["source_id"], "snapshot_id": snap["snapshot_id"],
                                    "locator": msg["locator"], "author": msg["author"], "quote": msg["content"]}]}
                    answer = json.dumps({"operations": [proposal], "summary": ""})
                    inbound.write((json.dumps({"text": answer}) + "\n").encode())
                inbound.seek(position)

            with patch.object(chatbridge, "verify_build",
                              side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
                result = desktop_real.execute(app, options, emit, inbound, catalog=catalog, series=not catalog)
            return result, events

        code, events = execute(selected, catalog=True)
        self.assertEqual(code, 0)
        account, = events[-1]["accounts"]
        self.assertEqual(account["projects"][0]["id"], PROJECT)
        self.assertFalse((app / "vaults").exists())
        code, events = execute(selected)
        self.assertEqual(code, 0)
        self.assertEqual(Path(events[-1]["home"]), output / "AI Journal.md")
        branch, _, _ = desktop_real.desktop_layout(app, str(self.vault))
        runtime = branch / "runtime"
        checkpoint = state.read_state(runtime)
        self.assertEqual(len(checkpoint["source_fingerprints"]), 1)
        record = desktop_real.inspect_run(app, checkpoint["last_committed_run_id"], str(self.vault))
        self.assertTrue(record["published"])
        summary = summarize(app, [checkpoint["last_committed_run_id"]], str(self.vault))
        self.assertEqual(summary["groups"]["created"]["count"], 1)
        link, = summary["groups"]["created"]["links"]
        self.assertEqual(link["title"], "Test knowledge")
        self.assertTrue((output / link["path"]).is_file())
        self.assertFalse((app / "real-trial").exists())
        self.assertEqual(execute(selected, reject_model=True)[1][-1]["changed"], False)
        self.assertEqual(state.read_state(runtime), checkpoint)
        self.assertTrue(all(path.read_bytes() == content for path, content in before.items()))
        with self.assertRaisesRegex(chatbridge.PreflightError, "raw_overlaps_journal"):
            execute(selected | {"raw_root": "AI Journal"}, reject_model=True)
        with self.assertRaisesRegex(chatbridge.PreflightError, "export_overlaps_trial"):
            execute(selected | {"vault": str(output)}, reject_model=True)
        self.assertEqual(state.read_state(runtime), checkpoint)

        external_host = self.root / "external-target"
        (external_host / ".obsidian").mkdir(parents=True)
        code, events = execute(selected | {"host_vault": str(external_host)})
        self.assertEqual(code, 0)
        self.assertEqual(Path(events[-1]["home"]), external_host / "AI Journal/AI Journal.md")
        alternate, _, _ = desktop_real.desktop_layout(app, str(external_host))
        self.assertNotEqual(alternate, branch)
        self.assertEqual(state.read_state(runtime), checkpoint)

        generated_home = output / "AI Journal.md"
        generated_home.write_bytes(b"user-edited generated page")
        code, events = execute(selected, reject_model=True)
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["code"], "publication_failed")
        self.assertEqual(generated_home.read_bytes(), b"user-edited generated page")
        self.assertEqual(state.read_state(runtime), checkpoint)

    def test_selected_current_pages_only_and_no_export_content_in_report(self):
        self.primary["page_info"] = {"has_previous_page": True, "start_cursor": "cursor-001"}
        self.set_pages({"messages": [self.msg], "page_info": {"has_previous_page": False}})
        self.add_chat("2" * 36, OTHER, "Raw export/unapproved.json")
        self.add_chat("3" * 36, None, "Raw export/no-project.json")
        self.add_chat("4" * 36, PROJECT, "Raw export/old.json", generation=2)
        self.index["index-only"] = {"json": "Raw export/index-only.json"}
        self.write(self.vault / "Raw export/unindexed.json", self.primary)
        with patch.object(source, "_read_bytes", wraps=source._read_bytes) as read:
            report = self.run_check()
        raw_reads = {call.args[0].name for call in read.call_args_list
                     if call.kwargs["root"].name == "Raw export"}
        self.assertEqual(raw_reads, {"chat.json", "chat (older 1).json"})
        self.assertEqual(report["issues"], {})
        self.assertEqual(report["projects"][PROJECT], {"verified": 1, "candidates": 1})
        self.assertEqual(report["excluded"], {"outside_selection": 1, "without_project": 1, "old_generation": 1})
        self.assertEqual((report["verified_pages"], report["verified_messages"]), (2, 1))
        self.assertTrue(report["last_local_run_reported_ok"])
        self.assertTrue(report["local_inventory_counts_match"])
        self.assertEqual(report["project_completeness"], "unconfirmed")
        self.assertEqual(report["remote_freshness"], "unconfirmed")
        self.assertNotIn("SYNTHETIC PRIVATE MARKER", json.dumps(report))

    def test_catalog_uses_metadata_only_and_session_inventory(self):
        self.web["inventories"] = {"session": {"key": "session:synthetic", "inventory": self.inv}}
        self.web["chatProgress"]["inventoryKey"] = "session:synthetic"
        with patch.object(source, "_read_bytes", wraps=source._read_bytes) as read:
            report = self.run_check(account=None, raw_root=None, projects=[])
        self.assertEqual([call.args[0].name for call in read.call_args_list],
                         ["manifest.json", "main.js", "Test-machine.json", "data.json", "Test-machine.json", "data.json"])
        self.assertEqual(report["accounts"], [{"account": "trial", "projects": [
            {"id": PROJECT, "inventory_chats": 1}, {"id": OTHER, "inventory_chats": 0}]}])

    def test_explicit_selection_and_inventory_scope(self):
        with self.assertRaisesRegex(chatbridge.PreflightError, "invalid_explicit_selection"):
            self.run_check(projects=[])
        with self.assertRaisesRegex(chatbridge.PreflightError, "project_outside_inventory_scope"):
            self.run_check(projects=["g-p-9999999999999999"])
        with self.assertRaisesRegex(chatbridge.PreflightError, "unsupported_chatbridge_build"):
            self.run_check(expected_hash="0" * 64)

    def test_raw_id_project_and_revision_must_match(self):
        for field, value, issue in (
            ("conversation_id", "22222222-2222-4222-8222-222222222222", "raw_chat_mismatch"),
            ("gizmo_id", OTHER, "raw_project_mismatch"),
            ("update_time", EPOCH - 2, "raw_revision_mismatch"),
        ):
            with self.subTest(field=field):
                current = self.primary[field]
                self.primary[field] = value
                self.set_pages()
                self.expect_issue(issue)
                self.primary[field] = current

    def test_stale_or_pending_export_is_rejected(self):
        self.index[CHAT]["updated_at"] = "2026-12-15T18:00:00Z"
        self.expect_issue("stale_index_entry")
        self.index[CHAT]["updated_at"] = TIME
        self.inv["queue"][CHAT] = self.inv["known"][CHAT]["item"]
        self.expect_issue("pending_capture")

    def test_rejects_outside_root_and_historical_or_ambiguous_file(self):
        self.index[CHAT]["json"] = "Raw export/../other.json"
        self.expect_issue("unsafe_path")
        self.index[CHAT]["json"] = "Different/chat.json"
        self.expect_issue("raw_outside_approved_root")
        self.index[CHAT]["json"] = BASE
        self.index[CHAT]["versions"] = [{"files": ["RAW export/CHAT.json"]}]
        self.expect_issue("historical_raw_file")
        del self.index[CHAT]["versions"]
        self.data["accounts"]["chatgpt:another"] = {"web": {"index": {"other": {"json": BASE}}}}
        self.expect_issue("ambiguous_raw_owner")

    def test_rejects_corruption_and_missing_page(self):
        (self.vault / BASE).write_bytes(b"corrupt")
        self.expect_issue("raw_hash_mismatch")
        self.index[CHAT]["pageHashes"] = [sha256(b"corrupt").hexdigest()]
        self.expect_issue("invalid_raw_json")
        self.primary["page_info"] = {"has_previous_page": True, "start_cursor": "cursor-001"}
        self.set_pages()
        self.expect_issue("missing_pagination_page")
        self.set_pages({"messages": [], "page_info": self.primary["page_info"]})
        self.expect_issue("invalid_pagination_cursor")

    def test_message_id_collision_rejected(self):
        self.primary["page_info"] = {"has_previous_page": True, "start_cursor": "cursor-001"}
        self.set_pages({"messages": [self.msg | {"author": {"role": "assistant"}}],
                        "page_info": {"has_previous_page": False}})
        self.expect_issue("conflicting_duplicate_message")

    def test_rejects_hard_link_before_read(self):
        original = self.vault / BASE
        external = self.root / "external.json"
        original.replace(external)
        os.link(external, original)
        self.expect_issue("raw_missing_or_unsafe")

    @unittest.skipUnless(os.name == "nt", "Windows junction test")
    def test_native_junction_cannot_reach_external_files(self):
        external = self.root / "external"
        external.mkdir()
        (self.vault / BASE).replace(external / "chat.json")
        junction = self.vault / "Raw export" / "junction"
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(external)],
                                capture_output=True)
        if result.returncode:
            self.skipTest("Windows could not create a synthetic junction")
        try:
            self.index[CHAT]["json"] = "Raw export/junction/chat.json"
            self.expect_issue("raw_missing_or_unsafe")
        finally:
            junction.rmdir()

    def test_export_metadata_change_invalidates_entire_check(self):
        real = chatbridge.history

        def changing_history(*args):
            data, digest = real(*args)
            self.write(self.history, data | {"savedAt": "changed"})
            return data, digest

        with patch.object(chatbridge, "history", side_effect=changing_history):
            with self.assertRaisesRegex(chatbridge.PreflightError, "history_changed_during_check"):
                self.run_check()

    def test_bounded_page_read(self):
        with patch.object(chatbridge, "PAGE_LIMIT", 40):
            self.expect_issue("preflight_page_size_limit")





    def test_index_page_shape_and_page_count_limit_have_different_errors(self):
        self.primary["page_info"] = {"has_previous_page": True, "start_cursor": "cursor-001"}
        self.set_pages({"messages": [], "page_info": {"has_previous_page": False}})
        with patch.object(chatbridge, "MAX_PAGES", 1):
            self.expect_issue("preflight_page_count_limit")
        self.index[CHAT]["older"] = {}
        with self.assertRaisesRegex(chatbridge.PreflightError, "invalid_index_pages"):
            self.run_check()

    def test_remaining_budget_does_not_turn_into_a_file_error_or_discard_the_remainder(self):
        first_size = (self.vault / BASE).stat().st_size
        folder = self.vault / "Raw export"
        side = folder / "small.json"
        side.write_bytes(b"{}")
        budget = [first_size - 1]
        with self.assertRaisesRegex(chatbridge.PreflightError, "preflight_read_budget"):
            chatbridge.read_export_page(folder, "chat.json", budget)
        self.assertEqual(budget, [first_size - 1])
        self.assertEqual(chatbridge.read_export_page(folder, "small.json", budget), b"{}")
        self.assertEqual(budget, [first_size - 3])
        with self.assertRaisesRegex(chatbridge.PreflightError, "raw_missing_or_unsafe"):
            chatbridge.read_export_page(folder, "missing.json", budget)
        self.assertEqual(budget, [first_size - 3])

    def test_0656_separates_list_and_raw_revision_but_keeps_integrity_checks(self):
        self.write(self.plugin / "manifest.json", {"id": "ai-chatbridge", "version": "0.65.6"})
        self.primary["update_time"] = EPOCH - 2.95
        self.set_pages()
        self.assertEqual(self.run_check()["issues"], {})
        self.primary["update_time"] = EPOCH + 8.481
        self.set_pages()
        self.assertEqual(self.run_check()["issues"], {})
        self.index[CHAT]["updated_at"] = "2026-12-17T18:00:00Z"
        self.expect_issue("stale_index_entry")
        self.index[CHAT]["updated_at"] = TIME
        self.primary["gizmo_id"] = OTHER
        self.set_pages()
        self.expect_issue("raw_project_mismatch")
        self.primary["gizmo_id"] = PROJECT
        self.primary["update_time"] = self.primary["create_time"] - 1
        self.set_pages()
        self.expect_issue("invalid_raw_timestamps")
        (self.vault / BASE).write_bytes(b"{}")
        self.expect_issue("raw_hash_mismatch")


    def test_version_0656_auto_selects_one_history_and_configured_root(self):
        self.write(self.plugin / "manifest.json", {"id": "ai-chatbridge", "version": "0.65.6"})
        self.data["device"] = "synthetic-device"
        self.index[CHAT]["quick"] = {"synthetic": True}
        self.web["deletedChats"] = {}
        self.write(self.history, self.data)
        args = {"account": "trial", "projects": [PROJECT], "expected_hash": sha256(BUILD).hexdigest()}
        report = chatbridge.preflight(self.vault, None, **args)
        self.assertEqual(report["version"], "0.65.6")
        self.assertEqual(report["issues"], {})
        self.assertEqual(report["projects"][PROJECT]["verified"], 1)
        self.web["deletedChats"][CHAT] = TIME
        self.write(self.history, self.data)
        self.assertEqual(chatbridge.preflight(self.vault, None, **args)["issues"], {"chat_marked_deleted": 1})

    def test_auto_refuses_ambiguous_history_and_root_but_accepts_manual_override(self):
        self.write(self.history, self.data)
        args = {"account": "trial", "projects": [PROJECT], "expected_hash": sha256(BUILD).hexdigest()}
        other = self.history.with_name("Other-machine.json")
        self.write(other, self.data | {"computer": "Other-machine"})
        with self.assertRaisesRegex(chatbridge.PreflightError, "multiple_computer_histories"):
            chatbridge.preflight(self.vault, None, **args)
        self.preferences["rawRootOn"] = False
        self.preferences["chatgpt"][0]["web"] = {"folder": "Raw export", "customProjectFolders": True}
        self.write(self.plugin / "data.json", self.preferences)
        with self.assertRaisesRegex(chatbridge.PreflightError, "raw_root_undetermined"):
            chatbridge.preflight(self.vault, self.history.name, **args)
        report = chatbridge.preflight(self.vault, self.history.name, raw_root="Raw export", **args)
        self.assertEqual(report["issues"], {})
        self.preferences["chatgpt"][0]["web"]["customProjectFolders"] = False
        self.write(self.plugin / "data.json", self.preferences)
        self.assertEqual(chatbridge.preflight(self.vault, self.history.name, **args)["issues"], {})

    def test_unknown_version_and_wrong_vault_have_distinct_diagnostics(self):
        self.write(self.plugin / "manifest.json", {"id": "ai-chatbridge", "version": "0.99.1"})
        with self.assertRaisesRegex(chatbridge.PreflightError, "unsupported_chatbridge_version") as error:
            self.run_check()
        self.assertEqual(error.exception.details["detected_version"], "0.99.1")
        self.assertIn("0.65.6", error.exception.details["supported_versions"])
        self.write(self.plugin / "manifest.json", {"id": "ai-chatbridge", "version": "0.65.6"})
        with self.assertRaisesRegex(chatbridge.PreflightError, "unsupported_chatbridge_build") as error:
            self.run_check(expected_hash=None)
        self.assertEqual(error.exception.details["detected_version"], "0.65.6")
        self.assertIn("0.65.9", error.exception.details["supported_versions"])
        self.write(self.plugin / "manifest.json", {"id": "ai-chatbridge", "version": "0.65.9"})
        with self.assertRaisesRegex(chatbridge.PreflightError, "unsupported_chatbridge_build") as error:
            self.run_check(expected_hash=None)
        self.assertEqual(error.exception.details["detected_version"], "0.65.9")
        with self.assertRaisesRegex(chatbridge.PreflightError, "chatbridge_not_installed"):
            chatbridge.preflight(self.root, None)
        with self.assertRaisesRegex(chatbridge.PreflightError, "vault_not_found"):
            chatbridge.preflight(self.root / "missing", None)


class TrialTests(unittest.TestCase):
    setUp = ChatBridgeTests.setUp
    write = ChatBridgeTests.write
    add_chat = ChatBridgeTests.add_chat
    set_pages = ChatBridgeTests.set_pages

    def test_pilot_uses_only_checked_text_confirms_and_skips_unchanged(self):
        import io
        from ai_journal import desktop_real, state, storage

        self.web["projectCatalog"] = {"rows": [{"id": PROJECT, "name": "Synthetic project"}]}
        self.add_chat("22222222-2222-4222-8222-222222222222", OTHER, "Raw export/unapproved.json")
        self.primary["messages"] = [
            self.msg, {"id": "internal-system", "author": {"role": "system"},
                       "content": {"content_type": "text", "parts": ["EXCLUDED_SYSTEM_TEXT"]}},
        ]
        self.set_pages()
        self.write(self.history, self.data)
        trial = self.root / "pilot"
        options = {"vault": str(self.vault), "computer": "Test-machine.json", "raw_root": "Raw export",
                   "account": "trial", "project": PROJECT}

        def run(approve=False, catalog=False):
            inbox = io.BytesIO()
            events = []

            def emit(event):
                events.append(event)
                if event["type"] == "batch_plan":
                    self.assertEqual(event["changed_chats"], 1)
                    self.assertEqual(event["verified_chats"], 1)
                    self.assertGreater(event["export_bytes"], 0)
                    inbox.write(b'{"continue":true}\n' if approve else b'{"continue":false}\n')
                    inbox.seek(0)
                if event["type"] != "propose":
                    return
                self.assertNotIn("EXCLUDED_SYSTEM_TEXT", event["context"])
                self.assertNotIn("unapproved", event["context"])
                snapshot, = json.loads(event["context"])["snapshots"]
                message, = snapshot["messages"]
                operation = {
                    "action": "create", "knowledge_id": None, "expected_version": None,
                    "kind": "decision", "status": "user_decision", "review_status": "unreviewed",
                    "content": message["content"], "title": "Trial decision", "category": "Tests",
                    "placement": "assigned", "source_refs": [{
                        "source_id": snapshot["source_id"], "snapshot_id": snapshot["snapshot_id"],
                        "author": message["author"], "locator": message["locator"], "quote": message["content"],
                    }],
                }
                answer = {"text": json.dumps({"operations": [operation], "summary": ""})} if approve else {}
                position = inbox.tell()
                inbox.write((json.dumps(answer) + "\n").encode())
                inbox.seek(position)

            original = chatbridge.verify_build
            with patch.object(chatbridge, 'verify_build',
                              side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
                status = desktop_real.execute(trial, options, emit, inbox, catalog=catalog)
            return status, events

        _, events = run(catalog=True)
        self.assertEqual(events[0]["accounts"][0]["projects"][0]["name"], "Synthetic project")
        branch = trial / "real-trial"
        runtime = branch / "runtime"
        self.assertFalse(branch.exists())
        status, _ = run()
        self.assertEqual(status, 1)
        self.assertFalse((runtime / "state.json").exists())
        self.assertEqual(list((branch / "canonical").rglob("*.md")), [])
        self.assertEqual(run(approve=True)[0], 0)
        before = state.read_state(runtime)
        self.assertEqual(len(before["source_fingerprints"]), 1)
        view, _ = storage.read_view(runtime, branch / "canonical")
        result, = view.notes.values()
        self.assertEqual(result[-1]["source_refs"][0]["quote"], "SYNTHETIC PRIVATE MARKER")
        self.assertTrue((branch / "AI Journal Vault" / "AI Journal.md").exists())
        status, events = run(approve=True)
        self.assertEqual(status, 0)
        self.assertFalse(any(e["type"] == "propose" for e in events))
        self.assertEqual(state.read_state(runtime), before)

        replacement = "33333333-3333-4333-8333-333333333333"
        self.inv["known"][CHAT]["item"]["gizmo_id"] = OTHER
        path = "Raw export/replacement.json"
        self.add_chat(replacement, PROJECT, path)
        digest = self.write(self.vault / path, self.primary | {"conversation_id": replacement})
        self.index[replacement]["pageHashes"] = [digest]
        self.write(self.history, self.data)
        status, events = run(approve=True)
        self.assertEqual(status, 1)
        self.assertEqual(events[-1]["issues"], {"previous_source_outside_selection": 1})
        self.assertFalse(any(e["type"] == "propose" for e in events))
        self.assertEqual(state.read_state(runtime), before)

    def test_pilot_rejects_unreviewable_visible_attachments(self):
        from ai_journal.desktop_real import plain_messages

        with self.assertRaisesRegex(chatbridge.PreflightError, "unsupported_visible_message"):
            plain_messages([[{"id": "m", "author": {"role": "user"},
                              "content": {"content_type": "multimodal_text", "parts": [{"file": "never-read"}]}}]])



    def test_round_failure_resumes_without_reprocessing_committed_fragments(self):
        import io
        from ai_journal import desktop_real, state

        for n in range(2, 4):
            chat = f"{n * 11111111}-1111-4111-8111-111111111111"
            path = f"Raw export/chat-{n}.json"
            self.add_chat(chat, PROJECT, path)
            body = self.primary | {"conversation_id": chat, "messages": [self.msg | {
                "id": f"source-{n}", "content": {"content_type": "text", "parts": [f"Trial decision {n}"]},
            }]}
            self.index[chat]["pageHashes"] = [self.write(self.vault / path, body)]
        self.web["chatProgress"].update({"total": 3, "saved": 3})
        self.write(self.history, self.data)
        root = self.root / "batched"
        options = {"vault": str(self.vault), "computer": "Test-machine.json", "raw_root": "Raw export",
                   "account": "trial", "project": PROJECT}
        original = chatbridge.verify_build

        def run(fail_at=None):
            inbox = io.BytesIO()
            events, offered = [], []

            def reply(line):
                here = inbox.tell()
                inbox.write(line)
                inbox.seek(here)

            def emit(event):
                events.append(event)
                if event["type"] == "batch_plan":
                    reply(b'{"continue":true}\n')
                if event["type"] == "batch_ready":
                    reply(b'{"continue":true}\n')
                if event["type"] == "propose":
                    context = json.loads(event["context"])
                    snapshot, = context["snapshots"]
                    offered.append(snapshot["source_id"])
                    if snapshot["messages"][0]["content"] == "SYNTHETIC PRIVATE MARKER":
                        message = snapshot["messages"][0]
                        operation = {"action": "create", "knowledge_id": None, "expected_version": None,
                                     "kind": "decision", "status": "user_decision", "review_status": "unreviewed",
                                     "content": message["content"], "title": "Trial decision", "category": "Tests",
                                     "placement": "assigned", "source_refs": [{"source_id": snapshot["source_id"],
                                         "snapshot_id": snapshot["snapshot_id"], "author": "user",
                                         "locator": message["locator"], "quote": message["content"]}]}
                        answer = {"operations": [operation], "summary": ""}
                    else:
                        knowledge, = context["knowledge"]
                        self.assertEqual(knowledge["content"], "SYNTHETIC PRIVATE MARKER")
                        answer = {"operations": [], "summary": ""}
                    if len(offered) == fail_at:
                        self.before_sse_failure = (root / "real-trial" / "runtime" / "state.json").read_bytes()
                        reply((json.dumps({"transport_failure": {"kind": "sdk_transport_error",
                            "stage": "sse_stream", "elapsed_ms": 8000, "events": 2, "sse_bytes": 400,
                            "event_types": ["response.created", "response.in_progress"],
                            "network_code": "UND_ERR_SOCKET", "terminal_event": None, "http_status": 200,
                            "raw": "SYNTHETIC_SECRET"}}) + "\n").encode())
                    else:
                        reply((json.dumps({"text": json.dumps(answer)}) + "\n").encode())


            with patch.object(chatbridge, "verify_build",
                              side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
                status = desktop_real.execute(root, options, emit, inbox, series=True, request_limit=2)
            return status, events, offered

        status, events, first = run(fail_at=2)
        self.assertEqual((status, events[-1]["committed_batches"], events[-1]["remaining_batches"]), (1, 1, 2))
        plan, = [event for event in events if event["type"] == "batch_plan"]
        self.assertEqual((plan["planned_requests"], plan["round_requests"]), (3, 2))
        self.assertGreater(plan["approx_input_tokens"], plan["approx_round_tokens"])
        runtime = root / "real-trial" / "runtime"
        self.assertEqual(set(state.read_state(runtime)["source_fingerprints"]), {first[0]})
        self.assertEqual((runtime / "state.json").read_bytes(), self.before_sse_failure)
        self.assertFalse((runtime / "pending.json").exists())
        failure = events[-1]
        log = runtime / "transport-failures" / (failure["run_id"] + ".json")
        evidence = log.read_text(encoding="utf-8")
        self.assertEqual(json.loads(evidence), failure["transport_failure"])
        self.assertEqual(json.loads(evidence)["network_code"], "UND_ERR_SOCKET")
        self.assertNotIn("SYNTHETIC_SECRET", evidence)
        status, events, resumed = run()
        self.assertEqual((status, events[-1]["committed_batches"], events[-1]["remaining_batches"]), (0, 2, 0))
        self.assertEqual(first[1], resumed[0])
        self.assertNotIn(first[0], resumed)
        self.assertEqual(len(state.read_state(runtime)["source_fingerprints"]), 3)
        self.assertEqual(len(list((root / "real-trial" / "canonical" / "knowledge").glob("*.md"))), 1)
        status, events, offered = run()
        self.assertEqual((status, events[-1]["changed"], offered), (0, False, []))
        self.assertFalse(any(event["type"] == "batch_plan" for event in events))

    def test_series_limit_and_all_are_bound_to_the_verified_inventory(self):
        import io
        from ai_journal import desktop_real, state

        def add_chat(number):
            chat = f"{number * 11111111}-1111-4111-8111-111111111111"
            path = f"Raw export/series-{number}.json"
            message = self.msg | {"id": f"series-{number}",
                                  "content": {"content_type": "text", "parts": [f"decision {number}"]}}
            self.add_chat(chat, PROJECT, path)
            self.index[chat]["pageHashes"] = [self.write(self.vault / path, self.primary |
                {"conversation_id": chat, "messages": [message]})]

        def inventory(size):
            self.web["chatProgress"].update({"total": size, "saved": size})
            self.write(self.history, self.data)

        for number in range(2, 8):
            add_chat(number)
        inventory(7)
        trial = self.root / "series"
        options = {"vault": str(self.vault), "computer": "Test-machine.json", "raw_root": "Raw export",
                   "account": "trial", "project": PROJECT}
        original = chatbridge.verify_build

        def run(limit, *, add_during_plan=False):
            events, texts = [], []
            pipe = io.BytesIO()

            def reply(data):
                position = pipe.tell()
                pipe.write((json.dumps(data, separators=(",", ":")) + "\n").encode())
                pipe.seek(position)

            def emit(event):
                events.append(event)
                if event["type"] == "batch_plan":
                    if add_during_plan:
                        add_chat(8)
                        inventory(8)
                    reply({"continue": True})
                if event["type"] == "batch_ready":
                    reply({"continue": True})
                if event["type"] == "propose":
                    snapshot, = json.loads(event["context"])["snapshots"]
                    message, = snapshot["messages"]
                    texts.append(message["content"])
                    actions = []
                    if message["content"] == "SYNTHETIC PRIVATE MARKER":
                        actions.append({"action": "create", "kind": "decision", "status": "user_decision",
                                        "expected_version": None, "knowledge_id": None, "review_status": "unreviewed",
                                        "content": message["content"], "title": "Decision", "category": "Test",
                                        "placement": "assigned", "source_refs": [{
                                            "source_id": snapshot["source_id"], "snapshot_id": snapshot["snapshot_id"],
                                            "author": message["author"], "locator": message["locator"],
                                            "quote": message["content"]}]})
                    reply({"text": json.dumps({"operations": actions, "summary": ""})})

            with patch.object(chatbridge, "verify_build",
                              side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
                self.assertEqual(desktop_real.execute(trial, options, emit, pipe, series=True, request_limit=limit), 0)
            plans = [e for e in events if e["type"] == "batch_plan"]
            boundaries = [e["number"] for e in events if e["type"] == "batch_ready"]
            self.assertEqual(boundaries, list(range(1, len(texts) + 1)))
            if texts:
                self.assertEqual(len(plans), 1)
                self.assertEqual(plans[0]["round_requests"], len(texts))
            return texts, events[-1]

        first, limited = run(2)
        self.assertEqual((len(first), limited["committed_batches"], limited["remaining_batches"]), (2, 2, 5))
        knowledge, = (trial / "real-trial" / "canonical" / "knowledge").glob("*.md")
        confirmed = knowledge.read_bytes()
        remaining, all_result = run(None, add_during_plan=True)
        self.assertEqual((len(remaining), all_result["committed_batches"], all_result["remaining_batches"]), (5, 5, 0))
        self.assertFalse(set(first) & set(remaining))
        self.assertNotIn("decision 8", remaining)
        runtime = trial / "real-trial" / "runtime"
        self.assertEqual(len(state.read_state(runtime)["source_fingerprints"]), 7)
        self.assertEqual(knowledge.read_bytes(), confirmed)
        newer, result = run(None)
        self.assertEqual((newer, result["committed_batches"]), (["decision 8"], 1))
        self.assertEqual(knowledge.read_bytes(), confirmed)

    def test_standard_series_uses_128_kib_and_keeps_approved_request_count(self):
        import io
        from ai_journal import desktop_batches, desktop_real, state

        self.primary["messages"] = [
            self.msg | {"id": f"message-{i}", "content": {"content_type": "text",
                                                        "parts": [f"Fragment {i}. " + "x" * 3800]}}
            for i in range(45)
        ]
        self.set_pages()
        self.write(self.history, self.data)
        app = self.root / "wide-standard"
        options = {"vault": str(self.vault), "computer": "", "raw_root": "", "account": "trial", "project": PROJECT}
        original = chatbridge.verify_build
        seen = set()
        sizes = []

        def run():
            inbound = io.BytesIO()
            events = []
            def emit(event):
                events.append(event)
                position = inbound.tell()
                if event["type"] in ("batch_plan", "batch_ready"):
                    if event["type"] == "batch_plan":
                        self.assertEqual(event["round_requests"], 1)
                    inbound.write(b'{"continue":true}\n')
                elif event["type"] == "propose":
                    context = json.loads(event["context"])
                    for snap in context["snapshots"]:
                        self.assertNotIn(snap["source_id"], seen)
                        seen.add(snap["source_id"])
                    sizes.append(desktop_batches.request_bytes(event["instructions"].encode(), event["context"].encode()))
                    answer = json.dumps({"operations": [], "summary": ""})
                    inbound.write((json.dumps({"text": answer}) + "\n").encode())
                inbound.seek(position)
            with patch.object(chatbridge, "verify_build", side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
                status = desktop_real.execute(app, options, emit, inbound, series=True, request_limit=1)
            self.assertEqual(status, 0, events[-1])
            return events[-1]

        first = run()
        self.assertEqual(first["committed_batches"], 1)
        self.assertGreater(first["remaining_batches"], 0)
        self.assertEqual(len(sizes), 1)
        self.assertGreater(sizes[0], 64 * 1024)
        self.assertLessEqual(sizes[0], 128 * 1024)
        self.assertEqual(run()["remaining_batches"], 0)
        self.assertFalse(run()["changed"])
        self.assertEqual(len(seen), 45)
        self.assertEqual(len(state.read_state(app / "real-trial" / "runtime")["source_fingerprints"]), 45)

    def test_growth_splits_approved_portion_and_resumes_without_repeating_citations(self):
        import io
        from ai_journal import desktop_batches as batches, desktop_real, state

        chat = "33333333-3333-4333-8333-333333333333"
        path = "Raw export/long.json"
        self.add_chat(chat, PROJECT, path)
        parts = [f"Дословный фрагмент {i}: " + "x" * 3250 for i in range(6)]
        messages = [self.msg | {"id": f"part-{i}", "content": {"content_type": "text", "parts": [part]}}
                    for i, part in enumerate(parts)]
        self.index[chat]["pageHashes"] = [self.write(self.vault / path, self.primary |
                                                   {"conversation_id": chat, "messages": messages})]
        self.web["chatProgress"].update({"total": 2, "saved": 2})
        self.write(self.history, self.data)
        app = self.root / "growing-app"
        options = {"vault": str(self.vault), "computer": "Test-machine.json", "raw_root": "Raw export",
                   "account": "trial", "project": PROJECT}
        original = chatbridge.verify_build
        limit = batches.request_base(PROJECT, []) + 8192 + 12_000
        seen = []
        contexts = []

        def run():
            pipe, events = io.BytesIO(), []
            def emit(event):
                events.append(event)
                pos = pipe.tell()
                if event["type"] in {"batch_plan", "batch_ready"}:
                    pipe.write(b'{"continue":true}\n')
                if event["type"] == "propose":
                    context = json.loads(event["context"])
                    contexts.append(context)
                    snapshots = context["snapshots"]
                    for snapshot in snapshots:
                        self.assertNotIn(snapshot["source_id"], seen)
                        seen.append(snapshot["source_id"])
                    self.assertLessEqual(batches.request_bytes(event["instructions"].encode(),
                                                               event["context"].encode()), limit)
                    ops = []
                    first = snapshots[0]
                    msg = first["messages"][0]
                    if msg["content"] == "SYNTHETIC PRIVATE MARKER":
                        ops.append({"action": "create", "kind": "decision", "status": "user_decision",
                                    "expected_version": None, "knowledge_id": None, "review_status": "unreviewed",
                                    "content": "synthetic context " * 700, "title": "Дословный фрагмент", "category": "Tests",
                                    "placement": "assigned", "source_refs": [{"source_id": first["source_id"],
                                        "snapshot_id": first["snapshot_id"], "author": msg["author"],
                                        "locator": msg["locator"], "quote": msg["content"]}]})
                    pipe.write((json.dumps({"text": json.dumps({"operations": ops, "summary": ""})}) + "\n").encode())
                pipe.seek(pos)

            with (patch.object(chatbridge, "verify_build", side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())),
                  patch.object(batches, "REQUEST_BYTES", limit), patch.object(desktop_real, "REQUEST_BYTES", limit)):
                code = desktop_real.execute(app, options, emit, pipe, series=True)
            self.assertEqual(code, 0, events[-1])
            return events

        events = run()
        plan = next(event for event in events if event["type"] == "batch_plan")
        self.assertEqual(plan["round_requests"], 3)
        self.assertGreater(events[-1]["remaining_batches"], 0)
        self.assertLess(len(contexts[1]["snapshots"]), 3)
        self.assertEqual(len(contexts[1]["knowledge"]), 1)
        self.assertTrue(contexts[2]["previous_chat_context"].endswith(parts[1][-100:]))
        self.assertNotEqual(contexts[1]["snapshots"][0]["source_id"], contexts[2]["snapshots"][0]["source_id"])
        for _ in range(len(parts)):
            if not run()[-1]["changed"]:
                break
        else:
            self.fail("The splitter did not exhaust its input")
        self.assertEqual([snapshot["messages"][0]["content"] for context in contexts[1:]
                          for snapshot in context["snapshots"]], parts)
        self.assertEqual(len(seen), 7)
        self.assertEqual(len(state.read_state(app / "real-trial" / "runtime")["source_fingerprints"]), 7)

    def test_minimum_request_diagnostic_distinguishes_context_from_fragment(self):
        from ai_journal import desktop_batches as batches

        branch = self.root / "minimum"
        branch.mkdir()
        planner = batches.Planner(branch, branch, "trial", {"source_fingerprints": {}}, 42 * 1024)
        planner.chat(CHAT, PROJECT, [{"author": "user", "content": "u" * 3000, "message_id": "m"}])
        portion, = planner.portions
        project = [{"knowledge_id": "fixture", "version": 1, "content": "k" * 4000, "project": PROJECT}]
        base = batches.request_base(PROJECT, project)
        for limit, scope in ((base - 1, "knowledge"), (base + 10, "minimum_fragment")):
            with self.subTest(scope=scope), patch.object(batches, "REQUEST_BYTES", limit):
                with self.assertRaises(batches.RequestSizeError) as caught:
                    batches.fit_portion(branch, portion, PROJECT, project)
                self.assertEqual(caught.exception.details["scope"], scope)
                self.assertEqual(caught.exception.details["base_bytes"], base)
                self.assertGreater(caught.exception.details["minimum_bytes"], limit)
        self.assertEqual(planner.portions, [portion])

    def test_text_fragments_reconstruct_unicode_and_exclude_internal_and_binary(self):
        from ai_journal.desktop_batches import FRAGMENT_BYTES, fragments
        from ai_journal.desktop_real import plain_messages

        text = ("Температура 🌡️ 65 °C.\r\n" * 500) + "\x00"
        parts = list(fragments(text))
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(len(source._canonical(part)) <= FRAGMENT_BYTES for part in parts))
        images = [0]
        messages = plain_messages([[
            {"id": "m", "author": {"role": "user"}, "content": {"content_type": "multimodal_text",
             "parts": ["before", {"content_type": "image_asset_pointer", "url": "not read"}, "after"]}},
            {"id": "a", "author": {"role": "assistant"}, "content": {"content_type": "thoughts"}},
            {"id": "b", "author": {"role": "assistant"}, "recipient": "tool",
             "content": {"content_type": "code", "text": "tool input"}},
        ]], images)
        self.assertEqual([message["content"] for message in messages], ["before", "after"])
        self.assertEqual(images, [1])



    def test_one_request_preview_contains_exact_first_portion_and_stops(self):
        import io
        from ai_journal import desktop_real, state

        chat = "22222222-2222-4222-8222-222222222222"
        path = "Raw export/another.json"
        self.add_chat(chat, PROJECT, path)
        self.index[chat]["pageHashes"] = [
            self.write(self.vault / path, self.primary | {"conversation_id": chat})]
        self.web["chatProgress"].update({"saved": 2, "total": 2})
        self.write(self.history, self.data)
        trial = self.root / "one-request"
        options = {"vault": str(self.vault), "computer": "Test-machine.json", "raw_root": "Raw export",
                   "account": "trial", "project": PROJECT}
        events = []
        inbox = io.BytesIO()
        original = chatbridge.verify_build

        def emit(event):
            events.append(event)
            if event["type"] == "batch_plan":
                inbox.write(b'{"continue":true}\n')
                inbox.seek(0)
            elif event["type"] == "propose":
                current = inbox.tell()
                result = {"text": json.dumps({"operations": [], "summary": ""}),
                          "metrics": {"model": "gpt-6.2-sol", "elapsed_ms": 1234,
                                      "usage": {"input": 11, "output": 8, "total": 19, "reasoning": 2, "cached": 3, "fake": 4},
                                      "access_token": "SYNTHETIC_SECRET"}}
                inbox.write((json.dumps(result) + "\n").encode())
                inbox.seek(current)

        with patch.object(chatbridge, "verify_build",
                          side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
            self.assertEqual(desktop_real.execute(trial, options, emit, inbox, preview_one=True), 0)
        plan, = (event for event in events if event["type"] == "batch_plan")
        proposal, = (event for event in events if event["type"] == "propose")
        self.assertEqual((plan["planned_requests"], plan["round_requests"]), (2, 1))
        self.assertEqual(plan["preview"], {key: proposal[key] for key in ("instructions", "context", "schema")})
        self.assertEqual(events[-1]["remaining_batches"], 1)
        runtime = trial / "real-trial" / "runtime"
        checkpoint = state.read_state(runtime)
        self.assertEqual(len(checkpoint["source_fingerprints"]), 1)
        run_id = checkpoint["last_committed_run_id"]
        inspection = desktop_real.inspect_run(trial, run_id)
        self.assertTrue(inspection["committed"])
        self.assertTrue(inspection["published"])
        self.assertEqual(inspection["metrics"], {"model": "gpt-6.2-sol", "elapsed_ms": 1234,
                                                 "usage": {"input": 11, "output": 8, "total": 19, "reasoning": 2, "cached": 3}})
        self.assertNotIn("SYNTHETIC_SECRET", (runtime / "model-usage" / (run_id + ".json")).read_text())
        self.assertFalse(desktop_real.inspect_run(trial, "0" * 32)["committed"])
        rejected = []
        wrong = io.BytesIO()

        def reject_quote(event):
            rejected.append(event)
            if event["type"] == "batch_plan":
                wrong.write(b'{"continue":true}\n')
                wrong.seek(0)
            elif event["type"] == "propose":
                snap, = json.loads(event["context"])["snapshots"]
                msg, = snap["messages"]
                operation = {"action": "create", "knowledge_id": None, "expected_version": None,
                             "kind": "fact", "status": "user_report", "review_status": "unreviewed",
                             "content": "Synthetic test only", "title": "Test", "category": "Tests",
                             "placement": "assigned", "source_refs": [{
                                 "source_id": snap["source_id"], "snapshot_id": snap["snapshot_id"],
                                 "locator": msg["locator"], "author": msg["author"],
                                 "quote": "CONFIDENTIAL_SYNTHETIC_QUOTE"}]}
                old_position = wrong.tell()
                answer = {"text": json.dumps({"operations": [operation], "summary": ""})}
                wrong.write((json.dumps(answer) + "\n").encode())
                wrong.seek(old_position)

        with patch.object(chatbridge, "verify_build",
                          side_effect=lambda vault, _: original(vault, sha256(BUILD).hexdigest())):
            self.assertEqual(desktop_real.execute(trial, options, reject_quote, wrong, preview_one=True), 1)
        failure = rejected[-1]
        self.assertEqual(failure["code"], "proposal_rejected")
        self.assertEqual(failure["validation"], {"reason": "quote_not_verbatim", "operation": 1, "reference": 1})
        evidence = (runtime / "validation-rejections" / (failure["run_id"] + ".json")).read_text()
        self.assertEqual(json.loads(evidence)["validation"], failure["validation"])
        self.assertNotIn("CONFIDENTIAL_SYNTHETIC_QUOTE", evidence)
        self.assertEqual(state.read_state(runtime), checkpoint)


        home = Path(inspection["home"])
        home.write_text("external edit", encoding="utf-8")
        edited = desktop_real.inspect_run(trial, run_id)
        self.assertTrue(edited["committed"])
        self.assertFalse(edited["published"])
        self.assertEqual(home.read_text(encoding="utf-8"), "external edit")
        self.assertEqual(state.read_state(runtime), checkpoint)



    def test_compact_trial_sends_only_citation_fields_and_preserves_context_and_schema(self):
        from copy import deepcopy
        from ai_journal.agent import OUTPUT_SCHEMA
        from ai_journal.desktop_batches import (
            BatchAdapter, Piece, Portion, compact_snapshot, outer_string_bytes,
            planned_request_bytes, request_base, request_bytes,
        )
        text = "Принято «65 °C».\nДословная строка \\ путь."
        key = "synthetic"
        entry = {"platform": "chatbridge-local", "project": PROJECT, "origin_ref": "private-chat-token"}
        original = source.normalize_messages(key, entry, {"complete": True, "messages": [
            {"author": "user", "content": text, "message_id": "private-message-token"}]})
        digest = source._digest(source._canonical(original))
        snap = original | {"fingerprint": digest, "snapshot_id": digest}
        unchanged = deepcopy(snap)
        projected = compact_snapshot(snap)
        cost = outer_string_bytes(source._canonical(projected).decode())
        tail = 'Предыдущий контекст с "цитатой"\nи обратной косой чертой \\.'
        portion = Portion((Piece(key, entry, snap["source_id"], digest, cost),), tail, 12, True)
        records = [{"project": PROJECT, "knowledge_id": "K-fixture", "version": 2, "content": "Учтённое решение.", "title": "Дословная строка",
                    "category": "Условия опыта", "placement": "assigned"}]
        adapter = BatchAdapter(None, None, portion)
        instructions, raw = adapter.prepare([snap], records)
        sent = json.loads(raw)
        self.assertEqual(snap, unchanged)
        self.assertEqual(sent["project"], PROJECT)
        self.assertEqual(sent["categories"], ["Условия опыта"])
        self.assertEqual(sent["previous_chat_context"], tail)
        self.assertTrue(sent["earlier_text_outside_tail"])
        self.assertEqual(sent["unavailable_chat_image_parts"], 12)
        self.assertEqual(sent["knowledge"][0]["version"], 2)
        self.assertNotIn("project", sent["knowledge"][0])
        self.assertEqual(sent["snapshots"], [{"source_id": snap["source_id"], "snapshot_id": digest,
                         "messages": [{"author": "user", "locator": 0, "content": text}]}])
        self.assertNotIn(b"private", raw)
        self.assertEqual(planned_request_bytes(request_base(PROJECT, records), portion),
                         request_bytes(instructions, raw))
        observed = []
        adapter.pipe.exchange = lambda instructions, payload, **_: observed.append((instructions, payload))
        adapter.propose([snap], records)
        self.assertEqual(observed, [(instructions, raw)])
        structural_schema = deepcopy(OUTPUT_SCHEMA)
        for variant in structural_schema["properties"]["operations"]["items"]["anyOf"]:
            del variant["properties"]["source_refs"]["description"]
        self.assertEqual(sha256(source._canonical(structural_schema)).hexdigest(),
                         "88e1cc4c8d7a1af89c5d8d68025b55f6a7276aba7ec661a7611726b61230dce6")


if __name__ == "__main__":
    unittest.main()

