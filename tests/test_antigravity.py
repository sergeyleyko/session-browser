"""Antigravity session adapter: discovery, deduplication, scanning, caching, reading, and search."""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from sessionbrowser import antigravity as ag

SID_APP = "11111111-1111-4111-8111-111111111111"
SID_T3 = "22222222-2222-4222-8222-222222222222"
SID_SUB = "33333333-3333-4333-8333-333333333333"
SID_OLD = "44444444-4444-4444-8444-444444444444"
SID_ORPHAN = "55555555-5555-4555-8555-555555555555"
SID_PROBE = "66666666-6666-4666-8666-666666666666"
SID_CLI = "77777777-7777-4777-8777-777777777777"


def make_summary_db(root, rows=(), fts_rows=()):
    """Create a minimal conversation_summaries.db inside `root`."""
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, "conversation_summaries.db")
    if os.path.exists(path):
        os.unlink(path)
    db = sqlite3.connect(path)
    try:
        db.execute("""
            CREATE TABLE conversation_summaries (
                conversation_id text PRIMARY KEY,
                title text NOT NULL DEFAULT '',
                preview text NOT NULL DEFAULT '',
                step_count integer NOT NULL DEFAULT 0,
                last_modified_time datetime NOT NULL,
                workspace_uris text NOT NULL,
                status text NOT NULL DEFAULT '',
                source text NOT NULL DEFAULT '',
                project_id text NOT NULL DEFAULT '',
                agent_name text NOT NULL DEFAULT '',
                parent_conversation_id text NOT NULL DEFAULT '',
                nesting_depth integer NOT NULL DEFAULT 0,
                last_user_input_time datetime NOT NULL DEFAULT ''
            )
        """)
        db.execute("""
            CREATE TABLE conversations_fts (
                conversation_id,
                chunk_index,
                user_step_byte_offsets,
                agent_step_byte_offsets,
                title,
                user_body,
                agent_body
            )
        """)
        for r in rows:
            db.execute(
                """INSERT INTO conversation_summaries
                   (conversation_id, title, preview, step_count, last_modified_time,
                    workspace_uris, status, parent_conversation_id, last_user_input_time)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    r["id"],
                    r.get("title", ""),
                    r.get("preview", ""),
                    r.get("step_count", 0),
                    r.get("last_modified_time", "2026-12-19 20:00:00+00:00"),
                    json.dumps(r.get("workspace_uris", [])),
                    r.get("status", "CASCADE_RUN_STATUS_IDLE"),
                    r.get("parent", ""),
                    r.get("last_user_input_time", ""),
                ),
            )
        for fr in fts_rows:
            db.execute(
                """INSERT INTO conversations_fts
                   (conversation_id, chunk_index, user_step_byte_offsets, agent_step_byte_offsets,
                    title, user_body, agent_body)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    fr["id"],
                    fr.get("chunk_index", 0),
                    fr.get("user_offsets"),
                    fr.get("agent_offsets"),
                    fr.get("title", ""),
                    fr.get("user_body", ""),
                    fr.get("agent_body", ""),
                ),
            )
        db.commit()
    finally:
        db.close()
    return path


def write_transcript(root, cid, events, name="transcript.jsonl"):
    log_dir = os.path.join(root, "brain", cid, ".system_generated", "logs")
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, name)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return path


def make_conv_db(root, cid):
    d = os.path.join(root, "conversations")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, cid + ".db")
    with open(path, "wb") as f:
        f.write(b"fake")
    return path


class HelpersTest(unittest.TestCase):
    def test_uri_to_path_windows_and_posix(self):
        self.assertEqual(ag.uri_to_path("file:///d%3A/dev/session-browser"), "D:\\dev\\session-browser")
        self.assertEqual(ag.uri_to_path("file:///D:/My%20Projects/app"), "D:\\My Projects\\app")
        self.assertEqual(ag.uri_to_path("file:///home/user/repo"), "/home/user/repo")
        self.assertIsNone(ag.uri_to_path("https://example.com/x"))
        self.assertIsNone(ag.uri_to_path(""))

    def test_parse_ts_ms_handles_7_digit_fraction_and_sentinel(self):
        ms = ag.parse_ts_ms("2026-12-19 20:16:50.9412457+00:00")
        self.assertIsInstance(ms, int)
        self.assertEqual(ms, ag.parse_ts_ms("2026-12-19T20:16:50.941245Z"))
        self.assertEqual(ms, ag.parse_ts_ms("2026-12-19T20:16:50.941Z"))
        self.assertIsNone(ag.parse_ts_ms("0001-01-01 00:00:00+00:00"))
        self.assertIsNone(ag.parse_ts_ms(""))
        self.assertIsNone(ag.parse_ts_ms(None))

    def test_clean_user_text_extracts_request_and_strips_metadata(self):
        wrapped = (
            "<USER_REQUEST>\nHello world\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nlocal time: 2026-12-20\n</ADDITIONAL_METADATA>\n"
            "<USER_SETTINGS_CHANGE>\nchanged model\n</USER_SETTINGS_CHANGE>"
        )
        self.assertEqual(ag.clean_user_text(wrapped), "Hello world")
        plain = "Direct text\n<ADDITIONAL_METADATA>\nfoo\n</ADDITIONAL_METADATA>"
        self.assertEqual(ag.clean_user_text(plain), "Direct text")
        self.assertEqual(ag.clean_user_text("<ADDITIONAL_METADATA>only meta</ADDITIONAL_METADATA>"), "")

    def test_tool_line_unwraps_json_quoted_args(self):
        tc = {"name": "read_file", "args": {"Path": '"d:\\\\dev\\\\foo.py"'}}
        self.assertEqual(ag.tool_line(tc), r"read_file: d:\dev\foo.py")
        tc2 = {"name": "run_command", "args": {"CommandLine": '"echo hello\\nworld"'}}
        self.assertEqual(ag.tool_line(tc2), "run_command: echo hello world")
        tc3 = {"name": "update_focus", "args": {}}
        self.assertEqual(ag.tool_line(tc3), "update_focus")

    def test_default_roots_honors_override_and_t3_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = os.path.join(tmp, "ag1")
            b = os.path.join(tmp, "ag2")
            os.makedirs(a)
            os.makedirs(b)
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_DATA_DIR": f"{a},{b}"}, clear=False):
                roots = ag.default_roots(home=tmp, t3_home=tmp)
            self.assertEqual([p for _, _, p in roots], [os.path.realpath(a), os.path.realpath(b)])

        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, "home")
            t3h = os.path.join(tmp, "t3")
            app_dir = os.path.join(home, ".gemini", "antigravity")
            cli_dir = os.path.join(home, ".gemini", "antigravity-cli")
            t3_acp = os.path.join(t3h, "userdata", "providers", "antigravity", "abc123", "antigravity-acp")
            for d in (app_dir, cli_dir, t3_acp):
                os.makedirs(d)
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_DATA_DIR": ""}, clear=False):
                roots = ag.default_roots(home=home, t3_home=t3h)
            surfaces = {surf: os.path.normcase(p) for _, surf, p in roots}
            self.assertEqual(surfaces["app"], os.path.normcase(os.path.realpath(app_dir)))
            self.assertEqual(surfaces["cli"], os.path.normcase(os.path.realpath(cli_dir)))
            self.assertEqual(surfaces["t3"], os.path.normcase(os.path.realpath(t3_acp)))


class DiscoveryAndIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app_root = os.path.join(self.tmp.name, "ag_app")
        self.cli_root = os.path.join(self.tmp.name, "ag_cli")
        self.t3_root = os.path.join(self.tmp.name, "t3_acp")
        self.cache = os.path.join(self.tmp.name, "cache", "ag.json")
        self.roots = [
            ("Antigravity App", "app", self.app_root),
            ("Antigravity CLI", "cli", self.cli_root),
            ("T3 · Antigravity", "t3", self.t3_root),
        ]

    def test_dedup_prefers_native_root_and_skips_probe_and_subagents(self):
        # App session has summary + transcript in app_root, AND a mirrored summary in t3_root
        make_summary_db(self.app_root, [
            {"id": SID_APP, "title": "App Session", "step_count": 10, "workspace_uris": ["file:///d%3A/dev/proj"]},
            {"id": SID_SUB, "title": "Child", "step_count": 3, "parent": SID_APP},
        ])
        write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:05Z", "model": "gemini-4-neon-high",
             "input_tokens": 100, "cache_read_tokens": 20, "output_tokens": 30, "content": "hello"},
        ])
        # T3 root mirrors SID_APP (no transcript in t3_root), owns SID_T3, and has a 0-step year-0001 probe
        make_summary_db(self.t3_root, [
            {"id": SID_APP, "title": "App Session", "step_count": 10, "workspace_uris": ["file:///d%3A/dev/proj"]},
            {"id": SID_T3, "title": "T3 Session", "step_count": 5, "workspace_uris": ["file:///d%3A/dev/shop"]},
            {"id": SID_PROBE, "title": "", "step_count": 0, "last_modified_time": "0001-01-01 00:00:00+00:00"},
        ])
        make_conv_db(self.t3_root, SID_T3)
        write_transcript(self.t3_root, SID_T3, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:10:00Z", "content": "<USER_REQUEST>\nt3 hi\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:10:02Z", "model": "gemini-4-hydrogen",
             "input_tokens": 50, "cache_read_tokens": 10, "output_tokens": 15, "content": "t3 reply"},
        ])
        # Unindexed orphan transcript in CLI root
        write_transcript(self.cli_root, SID_ORPHAN, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T19:00:00Z", "content": "<USER_REQUEST>\ncli prompt\n</USER_REQUEST>"},
        ])

        sessions, scanned = ag.load_index(roots=self.roots, cache_path=self.cache)
        by_id = {s["id"]: s for s in sessions}
        self.assertEqual(set(by_id), {SID_APP, SID_T3, SID_ORPHAN})
        self.assertEqual(scanned, 3)

        self.assertEqual(by_id[SID_APP]["entrypoints"], ["Antigravity App"])
        self.assertEqual(by_id[SID_APP]["ag_surface"], "app")
        self.assertEqual(by_id[SID_APP]["subagents"], 1)
        self.assertEqual(by_id[SID_APP]["source"], "antigravity")

        self.assertEqual(by_id[SID_T3]["entrypoints"], ["T3 · Antigravity"])
        self.assertEqual(by_id[SID_T3]["ag_surface"], "t3")
        self.assertEqual(by_id[SID_T3]["cwd"], "D:\\dev\\shop")

        self.assertEqual(by_id[SID_ORPHAN]["entrypoints"], ["Antigravity CLI"])
        self.assertEqual(by_id[SID_ORPHAN]["ag_surface"], "cli")
        self.assertEqual(by_id[SID_ORPHAN]["first"], "cli prompt")

        # Second load hits cache (0 re-scanned)
        _, scanned2 = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(scanned2, 0)

        # Updating summary title invalidates cache entry
        make_summary_db(self.t3_root, [
            {"id": SID_T3, "title": "Renamed T3", "step_count": 5, "workspace_uris": ["file:///d%3A/dev/shop"]},
        ])
        sessions3, scanned3 = ag.load_index(roots=self.roots, cache_path=self.cache)
        by_id3 = {s["id"]: s for s in sessions3}
        self.assertEqual(by_id3[SID_T3]["ai_title"], "Renamed T3")
        self.assertGreaterEqual(scanned3, 1)

    def test_prefers_transcript_full_and_aggregates_tokens(self):
        make_summary_db(self.app_root, [
            {"id": SID_APP, "title": "Full Test", "step_count": 4, "workspace_uris": ["file:///d%3A/dev/repo"]},
        ])
        write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nask\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:02Z", "model": "gemini-4-neon-high",
             "input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20, "content": "short"},
        ], name="transcript.jsonl")
        full_path = write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nask\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:02Z", "model": "gemini-4-neon-high",
             "input_tokens": 100, "cache_read_tokens": 50, "output_tokens": 20, "tool_calls": [{"name": "read_file", "args": {"Path": '"a.py"'}}]},
            {"step_index": 2, "type": "GENERIC", "created_at": "2026-12-19T20:00:03Z", "content": "SECRET_TOOL_OUTPUT"},
            {"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:04Z", "model": "gemini-4-hydrogen",
             "input_tokens": 200, "cache_read_tokens": 100, "output_tokens": 40, "thinking": "SECRET_THINKING", "content": "full answer text"},
        ], name="transcript_full.jsonl")

        sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        s = sessions[0]
        self.assertEqual(s["path"], full_path)
        self.assertEqual(s["n_user"], 1)
        self.assertEqual(s["n_assistant"], 2)
        self.assertEqual(s["tok"], {"in": 300, "cache_read": 150, "cache_write": 0, "out": 60})
        self.assertEqual(s["out_tokens"], 60)
        self.assertEqual(s["ctx_tokens"], 340)
        self.assertEqual(s["ctx_kinds"], {"in": 200, "cache_read": 100, "cache_write": 0, "out": 40})
        self.assertEqual(dict(s["models"]), {"gemini-4-neon-high": 1, "gemini-4-hydrogen": 1})
        self.assertEqual(s["tok_by_model"]["gemini-4-hydrogen"], {"in": 200, "cache_read": 100, "cache_write": 0, "out": 40})

        # read_transcript merges tool calls, exposes outline, emits assistant text before tool calls, and hides tool output/thinking
        tr = ag.read_transcript(full_path, limit=10)
        self.assertEqual([it["role"] for it in tr["items"]], ["user", "tool", "assistant"])
        self.assertEqual(tr["items"][1]["text"], "read_file: a.py")
        self.assertEqual(tr["items"][2]["text"], "full answer text")
        self.assertEqual(len(tr["outline"]), 1)
        self.assertEqual(tr["outline"][0]["text"], "ask")

        # search ignores GENERIC tool outputs and thinking, finds real messages
        self.assertIsNone(ag.search_session(s, ["secret_tool_output"]))
        self.assertIsNone(ag.search_session(s, ["secret_thinking"]))
        snip = ag.search_session(s, ["full answer"])
        self.assertIsNotNone(snip)
        self.assertTrue(snip.startswith("Antigravity: "))
        usnip = ag.search_session(s, ["ask"])
        self.assertTrue(usnip.startswith("You: "))

    def legacy(self):
        """A .pb-only session: its messages exist only in the summaries database."""
        body = "hello"
        make_summary_db(self.app_root, [{"id": SID_OLD, "title": "Legacy PB", "step_count": 2}],
                        [{"id": SID_OLD, "chunk_index": 0, "user_offsets": json.dumps([[0, 0]]).encode(),
                          "agent_offsets": b"[]", "user_body": body, "agent_body": ""}])
        return os.path.join(self.app_root, "conversation_summaries.db")

    def messages_busy(self):
        """Reading the messages meets a locked database, while the list of summaries is still readable."""
        real = ag._open_ro

        class Busy:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, *args):
                if "conversations_fts" in sql:
                    raise sqlite3.OperationalError("database is locked")
                return self.db.execute(sql, *args)

            def close(self):
                self.db.close()

        return mock.patch.object(ag, "_open_ro", lambda path: Busy(real(path)))

    def test_messages_that_cannot_be_read_are_not_cached_as_none(self):
        self.legacy()
        with self.messages_busy():
            sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(sessions, [])
        sessions, scanned = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(([s["n_user"] for s in sessions], scanned), ([1], 1))

    def test_a_busy_database_keeps_what_was_read_before(self):
        db = self.legacy()
        ag.load_index(roots=self.roots, cache_path=self.cache)
        with sqlite3.connect(db) as c:  # the session moved on: its cache entry is out of date
            c.execute("UPDATE conversation_summaries SET step_count = 3")
        c.close()
        with self.messages_busy():
            sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual([s["n_user"] for s in sessions], [1])
        _, scanned = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(scanned, 1)  # still read again once it can be

    def test_database_without_a_message_table_is_not_a_failure(self):
        db = self.legacy()
        c = sqlite3.connect(db)
        c.execute("DROP TABLE conversations_fts")
        c.commit()
        c.close()
        sessions, scanned = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(([s["n_user"] for s in sessions], scanned), ([0], 1))
        self.assertEqual(ag.load_index(roots=self.roots, cache_path=self.cache)[1], 0)

    def test_busy_database_shows_an_empty_transcript_not_an_error(self):
        db = self.legacy()
        with self.messages_busy():
            self.assertEqual(ag.read_transcript(db, session_id=SID_OLD)["items"], [])

    def test_fts_fallback_for_legacy_pb_session_without_transcript(self):
        # Cyrillic on purpose: the offsets are in bytes, so a letter must take more than one for a mix-up to show
        user_body = "привет как дела\nвторой вопрос"
        agent_body = "всё хорошо\nотвечаю на второй"
        u_bytes = user_body.encode("utf-8")
        a_bytes = agent_body.encode("utf-8")
        u_off = json.dumps([[0, 0], [2, len("привет как дела\n".encode("utf-8"))]]).encode("utf-8")
        a_off = json.dumps([[1, 0], [3, len("всё хорошо\n".encode("utf-8"))]]).encode("utf-8")
        make_summary_db(
            self.app_root,
            [{"id": SID_OLD, "title": "Legacy PB", "step_count": 4, "workspace_uris": ["file:///d%3A/dev/old"]}],
            [{"id": SID_OLD, "chunk_index": 0, "user_offsets": u_off, "agent_offsets": a_off,
              "user_body": user_body, "agent_body": agent_body}],
        )
        sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        s = sessions[0]
        self.assertEqual(s["id"], SID_OLD)
        self.assertEqual(s["n_user"], 2)
        self.assertEqual(s["n_assistant"], 2)
        self.assertEqual(s["first"], "привет как дела")
        self.assertTrue(s["path"].endswith("conversation_summaries.db"))

        tr = ag.read_transcript(s["path"], session_id=SID_OLD, terms=["второй", "вопрос"])
        self.assertEqual([(it["role"], it["text"]) for it in tr["items"]], [
            ("user", "привет как дела"),
            ("assistant", "всё хорошо"),
            ("user", "второй вопрос"),
            ("assistant", "отвечаю на второй"),
        ])
        self.assertEqual(tr["hit"], 2)

        snip = ag.search_session(s, ["второй вопрос"])
        self.assertIsNotNone(snip)
        self.assertTrue(snip.startswith("You: "))

    def test_read_transcript_paging_and_find_hit(self):
        path = write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nfirst target phrase\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:01Z", "content": "one"},
            {"step_index": 2, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:02Z", "content": "<USER_REQUEST>\ntwo\n</USER_REQUEST>"},
            {"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:03Z", "content": "three"},
        ])
        tail = ag.read_transcript(path, limit=2)
        self.assertEqual(tail["start"], 2)
        self.assertEqual(tail["total"], 4)
        self.assertEqual([x["text"] for x in tail["items"]], ["two", "three"])

        earlier = ag.read_transcript(path, before=2, limit=2)
        self.assertEqual(earlier["start"], 0)
        self.assertEqual([x["text"] for x in earlier["items"]], ["first target phrase", "one"])

        hit = ag.read_transcript(path, limit=2, terms=["target phrase"])
        self.assertEqual(hit["hit"], 0)
        self.assertEqual(hit["start"], 0)
        self.assertEqual(len(hit["items"]), 4)

    def test_shared_summary_db_mtime_does_not_mark_old_session_live(self):
        # conversation_summaries.db is touched right now by another session, while SID_OLD ended in 2025
        make_summary_db(
            self.app_root,
            [{"id": SID_OLD, "title": "Old", "step_count": 2, "last_modified_time": "2025-11-26 08:00:00+00:00"}],
        )
        sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        s = sessions[0]
        self.assertEqual(s["mtime_ms"], ag.parse_ts_ms("2025-11-26 08:00:00+00:00"))

    def test_read_transcript_emits_assistant_content_before_tool_calls(self):
        path = write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\ngo\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:01Z",
             "content": "Checking file", "tool_calls": [{"name": "read_file", "args": {"Path": '"a.py"'}}]},
        ])
        tr = ag.read_transcript(path, limit=10)
        self.assertEqual([it["role"] for it in tr["items"]], ["user", "assistant", "tool"])

    def test_load_index_resolves_patched_cache_dynamically(self):
        write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>"},
        ])
        dyn_cache = os.path.join(self.tmp.name, "dyn_ag.json")
        with mock.patch.object(ag, "CACHE", dyn_cache):
            ag.load_index(roots=self.roots)
        self.assertTrue(os.path.isfile(dyn_cache))

    def test_mismatched_meta_tags_do_not_swallow_user_text(self):
        text = "<ADDITIONAL_METADATA>\nkeep me\n</SYSTEM_MESSAGE>"
        self.assertEqual(ag.clean_user_text(text), text)

    def test_non_uuid_conversation_id_and_bad_ints_are_handled_safely(self):
        make_summary_db(self.app_root, [
            {"id": "../escape;rm", "title": "Bad", "step_count": 1},
            {"id": SID_APP, "title": "Good", "step_count": "not-an-int"},
        ])
        write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:01Z",
             "input_tokens": "bad", "output_tokens": 5, "content": "ok"},
        ])
        sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual([s["id"] for s in sessions], [SID_APP])
        self.assertEqual(sessions[0]["out_tokens"], 5)

    def test_orphan_transcript_merges_summary_metadata_from_other_root(self):
        write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>"},
        ])
        make_summary_db(self.t3_root, [
            {"id": SID_APP, "title": "Merged Title", "step_count": 3, "workspace_uris": ["file:///d%3A/dev/merged"]},
        ])
        sessions, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["ai_title"], "Merged Title")
        self.assertEqual(sessions[0]["cwd"], "D:\\dev\\merged")

    def test_fts_only_cache_not_invalidated_by_unrelated_summary_db_touch(self):
        make_summary_db(self.app_root, [
            {"id": SID_OLD, "title": "Old", "step_count": 2, "last_modified_time": "2025-11-26 08:00:00+00:00"},
        ])
        _, scanned1 = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(scanned1, 1)
        # Touch the shared DB (simulating another active session updating it)
        db_path = os.path.join(self.app_root, "conversation_summaries.db")
        st = os.stat(db_path)
        os.utime(db_path, (st.st_atime + 60, st.st_mtime + 60))
        _, scanned2 = ag.load_index(roots=self.roots, cache_path=self.cache)
        self.assertEqual(scanned2, 0)

    def test_app_account_email_reads_valid_email_and_ignores_bad_files(self):
        appdata = os.path.join(self.tmp.name, "appdata")
        ag_dir = os.path.join(appdata, "Antigravity")
        self.assertIsNone(ag.app_account_email(appdata))
        os.makedirs(ag_dir)
        storage = os.path.join(ag_dir, "app_storage.json")
        with open(storage, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertIsNone(ag.app_account_email(appdata))
        with open(storage, "w", encoding="utf-8") as f:
            json.dump({"agy.onboarding.lastLoginUsername": "not-an-email"}, f)
        self.assertIsNone(ag.app_account_email(appdata))
        with open(storage, "w", encoding="utf-8") as f:
            json.dump({"agy.onboarding.lastLoginUsername": " User@Example.com "}, f)
        self.assertEqual(ag.app_account_email(appdata), "User@Example.com")

    def test_load_index_attaches_app_email_to_app_ide_and_t3_not_cli(self):
        ide_root = os.path.join(self.tmp.name, "ag_ide")
        roots = self.roots + [("Antigravity IDE", "ide", ide_root)]
        write_transcript(self.app_root, SID_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\na\n</USER_REQUEST>"},
        ])
        write_transcript(ide_root, SID_OLD, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\ni\n</USER_REQUEST>"},
        ])
        write_transcript(self.cli_root, SID_CLI, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nc\n</USER_REQUEST>"},
        ])
        write_transcript(self.t3_root, SID_T3, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z", "content": "<USER_REQUEST>\nt\n</USER_REQUEST>"},
        ])
        sessions, _ = ag.load_index(roots=roots, cache_path=self.cache, app_email="User@Example.com")
        by_id = {s["id"]: s for s in sessions}
        self.assertEqual((by_id[SID_APP]["email"], by_id[SID_APP]["account_src"]), ("User@Example.com", "app_storage.json"))
        self.assertEqual((by_id[SID_OLD]["email"], by_id[SID_OLD]["account_src"]), ("User@Example.com", "app_storage.json"))
        self.assertEqual((by_id[SID_T3]["email"], by_id[SID_T3]["account_src"]), ("User@Example.com", "app_storage.json"))
        self.assertIsNone(by_id[SID_CLI]["email"])


if __name__ == "__main__":
    unittest.main()
