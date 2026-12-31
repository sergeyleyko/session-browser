"""Tests for session_index.py on synthetic transcripts.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_session_index.py
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from sessionbrowser import server
from sessionbrowser import session_index as si

SID = "11111111-2222-3333-4444-555555555555"
ORG_A = "aaaaaaaa-0000-0000-0000-000000000001"
ORG_B = "bbbbbbbb-0000-0000-0000-000000000002"
ACC_A = "acc0000a-0000-0000-0000-000000000001"
ACC_B = "acc0000b-0000-0000-0000-000000000002"


def user(text, ts="2026-11-10T10:00:00.000Z", entry="cli", cwd="D:\\proj", **extra):
    d = {"type": "user", "message": {"role": "user", "content": text}, "timestamp": ts, "entrypoint": entry, "cwd": cwd}
    d.update(extra)
    return d


def assistant(mid, model="claude-opus-5-5", usage=None, text="ok", ts="2026-11-10T10:00:05.000Z", **extra):
    msg = {"id": mid, "model": model, "content": [{"type": "text", "text": text}]}
    if usage is not None:
        msg["usage"] = usage
    d = {"type": "assistant", "message": msg, "timestamp": ts}
    d.update(extra)
    return d


def attachment(**a):
    return {"type": "attachment", "attachment": a}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.projects = os.path.join(self.tmp, "projects")
        os.makedirs(os.path.join(self.projects, "d--proj"))
        self.cache = os.path.join(self.tmp, "cache", "index.json")

    def write(self, lines, sid=SID):
        path = os.path.join(self.projects, "d--proj", sid + ".jsonl")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            for d in lines:
                f.write((d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)) + "\n")
        return path

    def scan(self, lines):
        return si.scan_session(self.write(lines))


class AppTest(Base):
    def test_entrypoint_names(self):
        for entry, name in (("claude-desktop", "Desktop"), ("claude-vscode", "VS Code"), ("cli", "Console"), ("sdk-cli", "SDK")):
            self.assertEqual(si.app_of(self.scan([user("hi", entry=entry)])), name)

    def test_first_entrypoint_wins(self):
        s = self.scan([user("a", entry="claude-vscode"), user("b", entry="claude-desktop")])
        self.assertEqual(si.app_of(s), "VS Code")
        self.assertEqual(s["entrypoints"], ["claude-vscode", "claude-desktop"])

    def test_console_inside_pycharm(self):
        s = self.scan([user("hi"), attachment(type="selected_lines_in_ide", ideName="PyCharm")])
        self.assertEqual(si.app_of(s), "PyCharm (console)")

    def test_ide_name_does_not_rename_vscode_extension(self):
        s = self.scan([user("hi", entry="claude-vscode"), attachment(type="selected_lines_in_ide", ideName="PyCharm")])
        self.assertEqual(si.app_of(s), "VS Code")

    def test_console_with_unnamed_ide(self):
        s = self.scan([user("hi"), attachment(type="opened_file_in_ide", filename="/x.py")])
        self.assertEqual(si.app_of(s), "IDE (console)")

    def test_no_entrypoint(self):
        self.assertEqual(si.app_of(self.scan([{"type": "mode", "mode": "x"}])), si.UNKNOWN)


class AccountTest(Base):
    OWNER = {"type": "session-owner", "accountUuid": ACC_A, "organizationUuid": ORG_A}
    BRIDGE = {"type": "bridge-session", "ownerAccountUuid": ACC_B, "ownerOrganizationUuid": ORG_B}
    CRED_B = attachment(type="credential_org", organizationUuid=ORG_B)

    def test_owner_beats_bridge_and_credential(self):
        s = self.scan([self.CRED_B, self.BRIDGE, self.OWNER, user("hi")])
        self.assertEqual(si.account_of(s), (ORG_A, ACC_A, "session-owner"))

    def test_bridge_beats_credential(self):
        cred_a = attachment(type="credential_org", organizationUuid=ORG_A)
        s = self.scan([cred_a, self.BRIDGE, user("hi")])
        self.assertEqual(si.account_of(s), (ORG_B, ACC_B, "bridge-session"))

    def test_credential_org_last_one(self):
        cred_a = attachment(type="credential_org", organizationUuid=ORG_A)
        s = self.scan([cred_a, self.CRED_B, user("hi")])
        self.assertEqual(si.account_of(s), (ORG_B, None, "credential_org"))

    def test_nothing_known(self):
        s = self.scan([user("hi"), assistant("m1")])
        self.assertEqual(si.account_of(s), (None, None, None))
        self.assertEqual(si.account_key_of(s), "unknown")

    def test_deepseek_only_is_token_account(self):
        s = self.scan([self.CRED_B, user("hi"), assistant("m1", model="deepseek-v4-pro")])
        self.assertEqual(si.account_key_of(s), "token:deepseek")
        self.assertEqual(si.account_label(si.account_key_of(s), {}), "deepseek (token)")

    def test_mixed_models_keep_org(self):
        s = self.scan([self.CRED_B, user("hi"), assistant("m1", model="deepseek-v4-pro"), assistant("m2")])
        self.assertEqual(si.account_key_of(s), ORG_B)
        self.assertEqual(si.providers_of(s), ["deepseek"])

    def test_synthetic_model_ignored(self):
        s = self.scan([user("hi"), assistant("m1", model="<synthetic>")])
        self.assertEqual(s["models"], [])

    def test_email_and_labels(self):
        ctx = attachment(type="session_context", context={"userEmail": "The user's email address is me@example.org. Use it only"})
        s = self.scan([self.CRED_B, ctx, user("hi")])
        self.assertEqual(s["email"], "me@example.org")
        labels = si.build_labels([s], cli={"org": ORG_A, "email": "cli@example.org"})
        self.assertEqual(labels, {ORG_B: "me@example.org", ORG_A: "cli@example.org"})
        self.assertEqual(si.account_label(ORG_B, labels), "me@example.org")
        self.assertEqual(si.account_label("cccccccc-1", labels), "cccccccc")


class TitleTest(Base):
    def test_priority(self):
        lines = [user("first message"), {"type": "summary", "summary": "S"}]
        self.assertEqual(si.title_of(self.scan(lines)), ("S", "summary"))
        self.assertEqual(si.title_of(self.scan(lines), "from desktop"), ("from desktop", "desktop"))
        lines.append({"type": "ai-title", "aiTitle": "AI"})
        self.assertEqual(si.title_of(self.scan(lines), "from desktop"), ("AI", "ai"))
        lines.append({"type": "custom-title", "customTitle": "Mine"})
        self.assertEqual(si.title_of(self.scan(lines), "from desktop"), ("Mine", "custom"))

    def test_latest_custom_title_and_first_message_fallback(self):
        s = self.scan([{"type": "custom-title", "customTitle": "old"}, {"type": "custom-title", "customTitle": "new"}])
        self.assertEqual(si.title_of(s), ("new", "custom"))
        self.assertEqual(si.title_of(self.scan([user("hello there")])), ("hello there", "first"))
        self.assertEqual(si.title_of(self.scan([{"type": "mode"}])), ("", "none"))


class CountsTest(Base):
    U1 = {"input_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 200, "output_tokens": 50}
    U2 = {"input_tokens": 5, "cache_read_input_tokens": 3000, "cache_creation_input_tokens": 100, "output_tokens": 70}

    def test_tokens_context_is_last_turn_output_is_sum(self):
        s = self.scan([user("q"), assistant("m1", usage=self.U1), user("q2"), assistant("m2", usage=self.U2)])
        self.assertEqual(s["ctx_tokens"], 5 + 3000 + 100 + 70)
        self.assertEqual(s["out_tokens"], 50 + 70)

    def test_token_breakdown_by_kind_and_model(self):
        s = self.scan([user("q"), assistant("m1", usage=self.U1), assistant("m1", usage=self.U1),
                       user("q2"), assistant("m2", usage=self.U2),
                       assistant("m3", usage=self.U2, isSidechain=True)])
        self.assertEqual(s["tok"], {"in": 15, "cache_read": 4000, "cache_write": 300, "out": 120})
        self.assertEqual(s["tok_by_model"], {"claude-opus-5-5": {"in": 15, "cache_read": 4000, "cache_write": 300, "out": 120}})

    def test_same_message_written_twice_counts_once(self):
        s = self.scan([user("q"), assistant("m1", usage=self.U1), assistant("m1", usage=self.U1)])
        self.assertEqual(s["out_tokens"], 50)
        self.assertEqual(s["n_assistant"], 1)
        self.assertEqual(s["models"], [("claude-opus-5-5", 1)])

    def test_sidechain_and_service_messages_not_counted(self):
        s = self.scan(
            [
                user("real"),
                user("<system-reminder>x</system-reminder>"),
                user("meta", isMeta=True),
                user("sub", isSidechain=True),
                assistant("m1", usage=self.U1),
                assistant("m9", usage=self.U2, isSidechain=True),
            ]
        )
        self.assertEqual((s["n_user"], s["n_assistant"]), (1, 1))
        self.assertEqual(s["ctx_tokens"], 10 + 1000 + 200 + 50)
        self.assertEqual(s["texts"], ["real"])

    def test_message_behind_injected_reminder_is_counted(self):
        reminder = "<system-reminder>\nLinked sessions now: none\n</system-reminder>"
        s = self.scan(
            [
                user([{"type": "text", "text": reminder}, {"type": "text", "text": "it broke again"}]),
                user(reminder + "\n\nWrite the guide"),
                user("before " + reminder + " after"),
                user(reminder),
                user("<task-notification>\n<task-id>x</task-id></task-notification>"),
                user(reminder + "<command-name>/model</command-name>"),
                user([{"type": "text", "text": "<task-notification>x</task-notification>"}, {"type": "text", "text": "and this is mine"}]),
            ]
        )
        self.assertEqual(s["texts"], ["it broke again", "Write the guide", "before  after", "and this is mine"])
        self.assertEqual((s["n_user"], s["first"]), (4, "it broke again"))

    def test_pasted_prompt_is_the_persons_message(self):
        pasted = '<pasted_content id="51a1">\nPrompt: do task T21\n</pasted_content id="51a1">'
        path = self.write([user(pasted), user("look " + pasted), assistant("m1")])
        s = si.scan_session(path)
        self.assertEqual(s["texts"], ["Prompt: do task T21", "look \nPrompt: do task T21"])
        self.assertEqual(si.read_transcript(path)["items"][0]["text"], "Prompt: do task T21")
        self.assertEqual(si.search_file(path, ["t21"]), "You: Prompt: do task T21")

    def test_times_folder_branch_and_misc(self):
        s = self.scan(
            [
                user("a", ts="2026-11-10T10:00:00.000Z", gitBranch="main"),
                user("b", ts="2026-11-12T08:30:00.000Z", cwd="D:\\proj\\sub", gitBranch="feature"),
                {"type": "pr-link", "prUrl": "https://example.org/pr/1"},
                {"type": "pr-link", "prUrl": "https://example.org/pr/1"},
                {"type": "cost-state", "totalCostUSD": 1.5},
                {"type": "relocated", "relocatedCwd": "D:\\moved"},
                "not json at all",
            ]
        )
        self.assertEqual(s["first_ms"], si._ts_ms("2026-11-10T10:00:00.000Z"))
        self.assertEqual(s["last_ms"], si._ts_ms("2026-11-12T08:30:00.000Z"))
        self.assertEqual(s["last_ms"] - s["first_ms"], (46 * 60 + 30) * 60 * 1000)
        self.assertEqual((s["cwd"], s["last_cwd"], s["branch"]), ("D:\\proj", "D:\\proj\\sub", "feature"))
        self.assertEqual((s["prs"], s["cost"], s["relocated"]), (["https://example.org/pr/1"], 1.5, "D:\\moved"))

    def test_request_log_lines_skipped(self):
        log = '{"type":"api-request","entrypoint":"sdk-cli","timestamp":"2020-01-01T00:00:00.000Z"}'
        s = self.scan([log, user("hi", entry="cli")])
        self.assertEqual(s["entrypoints"], ["cli"])
        self.assertEqual(s["first_ms"], si._ts_ms("2026-11-10T10:00:00.000Z"))


class CacheTest(Base):
    def load(self, calls):
        def scan(path):
            calls.append(os.path.basename(path))
            return si.scan_session(path)

        return si.load_index(self.projects, self.cache, scan=scan, parallel=False)

    def test_only_changed_file_is_reread(self):
        other = "99999999-2222-3333-4444-555555555555"
        self.write([user("one")])
        p2 = self.write([user("two")], sid=other)
        calls = []
        sessions, n = self.load(calls)
        self.assertEqual((len(sessions), n, len(calls)), (2, 2, 2))

        del calls[:]
        sessions, n = self.load(calls)
        self.assertEqual((len(sessions), n, calls), (2, 0, []))

        with open(p2, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(user("three")) + "\n")
        sessions, n = self.load(calls)
        self.assertEqual((n, calls), (1, [other + ".jsonl"]))
        self.assertEqual({s["id"]: s["n_user"] for s in sessions}, {SID: 1, other: 2})

    def test_deleted_file_leaves_index_and_subagents_counted(self):
        path = self.write([user("one")])
        sub = os.path.join(path[:-6], "subagents")
        os.makedirs(sub)
        for name in ("a.jsonl", "b.jsonl"):
            open(os.path.join(sub, name), "w").close()
        sessions, _ = self.load([])
        self.assertEqual(sessions[0]["subagents"], 2)
        self.assertEqual(sessions[0]["size"], os.path.getsize(path))
        os.remove(path)
        self.assertEqual(self.load([])[0], [])
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["files"], {})


class DesktopTest(Base):
    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "Claude-Data", "claude_x", "claude-code-sessions")
        self.dir_a = os.path.join(self.root, ACC_A, ORG_A)
        self.dir_b = os.path.join(self.root, ACC_B, ORG_B)
        os.makedirs(self.dir_a)
        os.makedirs(self.dir_b)
        with open(os.path.join(os.path.dirname(self.root), "config.json"), "w", encoding="utf-8") as f:
            json.dump({"lastKnownAccountUuid": ACC_A, "oauth:tokenCache": "secret"}, f)

    def record(self, folder, name="local_x.json", **fields):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dict({"cliSessionId": SID, "title": "T"}, **fields), f)
        return path

    def row(self):
        s = self.scan([user("hello"), assistant("m1"), {"type": "ai-title", "aiTitle": "Heading"}])
        recs = si.desktop_records(self.root).get(SID, [])
        return si.describe(s, recs, si.desktop_current(self.root), {})

    def test_root_and_current_account(self):
        self.record(self.dir_a)
        self.assertEqual(si.desktop_root(self.tmp), self.root)
        self.assertEqual(si.desktop_current(self.root), (ACC_A, ORG_A))

    def test_accounts_take_each_accounts_own_org_folder(self):
        self.record(self.dir_a)
        self.record(self.dir_b)
        os.makedirs(os.path.join(self.root, ACC_A, ORG_B))  # empty cross folder: a leftover, not a target
        os.makedirs(os.path.join(self.root, "c" * 8, ORG_A))  # account folder without records: skipped
        self.assertEqual(si.desktop_accounts(self.root), [(ACC_A, ORG_A), (ACC_B, ORG_B)])

    def test_states(self):
        self.assertEqual(self.row()["desktop_state"], "none")
        other = self.record(self.dir_b)
        self.assertEqual(self.row()["desktop_state"], "other")
        os.remove(other)
        here = self.record(self.dir_a, isArchived=True)
        self.assertEqual(self.row()["desktop_state"], "archived")
        self.record(self.dir_a, isArchived=False)
        self.assertEqual(self.row()["desktop_state"], "here")
        self.assertTrue(os.path.exists(here))

    def test_record_in_another_account_is_marked_as_listed_elsewhere(self):
        # the transcript says the session ran under ORG_B; a copy was listed in ACC_A's Desktop (a moved session)
        self.record(self.dir_a)
        s = self.scan([{"type": "session-owner", "accountUuid": ACC_B, "organizationUuid": ORG_B}, user("hello")])
        row = si.describe(s, si.desktop_records(self.root)[SID], (ACC_A, ORG_A), {ORG_B: "b@x.test", ORG_A: "a@x.test"})
        self.assertEqual(row["account_key"], ORG_B)
        self.assertEqual(row["desktop_elsewhere"], ["a@x.test"])  # the account the copy sits in, not the session's own

    def test_record_in_own_account_is_not_marked(self):
        self.record(self.dir_b)
        s = self.scan([{"type": "session-owner", "accountUuid": ACC_B, "organizationUuid": ORG_B}, user("hello")])
        row = si.describe(s, si.desktop_records(self.root)[SID], (ACC_B, ORG_B), {ORG_B: "b@x.test"})
        self.assertEqual(row["desktop_elsewhere"], [])

    def test_describe_hides_texts_and_uses_desktop_title(self):
        self.record(self.dir_b, title="From Desktop")
        s = self.scan([user("hello")])
        row = si.describe(s, si.desktop_records(self.root)[SID], (ACC_A, ORG_A), {})
        self.assertNotIn("texts", row)
        self.assertEqual((row["title"], row["title_src"]), ("From Desktop", "desktop"))

    def test_adopt_creates_record_like_desktop_does(self):
        row = self.row()
        target, how = si.adopt_into_desktop(row, self.root, (ACC_A, ORG_A), 123)
        self.assertEqual((target, how), (os.path.join(self.dir_a, f"local_{SID}.json"), "created"))
        with open(target, encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual(rec["sessionId"], "local_" + SID)
        self.assertEqual((rec["cliSessionId"], rec["cwd"], rec["title"], rec["model"]), (SID, "D:\\proj", "Heading", "claude-opus-5-5"))
        self.assertEqual((rec["createdAt"], rec["indexedAt"]), (si._ts_ms("2026-11-10T10:00:00.000Z"), 123))
        self.assertTrue(rec["adoptedFromOtherSurface"] and rec["fromCliTranscript"] and not rec["isArchived"])
        self.assertEqual(self.row()["desktop_state"], "here")

    def test_adopt_never_overwrites(self):
        row = self.row()
        target = os.path.join(self.dir_a, f"local_{SID}.json")
        with open(target, "w", encoding="utf-8") as f:
            f.write("{}")  # no cliSessionId: invisible to desktop_records, still must not be replaced
        with self.assertRaises(FileExistsError):
            si.adopt_into_desktop(row, self.root, (ACC_A, ORG_A), 1)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{}")

    def test_adopt_refuses_when_already_listed(self):
        self.record(self.dir_a)
        with self.assertRaisesRegex(si.AdoptError, "already has a record in this Desktop account"):
            si.adopt_into_desktop(self.row(), self.root, (ACC_A, ORG_A), 1)

    def test_adopt_copy_of_archived_record_is_not_archived(self):
        # 2026-11-18: a copy kept isArchived from the source account, so Desktop put it in the
        # archive and the page hid it as archived; the person saw the session vanish
        self.record(self.dir_b, name="local_abc.json", isArchived=True, enabledMcpTools={"x": True})
        target, _ = si.adopt_into_desktop(self.row(), self.root, (ACC_A, ORG_A), 1)
        with open(target, encoding="utf-8") as f:
            rec = json.load(f)
        self.assertEqual((rec["isArchived"], rec["enabledMcpTools"], rec["cliSessionId"]), (False, {"x": True}, SID))
        self.assertEqual(self.row()["desktop_state"], "here")

    def test_adopt_into_account_desktop_is_not_logged_into(self):
        src = self.record(self.dir_a, name="local_abc.json")
        target, how = si.adopt_into_desktop(self.row(), self.root, (ACC_B, ORG_B), 1)
        self.assertEqual((target, how), (os.path.join(self.dir_b, "local_abc.json"), "copied"))
        self.assertTrue(os.path.exists(src))  # a copy: the source account keeps its record

    def test_adopt_copies_record_of_other_account(self):
        src = self.record(self.dir_b, name="local_abc.json", enabledMcpTools={"x": True})
        target, how = si.adopt_into_desktop(self.row(), self.root, (ACC_A, ORG_A), 1)
        self.assertEqual((target, how), (os.path.join(self.dir_a, "local_abc.json"), "copied"))
        with open(src, encoding="utf-8") as a, open(target, encoding="utf-8") as b:
            self.assertEqual(dict(json.load(a), isArchived=False), json.load(b))

    def test_adopt_rejects_bad_id_and_missing_account(self):
        row = dict(self.row(), id="..\\..\\evil")
        with self.assertRaises(si.AdoptError):
            si.adopt_into_desktop(row, self.root, (ACC_A, ORG_A), 1)
        with self.assertRaises(si.AdoptError):
            si.adopt_into_desktop(self.row(), self.root, None, 1)


class TranscriptTest(Base):
    def lines(self):
        tool = {"type": "tool_use", "name": "Bash", "input": {"command": "ls", "description": "List files"}}
        tool2 = {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}}
        a2 = assistant("m2", text="answer")
        a2["message"]["content"] = [{"type": "thinking", "thinking": "hmm"}, tool, tool2]
        return [
            user("question"),
            user([{"type": "text", "text": "<system-reminder>no</system-reminder>"}, {"type": "text", "text": "real"}]),
            user([{"type": "tool_result", "content": "out"}]),
            a2,
            assistant("m3", text="final"),
            user("sub", isSidechain=True),
            user("compacted", isCompactSummary=True),
        ]

    def test_reminder_cut_out_of_user_message(self):
        reminder = "<system-reminder>concealed</system-reminder>"
        path = self.write([user(reminder + "\nvisible"), assistant("m1", text="<b>answer in a tag</b>")])
        t = si.read_transcript(path)
        self.assertEqual([(i["role"], i["text"]) for i in t["items"]], [("user", "visible"), ("assistant", "<b>answer in a tag</b>")])
        self.assertEqual(si.search_file(path, ["visible"]), "You: visible")
        self.assertIsNone(si.search_file(path, ["concealed"]))
        self.assertIsNotNone(si.search_file(path, ["tag"]))

    def test_roles_and_tool_lines(self):
        t = si.read_transcript(self.write(self.lines()))
        self.assertEqual(
            [(i["role"], i["text"]) for i in t["items"]],
            [
                ("user", "question"),
                ("user", "real"),
                ("tool", "Bash: List files\nRead: a.py"),
                ("assistant", "final"),
                ("summary", "compacted"),
            ],
        )
        self.assertEqual((t["total"], t["start"]), (5, 0))

    def test_paging_from_the_end(self):
        path = self.write(self.lines())
        last = si.read_transcript(path, limit=2)
        self.assertEqual((last["start"], [i["text"] for i in last["items"]]), (3, ["final", "compacted"]))
        prev = si.read_transcript(path, before=last["start"], limit=2)
        self.assertEqual((prev["start"], [i["role"] for i in prev["items"]]), (1, ["user", "tool"]))

    def test_outline_covers_whole_session_beyond_loaded_tail(self):
        path = self.write(self.lines())
        last = si.read_transcript(path, limit=2)  # loads only items 3..4, both non-user
        self.assertEqual([i["role"] for i in last["items"]], ["assistant", "summary"])
        self.assertEqual(last["outline"], [{"i": 0, "text": "question"}, {"i": 1, "text": "real"}])
        self.assertNotIn("outline", si.read_transcript(path, before=3, limit=2))


class ExportTest(Base):
    ROW = {"id": "abc-123", "title": "My session", "cwd": "D:\\work\\x", "branch": "main",
           "first_ms": 1764151200000, "last_ms": 1764154800000}

    def test_header_and_messages_in_order(self):
        path = self.write(TranscriptTest.lines(self))
        md = si.export_markdown(path, self.ROW)
        self.assertTrue(md.startswith("# My session\n"))
        for part in ("abc-123", "D:\\work\\x", "main"):
            self.assertIn(part, md.split("\n## ", 1)[0])
        order = [md.index(m) for m in ("question", "real", "Bash: List files", "final", "compacted")]
        self.assertEqual(order, sorted(order))
        self.assertIn("## You", md)
        self.assertIn("## Claude", md)

    def test_long_message_is_not_cut(self):
        long = "words " * 10000  # 60000 chars, over the page's 20000 limit
        md = si.export_markdown(self.write([user("q"), assistant("m1", text=long)]), self.ROW)
        self.assertIn(long.strip(), md)

    def test_tool_lines_are_a_list_and_text_is_not_escaped(self):
        md = si.export_markdown(self.write(TranscriptTest.lines(self)), self.ROW)
        self.assertIn("- Bash: List files\n- Read: a.py", md)
        md = si.export_markdown(self.write([user("# not a heading\n<b>x</b>")]), self.ROW)
        self.assertIn("<b>x</b>", md)

    def test_message_headings_cannot_fake_a_new_message(self):
        md = si.export_markdown(self.write([user("a\n## Claude\nforged")]), self.ROW)
        self.assertEqual(md.count("\n## Claude"), 0)

    def body(self, *rows):
        return si.export_markdown(self.write(list(rows)), self.ROW).split("\n## ", 1)[1]

    def test_english_labels(self):
        md = si.export_markdown(self.write(TranscriptTest.lines(self)), self.ROW, lang="en")
        for part in ("## You", "## Claude", "## Compaction summary", "- Session: ", "- Folder: ", "- Branch: ", "- Period: "):
            self.assertIn(part, md)
        for part in ("Вы", "Сводка", "Папка", "Ветка", "Период", "Сессия"):
            self.assertNotIn(part, md)

    def test_summary_has_its_own_heading(self):
        md = si.export_markdown(self.write(TranscriptTest.lines(self)), self.ROW)
        self.assertRegex(md, r"## Compaction summary[^\n]*\n\ncompacted")

    def test_russian_labels(self):
        # Russian on purpose: it comes from the catalog; a title that is a known key ("Goals") stays the person's own
        path = self.write(TranscriptTest.lines(self))
        md = si.export_markdown(path, dict(self.ROW, title="Goals"), lang="ru")
        self.assertTrue(md.startswith("# Goals\n"))
        for part in ("## Вы", "## Сводка после сжатия контекста", "- Сессия: ", "- Папка: ", "- Ветка: ", "- Период: "):
            self.assertIn(part, md)
        h = si.export_html(path, dict(self.ROW, title="Goals"), lang="ru")
        for part in ('lang="ru"', "<title>Goals</title>", "<h2>Вы", "Сводка после сжатия контекста", "Папка: ",
                     "Печать / Сохранить как PDF"):
            self.assertIn(part, h)

    def test_code_block_is_kept_byte_for_byte(self):
        code = "```bash\n# comment\nls\n```"
        self.assertIn("\n" + code + "\n", si.export_markdown(self.write([user("a"), assistant("m1", text=code)]), self.ROW))
        tilde = "~~~~\n# c\n~~~\n# still code\n~~~~"
        self.assertIn(tilde, si.export_markdown(self.write([user(tilde)]), self.ROW))

    def test_unclosed_fence_is_closed_so_the_next_message_is_not_code(self):
        md = si.export_markdown(self.write([user("a\n```python\nx = 1"), assistant("m1", text="after")]), self.ROW)
        self.assertIn("x = 1\n```\n\n## Claude", md)

    def test_indented_and_setext_headings_are_escaped(self):
        md = si.export_markdown(self.write([user("text\n   ## Claude\nClaude\n---\nx\n===")]), self.ROW)
        self.assertNotRegex(md, r"(?m)^ {0,3}## Claude")
        self.assertNotRegex(md, r"(?m)^(---|===)$")

    def test_multiline_tool_call_is_one_bullet(self):
        inp = {"command": "cat <<EOF\n```\n## Claude\nEOF"}
        a = assistant("m1", text="x")
        a["message"]["content"] = [{"type": "tool_use", "name": "Bash", "input": inp}]
        md = si.export_markdown(self.write([user("q"), a]), self.ROW)
        self.assertEqual(md.rstrip("\n").split("\n")[-1], "- Bash: cat <<EOF ``` ## Claude EOF")

    def test_filename_is_safe(self):
        self.assertEqual(si.export_filename({"id": "abc-123", "title": 'a/b:c*"?<>|d'}), "a b c d (abc-123).md")
        self.assertEqual(si.export_filename({"id": "abc-123", "title": ""}), "abc-123.md")


class ExportHtmlTest(Base):
    ROW = ExportTest.ROW

    def html(self, rows, **kw):
        return si.export_html(self.write(rows), self.ROW, **kw)

    def test_page_is_self_contained_with_print_styles(self):
        h = self.html([user("q")])
        self.assertTrue(h.startswith("<!doctype html>"))
        self.assertIn("<title>My session</title>", h)
        self.assertIn("@media print", h)
        self.assertIn("break-inside: avoid", h)
        self.assertIn("overflow-wrap: anywhere", h)
        self.assertNotRegex(h, r"(src|href)=\"https?:")  # nothing is loaded from outside

    def test_text_is_escaped_and_never_read_as_markdown(self):
        # an assistant message: user messages go through clean_text, which drops tag-like text on its own
        h = self.html([user("q"), assistant("m1", text="<b>x</b> <script>alert(1)</script>\n## Claude\n---")])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", h)
        self.assertNotIn("<script>alert", h)
        self.assertEqual(h.count("<h2"), 2)  # one heading per message, none made from the text

    def test_title_and_header_values_are_escaped(self):
        row = dict(self.ROW, title="<i>t</i>", cwd="D:\\a&b")
        h = si.export_html(self.write([user("q")]), row)
        self.assertIn("&lt;i&gt;t&lt;/i&gt;", h)
        self.assertNotIn("<i>t", h)
        self.assertIn("D:\\a&amp;b", h)

    def test_code_block_is_a_pre_and_long_messages_are_whole(self):
        long = "words " * 10000
        h = self.html([user("a\n```bash\n# c <x>\nls\n```\nb"), assistant("m1", text=long)])
        self.assertIn("<pre><code>", h)
        self.assertIn("# c &lt;x&gt;\nls", h)
        self.assertIn(long.strip(), h)

    def test_unclosed_fence_keeps_tags_balanced(self):
        h = self.html([user("a\n```python\nx = 1"), assistant("m1", text="afterword")])
        self.assertEqual(h.count("<pre"), h.count("</pre>"))
        self.assertIn("x = 1</code></pre>", h)
        self.assertLess(h.index("x = 1"), h.index("afterword"))

    def test_tools_are_list_items_and_labels_follow_lang(self):
        h = self.html(TranscriptTest.lines(self), lang="en")
        self.assertIn("<li>Bash: List files</li><li>Read: a.py</li>", h)
        for part in ("You", "Compaction summary", "Folder", "Branch", "Period"):
            self.assertIn(part, h)
        self.assertNotIn("Вы", h)
        self.assertIn('lang="en"', h)

    def test_filename_extension(self):
        self.assertEqual(si.export_filename({"id": "x", "title": "t"}, "html"), "t (x).html")


class SearchTest(Base):
    LONG = "x" * 5000 + " needle at the end of a long message"

    def path(self):
        tool_result = user([{"type": "tool_result", "content": "output with the word secretinoutput"}])
        reminder = user([{"type": "text", "text": "<system-reminder>wordfrominsert</system-reminder>"}])
        log = '{"type":"api-request","params":{"text":"wordfromlog"}}'
        return self.write(
            [
                user(self.LONG),
                # a Cyrillic word on purpose: the search must ignore case beyond ASCII
                assistant("m1", text="Answer about DeepSeek and Фандинг.\nSecond line with \"quotes\""),
                tool_result,
                reminder,
                log,
                user("wordfromsubagent", isSidechain=True),
                {"type": "ai-title", "aiTitle": "wordfromtitle"},
            ]
        )

    def find(self, query):
        return si.search_file(self.path(), query.lower().split())

    def test_finds_word_in_reply_and_deep_in_long_message(self):
        self.assertTrue(self.find("answer").startswith("Claude: Answer about DeepSeek"))
        hit = self.find("needle")
        self.assertTrue(hit.startswith("You: …"))
        self.assertIn("needle at the end of a long message", hit)
        self.assertLess(len(hit), si.SNIPPET + 20)

    def test_case_insensitive(self):
        for query in ("deepseek", "DEEPSEEK", "DeepSeek", "фандинг", "ФАНДИНГ", "Фандинг"):
            self.assertIsNotNone(self.find(query), query)

    def test_only_message_text_counts(self):
        for query in ("secretinoutput", "wordfrominsert", "wordfromlog", "wordfromsubagent", "wordfromtitle", "nowhere"):
            self.assertIsNone(self.find(query), query)

    def test_all_words_required_across_messages(self):
        self.assertIsNotNone(self.find("needle deepseek"))
        self.assertIsNone(self.find("needle nowhere"))
        self.assertIsNone(self.find("deepseek secretinoutput"))

    def test_word_first_seen_in_tool_output_then_in_message(self):
        path = self.write(
            [
                user([{"type": "tool_result", "content": "repeat in the output"}]),
                '{"type":"api-request","params":{"text":"repeat in the log"}}',
                assistant("m1", text="here is the repeat in the answer"),
                user("and a tail"),
            ]
        )
        self.assertEqual(si.search_file(path, ["repeat"]), "Claude: here is the repeat in the answer")
        self.assertEqual(si.search_file(path, ["tail", "repeat"]), "Claude: here is the repeat in the answer")
        self.assertEqual(si.search_file(path, ["tail"]), "You: and a tail")

    def test_search_all_with_executor(self):
        import concurrent.futures

        paths = {SID: self.path()}
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(si.search_all(paths, "needle", pool)), [SID])

        class Broken:
            def map(self, *args, **kwargs):
                raise RuntimeError("pool died")

        self.assertEqual(list(si.search_all(paths, "needle", Broken())), [SID])

    def test_a_transcript_in_another_alphabet_is_read_whole(self):
        # Cyrillic on purpose: the title, the first message and the search texts are the file's letters, not "?"
        s = si.scan_session(self.write([user("Почини фильтры"), {"type": "custom-title", "customTitle": "Каталог"}]))
        self.assertEqual((s["texts"], si.title_of(s)[0]), (["Почини фильтры"], "Каталог"))

    def test_line_torn_inside_a_letter_does_not_hide_the_rest(self):
        # a Cyrillic letter on purpose: it is two bytes, and a file still being written can end between them
        path = self.write([user("kept words")])
        line = json.dumps(assistant("m1", text="Ж"), ensure_ascii=False).encode("utf-8")
        with open(path, "ab") as f:
            f.write(line[: line.index("Ж".encode("utf-8")) + 1])
        self.assertEqual(si.scan_session(path)["texts"], ["kept words"])
        self.assertEqual([i["text"] for i in si.read_transcript(path)["items"]], ["kept words"])
        self.assertEqual(si.search_file(path, ["kept"]), "You: kept words")

    def test_escaped_characters_and_snippet_whitespace(self):
        hit = self.find('"quotes"')
        self.assertIn('Second line with "quotes"', hit)
        self.assertNotIn("\n", hit)

    def test_search_all(self):
        path = self.path()
        other = self.write([user("something else")], sid="99999999-2222-3333-4444-555555555555")
        paths = {SID: path, "other": other, "gone": os.path.join(self.tmp, "missing.jsonl")}
        self.assertEqual(list(si.search_all(paths, "NEEDLE")), [SID])
        self.assertEqual(si.search_all(paths, "   "), {})


class PhraseSearchTest(Base):
    """A quoted part of the query is one phrase; bare words stay separate (the session needs every one somewhere)."""

    def test_parse_query(self):
        self.assertEqual(si.parse_query('The "Basket’s  own\neffect" x'), ["the", "basket's own effect", "x"])
        self.assertEqual(si.parse_query('"a b'), ["a", "b"])  # a stray quote is ignored
        self.assertEqual(si.parse_query('"   " ""  '), [])
        self.assertEqual(si.parse_query("   "), [])

    def scattered(self):
        return self.write([
            user("the basket’s gain is small"),
            assistant("m1", text="the model has its own big effect on this"),
        ])

    def test_bare_words_match_when_scattered(self):
        self.assertIsNotNone(si.search_file(self.scattered(), si.parse_query("the basket's own effect")))

    def test_phrase_needs_the_words_together(self):
        self.assertIsNone(si.search_file(self.scattered(), si.parse_query('"the basket\'s own effect"')))
        self.assertIsNone(si.search_file(self.scattered(), si.parse_query('"own effect"')))

    def test_phrase_ignores_case_curly_apostrophe_and_line_breaks(self):
        path = self.write([user("x"), assistant("m1", text="Then The Basket’s  own\neffect shows.")])
        hit = si.search_file(path, si.parse_query('"the basket\'s own effect"'))
        self.assertEqual(hit, "Claude: Then The Basket’s own effect shows.")

    def test_phrase_and_word_together(self):
        path = self.write([user("alpha"), assistant("m1", text="the basket's own effect")])
        self.assertIsNotNone(si.search_file(path, si.parse_query('"own effect" alpha')))
        self.assertIsNone(si.search_file(path, si.parse_query('"own effect" beta')))

    def test_phrase_in_tool_output_does_not_count(self):
        path = self.write([user([{"type": "tool_result", "content": "the basket's own effect"}]), user("other")])
        self.assertIsNone(si.search_file(path, si.parse_query('"own effect"')))

    def test_search_all_takes_the_query_string(self):
        paths = {SID: self.scattered()}
        self.assertEqual(list(si.search_all(paths, "the basket's own effect")), [SID])
        self.assertEqual(si.search_all(paths, '"the basket\'s own effect"'), {})


class ApostropheTermTest(Base):
    """A lone apostrophe crashed the search, and a word with one was walked by a common piece."""

    def test_lone_apostrophe_is_a_term_that_does_not_crash(self):
        path = self.write([user("it’s here"), assistant("m1", text="rock ' roll")])
        for q in ("'", "’", '"\' \'"', "rock ' roll"):
            si.search_file(path, si.parse_query(q))  # must not raise
        self.assertIsNotNone(si.search_file(path, si.parse_query("'")))
        other = self.write([user("no mark")], sid="99999999-2222-3333-4444-555555555555")
        self.assertIsNone(si.search_file(other, si.parse_query("'")))
        self.assertEqual(list(si.search_all({SID: path}, "rock ' roll")), [SID])

    def test_word_with_apostrophe_is_looked_for_whole_in_both_spellings(self):
        # "user" alone is on every line of a transcript ("type":"user"); the walk must use the whole word
        self.assertEqual(si._pieces("user's"), ["user's"])
        self.assertEqual(si._needles("user's"), {b"user's", "user’s".encode(), "user‘s".encode()})
        path = self.write([user("the User’s own")])
        self.assertIsNotNone(si.search_file(path, si.parse_query("user's")))

    def test_many_apostrophes_do_not_explode(self):
        self.assertEqual(si._pieces("abc'def'ghi'jkl mno"), ["abc", "def", "ghi", "jkl", "mno"])  # 3 apostrophes: split
        self.assertEqual(si._pieces("abc'def'ghi mno"), ["abc'def'ghi", "mno"])  # 2: kept, 9 spellings
        self.assertEqual(len(si._needles("abc'def'ghi")), 9)


class HitNormalisationTest(Base):
    def test_hit_found_only_through_curly_apostrophe_and_line_break(self):
        path = self.write([user("filler"), assistant("m1", text="Then the basket’s own\neffect here"), user("tail")])
        self.assertEqual(si.read_transcript(path, terms=["basket's own effect"])["hit"], 1)


class FindHitTest(Base):
    """read_transcript(terms=...) reports which message to scroll to and loads back to it."""

    def lines(self):
        return [
            user("question about the basket"),  # 0: one term
            assistant("m1", text="the basket's own effect is measured"),  # 1: both terms
            user("filler a"), assistant("m2", text="filler b"), user("filler c"), assistant("m3", text="filler d"),  # 2..5
        ]

    def test_hit_is_loaded_even_when_older_than_the_tail(self):
        path = self.write(self.lines())
        t = si.read_transcript(path, limit=2, terms=["basket", "own effect"])
        self.assertEqual(t["hit"], 1)
        self.assertEqual(t["start"], 1)
        self.assertEqual(t["items"][0]["text"], "the basket's own effect is measured")
        self.assertEqual(len(t["items"]), 5)

    def test_message_with_most_terms_wins_then_the_earliest(self):
        path = self.write(self.lines())
        self.assertEqual(si.read_transcript(path, terms=["basket", "own effect"])["hit"], 1)
        self.assertEqual(si.read_transcript(path, terms=["basket"])["hit"], 0)
        self.assertEqual(si.read_transcript(path, terms=["basket", "nothere"])["hit"], 0)

    def test_no_hit(self):
        path = self.write(self.lines())
        t = si.read_transcript(path, limit=2, terms=["nothere"])
        self.assertIsNone(t["hit"])
        self.assertEqual(t["start"], 4)

    def test_tool_lines_never_hit(self):
        a = assistant("m1", text="x")
        a["message"]["content"].append({"type": "tool_use", "name": "Bash", "input": {"command": "grep needle"}})
        path = self.write([user("q"), a])
        self.assertIsNone(si.read_transcript(path, terms=["needle"])["hit"])

    def test_without_terms_nothing_changes(self):
        path = self.write(self.lines())
        t = si.read_transcript(path, limit=2)
        self.assertNotIn("hit", t)
        self.assertEqual(t["start"], 4)

    def test_paging_back_ignores_terms(self):
        path = self.write(self.lines())
        self.assertNotIn("hit", si.read_transcript(path, before=4, limit=2, terms=["basket"]))


class OpenFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.file = os.path.join(self.tmp, "AB test assignment.md")
        open(self.file, "w").close()
        patcher = mock.patch.object(server.os, "startfile", create=True)
        self.startfile = patcher.start()
        self.addCleanup(patcher.stop)

    def test_percent_encoded_link(self):
        server.open_file({"cwd": "C:\\elsewhere"}, self.file.replace(" ", "%20") + ":12")
        self.startfile.assert_called_once_with(os.path.normpath(self.file))

    def test_percent_encoded_relative_link(self):
        server.open_file({"cwd": self.tmp}, "AB%20test%20assignment.md")
        self.startfile.assert_called_once_with(os.path.normpath(self.file))

    def test_missing_file(self):
        with self.assertRaises(server.ActionError):
            server.open_file({"cwd": self.tmp}, "no%20such.md")
        self.startfile.assert_not_called()

    def test_t3code_link_goes_to_the_os_handler_whole(self):
        # T3 Code registers the t3code:// scheme; the link is handed over as it is, never resolved as a path
        link = "t3code://v2/12345678-1234-4123-8123-123456789abc/mcp:launch:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        server.open_file({"cwd": self.tmp}, link)
        self.startfile.assert_called_once_with(link)

    def test_t3_thread_link_never_reaches_the_os_or_a_browser(self):
        # the page asks /api/thread-link for these and opens the session in its own tab
        with mock.patch.object(server.webbrowser, "open") as browser:
            with self.assertRaises(server.ActionError):
                server.open_file({"cwd": self.tmp}, "t3-thread://v2/x/mcp:launch:abc")
        browser.assert_not_called()
        self.startfile.assert_not_called()

    def test_unknown_scheme_never_reaches_the_os(self):
        with self.assertRaises(server.ActionError):
            server.open_file({"cwd": self.tmp}, "calc://x")
        self.startfile.assert_not_called()


class OpenFileTypeTest(unittest.TestCase):
    """Only types that are read, not run, go to their program; anything else is shown in Explorer."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for target in ((server.os, "startfile"), (server.subprocess, "Popen")):
            patcher = mock.patch.object(*target, create=True)
            setattr(self, target[1], patcher.start())
            self.addCleanup(patcher.stop)

    def make(self, name):
        path = os.path.join(self.tmp, name)
        open(path, "w").close()
        return path

    def open(self, ref):
        self.startfile.reset_mock()
        self.Popen.reset_mock()
        return server.open_file({"cwd": self.tmp}, ref)

    def test_documents_code_and_pictures_open_in_their_program(self):
        for name in ("a.md", "b.TXT", "c.json", "d.pdf", "e.png", "f.html", "g.go", "h.docx", "i.csv"):
            path = self.make(name)
            with self.subTest(name):
                self.open(name)
                self.startfile.assert_called_once_with(path)
                self.Popen.assert_not_called()

    def test_anything_that_could_run_is_only_shown_in_explorer(self):
        for name in ("a.exe", "b.url", "c.msc", "d.cpl", "e.pif", "f.vbe", "g.jse", "h.wsh", "i.chm",
                     "j.appref-ms", "k.py", "l.ps1", "m.js", "n.JAR", "o.xlsm", "p.docm", "q.something", "noext",
                     "r.jsx"):  # Adobe programs run .jsx on a double click
            path = self.make(name)
            with self.subTest(name):
                message = self.open(name)
                self.startfile.assert_not_called()
                self.Popen.assert_called_once_with(f'explorer /select,"{path}"')
                self.assertIn(path, message)

    def test_a_link_to_a_network_path_is_refused_before_anything_touches_it(self):
        """Even asking whether \\\\host\\share exists connects to that host and hands it the user's sign-in."""
        asked, real = [], os.path.exists

        def exists(path):
            asked.append(path)
            return True if path.startswith("\\\\") else real(path)

        for ref in ("//evil.example/share/a.md", "\\\\evil.example\\share\\a.md", "file://///evil.example/share/a.md",
                    "\\\\?\\UNC\\evil.example\\share\\a.md", "\\\\.\\pipe\\x.md", "%5C%5Cevil.example%5Cshare%5Ca.md",
                    "\\??\\UNC\\evil.example\\share\\a.md"):
            del asked[:]
            with self.subTest(ref), mock.patch.object(server.os.path, "exists", exists):
                with self.assertRaises(server.ActionError):
                    self.open(ref)
                self.assertEqual([p for p in asked if p.startswith("\\\\") or "??" in p], [])
                self.startfile.assert_not_called()
                self.Popen.assert_not_called()

    def test_a_session_that_works_on_a_share_opens_the_files_on_it(self):
        with mock.patch.object(server.os.path, "exists", return_value=True), \
                mock.patch.object(server.os.path, "isdir", return_value=False):
            server.open_file({"cwd": "\\\\nas\\work\\project"}, "docs/a.md")
            self.startfile.assert_called_once_with("\\\\nas\\work\\project\\docs\\a.md")
            with self.assertRaises(server.ActionError):
                server.open_file({"cwd": "\\\\nas\\work\\project"}, "//other/work/a.md")

    def test_a_name_windows_reads_differently_does_not_slip_through(self):
        self.make("a.exe")
        with self.subTest("a.exe."):  # Windows drops the trailing dot and would run a.exe
            self.open("a.exe.")
            self.startfile.assert_not_called()
        for ref in ("a.exe::$DATA", "a.exe:notes.txt"):  # a stream of a file, not a file of the folder
            with self.subTest(ref):
                with mock.patch.object(server.os.path, "exists", return_value=True), \
                        self.assertRaises(server.ActionError):
                    self.open(ref)
                self.startfile.assert_not_called()
                self.Popen.assert_not_called()

    def test_a_folder_opens(self):
        folder = os.path.join(self.tmp, "sub.exe")  # a folder's name says nothing about what runs
        os.mkdir(folder)
        self.open("sub.exe")
        self.startfile.assert_called_once_with(folder)


class ThreadSessionTest(unittest.TestCase):
    def test_thread_gives_its_session(self):
        sid = "11111111-1111-4111-8111-111111111111"
        with mock.patch.object(server.t3, "session_of_thread", return_value=sid) as look:
            self.assertEqual(server.thread_session("t3-thread://v2/12345678-1234-4123-8123-123456789abc/mcp:launch:abc"), sid)
        look.assert_called_once_with("mcp:launch:abc")

    def test_thread_not_started_says_so(self):
        with mock.patch.object(server.t3, "session_of_thread", return_value=None):
            with self.assertRaises(server.ActionError):
                server.thread_session("t3-thread://v2/x/mcp:launch:new")

    def test_not_a_thread_link(self):
        with self.assertRaises(server.ActionError):
            server.thread_session("file.md")


class HideTest(unittest.TestCase):
    """Hide/restore with "and in Desktop": the archive flag goes into the session's record in every Desktop account."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.recs = {}
        for acc in ("current", "other"):  # the account Desktop is logged into, and one it is not
            path = os.path.join(self.tmp, f"local_{acc}.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"cliSessionId": SID, "title": "T", "isArchived": False, "keep": acc}, f)
            self.recs[acc] = path
        desktop = [{"account": "a-" + acc, "org": "o-" + acc, "path": p, "archived": False} for acc, p in self.recs.items()]
        rows = {SID: {"id": SID, "desktop": desktop}, "bare": {"id": "bare", "desktop": []}}
        for target, value in ((server, "HIDDEN"), (server.State, "rows"), (server.State, "meta"), (server, "rebuild")):
            new = {"HIDDEN": os.path.join(self.tmp, "hidden.json"), "rows": rows,
                   "meta": {"desktop": {"account": "a-current", "org": "o-current"}}, "rebuild": lambda: None}[value]
            patcher = mock.patch.object(target, value, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def archived(self):
        out = {}
        for acc, path in self.recs.items():
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["keep"], acc)  # the rest of the record is left as it was
            out[acc] = data["isArchived"]
        return out

    def test_archives_and_restores_in_every_account(self):
        server.set_hidden([SID, "bare"], True, True)
        self.assertEqual(self.archived(), {"current": True, "other": True})
        self.assertEqual(set(server.load_hidden()), {"bare", SID})
        server.set_hidden([SID], False, True)
        self.assertEqual(self.archived(), {"current": False, "other": False})
        self.assertEqual(list(server.load_hidden()), ["bare"])

    def archive_by_hand(self, acc):
        with open(self.recs[acc], "w", encoding="utf-8") as f:
            json.dump({"cliSessionId": SID, "title": "T", "isArchived": True, "keep": acc}, f)

    def test_undo_restores_only_what_the_action_changed(self):
        self.archive_by_hand("other")  # archived in Desktop before the session was hidden here
        _, changed = server.set_hidden([SID], True, True)
        self.assertEqual(changed, {"hidden": [SID], "records": [[SID, "a-current", "o-current"]]})
        _, back = server.set_hidden([], False, True, undo=changed)
        self.assertEqual(self.archived(), {"current": False, "other": True})
        self.assertEqual(server.load_hidden(), {})
        server.set_hidden([], True, True, undo=back)  # «undo» of the undo
        self.assertEqual(self.archived(), {"current": True, "other": True})
        self.assertEqual(list(server.load_hidden()), [SID])

    def test_undo_keeps_a_session_that_was_hidden_before(self):
        server.set_hidden([SID], True, False)
        _, changed = server.set_hidden([SID, "bare"], True, True)
        self.assertEqual(changed["hidden"], ["bare"])
        server.set_hidden([], False, True, undo=changed)
        self.assertEqual(list(server.load_hidden()), [SID])
        self.assertEqual(self.archived(), {"current": False, "other": False})

    def test_undo_ignores_a_record_the_session_does_not_have(self):
        server.set_hidden([SID], False, True, undo={"hidden": ["nobody"], "records": [[SID, "a-x", "o-x"], "junk"]})
        self.assertEqual(self.archived(), {"current": False, "other": False})

    def test_a_record_that_cannot_be_changed_does_not_lose_the_rest_of_the_action(self):
        """Desktop rewrites one record: the session is still hidden, and the undo knows what was archived."""
        self.addCleanup(setattr, server.LANG, "code", getattr(server.LANG, "code", "en"))
        server.LANG.code = "en"
        with open(self.recs["other"], "w", encoding="utf-8") as f:
            f.write('{"cliSessionId": "half')
        message, changed = server.set_hidden([SID], True, True)
        self.assertEqual(changed, {"hidden": [SID], "records": [[SID, "a-current", "o-current"]]})
        self.assertEqual(list(server.load_hidden()), [SID])
        self.assertIn("could not be changed: 1", message)

    def test_without_desktop_records_are_untouched(self):
        server.set_hidden([SID], True, False)
        self.assertEqual(self.archived(), {"current": False, "other": False})
        self.assertEqual(list(server.load_hidden()), [SID])


if __name__ == "__main__":
    unittest.main()
