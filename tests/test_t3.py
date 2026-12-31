"""T3 Code state of a Claude session: read from T3's own database, read-only, never raising."""
import json
import os
import sqlite3
import tempfile
import unittest

from sessionbrowser import status, t3

SID1 = "11111111-1111-4111-8111-111111111111"
SID2 = "22222222-2222-4222-8222-222222222222"
SID3 = "33333333-3333-4333-8333-333333333333"
SID4 = "44444444-4444-4444-8444-444444444444"
NOW = "2026-11-28T12:00:00.000Z"


def native(sid):
    return f"provider-thread:provider:claudeAgent:provider-instance:claudeAgent:native-thread:{sid}"


class FakeDb:
    """A temp file with the two tables of T3's statev2.sqlite that the reader uses."""

    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "statev2.sqlite")
        self.db = sqlite3.connect(self.path)
        self.db.execute("create table orchestration_v2_projection_threads (thread_id text primary key, updated_at text, deleted_at text, payload_json text)")
        self.db.execute("create table orchestration_v2_projection_provider_threads (provider_thread_id text primary key, thread_id text, provider text)")
        self.db.execute("create table orchestration_v2_projection_run_attempts (thread_id text, provider text, payload_json text)")

    def thread(self, tid, sid, updated="2026-11-27T10:00:00.000Z", deleted=None, provider="claudeAgent", provider_thread=None, **payload):
        payload.setdefault("id", tid)
        payload.setdefault("updatedAt", updated)
        self.db.execute("insert into orchestration_v2_projection_threads values (?,?,?,?)", (tid, updated, deleted, json.dumps(payload)))
        self.db.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)",
                        (provider_thread or native(sid), tid, provider))
        self.db.commit()

    def attempt(self, tid, sid, provider="claudeAgent", raw=None):
        self.db.execute("insert into orchestration_v2_projection_run_attempts values (?,?,?)",
                        (tid, provider, raw if raw is not None else json.dumps({"nativeThreadId": sid})))
        self.db.commit()

    def close(self):
        self.db.close()
        self.dir.cleanup()


class T3States(unittest.TestCase):
    def setUp(self):
        self.f = FakeDb()
        self.addCleanup(self.f.close)

    def states(self):
        self.f.db.commit()
        return t3.load_states(self.f.path, now=NOW)

    def test_unsettled_thread_is_active(self):
        self.f.thread("t1", SID1, settledOverride=None, settledAt=None)
        self.assertEqual(self.states(), {SID1: "active"})

    def test_settled_override_is_settled(self):
        self.f.thread("t1", SID1, settledOverride="settled", settledAt="2026-11-24T10:18:32.221Z")
        self.assertEqual(self.states()[SID1], "settled")

    def test_settled_at_alone_is_not_settled(self):
        # T3's sidebar looks at the override only; a settledAt left from an import does not move a thread there
        self.f.thread("t1", SID1, settledOverride=None, settledAt="2026-11-24T10:18:32.221Z")
        self.assertEqual(self.states()[SID1], "active")

    def test_snoozed_wins_over_settled_and_archived_over_snoozed(self):
        future = "2026-11-29T00:00:00.000Z"
        self.f.thread("t1", SID1, settledOverride="settled", snoozedUntil=future)
        self.f.thread("t2", SID2, settledOverride="settled", snoozedUntil=future, archivedAt="2026-11-25T10:00:00.000Z")
        got = self.states()
        self.assertEqual((got[SID1], got[SID2]), ("snoozed", "archived"))

    def test_a_snooze_that_is_not_a_string_costs_nothing(self):
        self.f.thread("t1", SID1, settledOverride="settled", snoozedUntil=1795900000000)
        self.assertEqual(self.states()[SID1], "settled")

    def test_live_thread_beats_a_newer_archived_duplicate(self):
        other = native(SID1).replace("provider-instance:claudeAgent", "provider-instance:claudeAgent2")
        self.f.thread("live", SID1, updated="2026-11-20T00:00:00.000Z")
        self.f.thread("dup", SID1, updated="2026-11-27T00:00:00.000Z", archivedAt="2026-11-27T00:00:00.000Z", provider_thread=other)
        self.assertEqual(self.states()[SID1], "active")

    def test_other_claude_provider_instances_count(self):
        self.f.thread("t1", SID1, provider="claudeAgent_claudedeepseek", settledOverride="settled")
        self.assertEqual(self.states()[SID1], "settled")

    def test_attempt_of_another_claude_provider_instance_counts(self):
        self.f.thread("t1", SID1, provider_thread="x", provider="claudeAgent_claudedeepseek")
        self.f.attempt("t1", SID1, provider="claudeAgent_claudedeepseek")
        self.assertEqual(self.states(), {SID1: "active"})

    def test_a_relative_path_to_a_real_database_is_read(self):
        self.f.thread("t1", SID1, settledOverride="settled")
        self.f.db.commit()
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.f.dir.name)
        self.assertEqual(t3.load_states("statev2.sqlite", now=NOW), {SID1: "settled"})

    def test_relative_t3_home_does_not_raise(self):
        os.chdir_old = os.getcwd()
        self.addCleanup(os.chdir, os.chdir_old)
        os.chdir(self.f.dir.name)
        os.makedirs(os.path.join("rel", "userdata"))
        old = os.environ.get("T3_HOME")
        os.environ["T3_HOME"] = "rel"
        self.addCleanup(lambda: os.environ.pop("T3_HOME", None) if old is None else os.environ.__setitem__("T3_HOME", old))
        self.assertEqual(t3.load_states(), {})
        self.assertTrue(os.path.isabs(t3.default_path()))

    def test_now_is_utc_with_milliseconds_like_t3_stamps(self):
        import time
        from unittest import mock
        fixed = time.struct_time((2026, 11, 28, 12, 0, 5, 0, 0, 0))
        with mock.patch.object(t3.time, "gmtime", lambda *a: fixed), mock.patch.object(t3.time, "localtime", lambda *a: self.fail("local time")):
            self.assertEqual(t3._iso_now(), "2026-11-28T12:00:05.000Z")

    def test_another_override_means_a_person_made_it_active_again(self):
        # a stale settledAt must not win over a person's explicit choice
        self.f.thread("t1", SID1, settledOverride="active", settledAt="2026-11-24T10:18:32.221Z")
        self.assertEqual(self.states()[SID1], "active")

    def test_archived_beats_settled(self):
        self.f.thread("t1", SID1, settledOverride="settled", settledAt="2026-11-24T10:18:32.221Z", archivedAt="2026-11-25T10:00:00.000Z")
        self.assertEqual(self.states()[SID1], "archived")

    def test_snoozed_in_the_future_is_snoozed_and_in_the_past_is_not(self):
        self.f.thread("t1", SID1, snoozedUntil="2026-11-29T00:00:00.000Z")
        self.f.thread("t2", SID2, snoozedUntil="2026-11-27T00:00:00.000Z")
        got = self.states()
        self.assertEqual((got[SID1], got[SID2]), ("snoozed", "active"))

    def test_deleted_thread_is_ignored(self):
        self.f.thread("t1", SID1, deleted="2026-11-26T00:00:00.000Z")
        self.assertEqual(self.states(), {})

    def test_pending_provider_thread_has_no_session_yet(self):
        self.f.thread("t1", SID1, provider_thread="provider-thread:provider:claudeAgent:native-thread:pending%3Arun%3Athread%3Amcp%3Aabc")
        self.assertEqual(self.states(), {})

    def test_thread_started_in_t3_names_its_session_in_the_run_attempt(self):
        # T3's own threads have a "pending" provider thread until it is replaced; the session id is in the attempt
        pending = "provider-thread:provider:claudeAgent:native-thread:pending%3Arun%3Athread%3Amcp%253Aabc%3Aordinal%3A1"
        self.f.thread("mcp:abc", SID1, provider_thread=pending)
        self.f.attempt("mcp:abc", SID1)
        self.assertEqual(self.states(), {SID1: "active"})

    def test_attempt_of_a_deleted_or_unknown_thread_is_ignored(self):
        self.f.thread("gone", SID1, deleted="2026-11-26T00:00:00.000Z")
        self.f.attempt("gone", SID1)
        self.f.attempt("never-existed", SID2)
        self.assertEqual(self.states(), {})

    def test_attempt_of_another_provider_or_with_a_bad_payload_is_ignored(self):
        self.f.thread("t1", SID1, provider_thread="x")
        self.f.attempt("t1", SID1, provider="cursor")
        self.f.attempt("t1", SID2, raw="{not json")
        self.f.attempt("t1", SID3, raw=json.dumps({"nativeThreadId": "not-a-uuid"}))
        self.f.attempt("t1", SID4, raw=json.dumps({"nativeThreadId": None}))
        self.f.attempt("t1", SID4, raw=json.dumps(["list"]))
        self.assertEqual(self.states(), {})

    def test_other_provider_is_ignored(self):
        self.f.thread("t1", SID1, provider="cursor")
        self.assertEqual(self.states(), {})

    def test_antigravity_provider_thread_and_attempt_count(self):
        ag_pt = f"provider-thread:provider:antigravity:provider-instance:antigravity:native-thread:{SID1}"
        self.f.thread("t1", SID1, provider="antigravity", provider_thread=ag_pt, settledOverride="settled")
        pending = "provider-thread:provider:antigravity:native-thread:pending%3Arun%3Athread%3Amcp%3Aabc"
        self.f.thread("t2", SID2, provider="antigravity", provider_thread=pending)
        self.f.attempt("t2", SID2, provider="antigravity")
        self.assertEqual(self.states(), {SID1: "settled", SID2: "active"})

    def test_load_threads_returns_metadata_and_t3_url(self):
        self.f.thread(
            "mcp:launch:ag1",
            SID1,
            provider="antigravity",
            provider_thread=f"provider-thread:provider:antigravity:provider-instance:antigravity:native-thread:{SID1}",
            projectId="proj-123",
            branch="feat/ag",
            worktreePath="D:/dev/wt",
            settledOverride="settled",
        )
        self.f.thread(
            "t2",
            SID2,
            provider="claudeAgent",
            projectId=None,
            branch="main",
        )
        got = t3.load_threads(self.f.path, now=NOW)
        self.assertEqual(got[SID1], {
            "state": "settled",
            "thread_id": "mcp:launch:ag1",
            "project_id": "proj-123",
            "t3_url": "t3code://v2/proj-123/mcp:launch:ag1",
            "branch": "feat/ag",
            "worktree_path": "D:/dev/wt",
            "provider": "antigravity",
        })
        self.assertEqual(got[SID2]["t3_url"], None)
        self.assertEqual(got[SID2]["branch"], "main")
        self.assertEqual(got[SID2]["provider"], "claudeAgent")

    def test_session_in_two_threads_takes_the_most_recently_updated(self):
        other = native(SID1).replace("provider-instance:claudeAgent", "provider-instance:claudeAgent2")
        self.f.thread("old", SID1, updated="2026-11-20T00:00:00.000Z", settledOverride="settled", settledAt="2026-11-20T00:00:00.000Z")
        self.f.thread("new", SID1, updated="2026-11-27T00:00:00.000Z", provider_thread=other)
        self.assertEqual(self.states()[SID1], "active")

    def test_session_in_two_threads_does_not_depend_on_row_order(self):
        other = native(SID1).replace("provider-instance:claudeAgent", "provider-instance:claudeAgent2")
        self.f.thread("new", SID1, updated="2026-11-27T00:00:00.000Z", provider_thread=other)
        self.f.thread("old", SID1, updated="2026-11-20T00:00:00.000Z", settledOverride="settled", settledAt="2026-11-20T00:00:00.000Z")
        self.assertEqual(self.states()[SID1], "active")

    def test_bad_payload_costs_only_its_own_thread(self):
        self.f.thread("t1", SID1, settledOverride="settled")
        self.f.db.execute("insert into orchestration_v2_projection_threads values ('bad','2026-11-27T00:00:00.000Z',null,'{not json')")
        self.f.db.execute("insert into orchestration_v2_projection_provider_threads values (?,?,?)", (native(SID2), "bad", "claudeAgent"))
        self.f.thread("t3", SID3)
        got = self.states()
        self.assertEqual(got, {SID1: "settled", SID3: "active"})

    def test_missing_file_gives_empty(self):
        self.assertEqual(t3.load_states(os.path.join(self.f.dir.name, "nope.sqlite")), {})

    def test_missing_file_is_not_created(self):
        path = os.path.join(self.f.dir.name, "nope.sqlite")
        t3.load_states(path)
        self.assertFalse(os.path.exists(path))

    def test_changed_schema_gives_empty(self):
        self.f.db.execute("drop table orchestration_v2_projection_threads")
        self.assertEqual(self.states(), {})

    def test_not_a_database_gives_empty(self):
        with open(os.path.join(self.f.dir.name, "junk.sqlite"), "wb") as fh:
            fh.write(b"this is not sqlite" * 100)
        self.assertEqual(t3.load_states(os.path.join(self.f.dir.name, "junk.sqlite")), {})

    def test_reading_never_writes(self):
        self.f.thread("t1", SID1)
        self.f.db.close()
        before = os.path.getmtime(self.f.path), os.path.getsize(self.f.path)
        t3.load_states(self.f.path, now=NOW)
        self.assertEqual((os.path.getmtime(self.f.path), os.path.getsize(self.f.path)), before)
        self.f.db = sqlite3.connect(self.f.path)  # for the cleanup

    def test_a_writer_holding_the_database_does_not_block_or_break_reading(self):
        self.f.thread("t1", SID1, settledOverride="settled")
        self.f.db.execute("begin immediate")  # T3 writing right now
        self.f.db.execute("update orchestration_v2_projection_threads set updated_at = updated_at")
        self.assertEqual(t3.load_states(self.f.path, now=NOW), {SID1: "settled"})
        self.f.db.commit()

    def test_default_path_follows_t3_home_variable(self):
        old = os.environ.get("T3_HOME")
        os.environ["T3_HOME"] = self.f.dir.name
        self.addCleanup(lambda: os.environ.pop("T3_HOME", None) if old is None else os.environ.__setitem__("T3_HOME", old))
        self.assertEqual(t3.default_path(), os.path.join(self.f.dir.name, "userdata", "statev2.sqlite"))


class RowsCarryTheState(unittest.TestCase):
    """server.rebuild puts the T3 state on each row (None: the session is not in T3)."""

    mtime_ms = {}

    def rebuild(self, states, describe=None):
        from unittest import mock
        from sessionbrowser import server
        raw = [{"id": SID1, "texts": [], "mtime_ms": self.mtime_ms.get(SID1)}, {"id": SID2, "texts": [], "mtime_ms": self.mtime_ms.get(SID2)}]
        threads = {sid: {"state": st, "t3_url": f"t3code://v2/p/{sid}", "branch": None, "worktree_path": None}
                   for sid, st in states.items()}
        desc = describe or (lambda s, *a: {"id": s["id"], "title": "", "account_label": "", "app": ""})
        patches = [
            mock.patch.object(server.si, "load_all_sessions", lambda: (raw, 0)),
            mock.patch.object(server.si, "desktop_root", lambda: None),
            mock.patch.object(server.si, "cli_current", lambda: None),
            mock.patch.object(server.si, "build_labels", lambda *a: {}),
            mock.patch.object(server.si, "describe", desc),
            mock.patch.object(server, "load_hidden", lambda: {}),
            mock.patch.object(server, "load_colors", lambda: {}),
            mock.patch.object(server.t3, "load_threads", lambda: threads),
            mock.patch.object(server.State, "rows", {}),
            mock.patch.object(server.State, "hay", {}),
            mock.patch.object(server.State, "meta", {}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        rows, _ = server.rebuild()
        return rows

    def test_state_is_on_the_row(self):
        rows = self.rebuild({SID1: "settled"})
        self.assertEqual((rows[SID1]["t3_state"], rows[SID2]["t3_state"]), ("settled", None))
        self.assertEqual((rows[SID1]["t3_url"], rows[SID2]["t3_url"]), (f"t3code://v2/p/{SID1}", None))

    def test_a_desktop_archive_is_not_a_status(self):
        rows = self.rebuild({}, describe=lambda s, *a: {"id": s["id"], "title": "", "account_label": "", "app": "", "desktop_state": "archived"})
        self.assertEqual((rows[SID1]["status"], rows[SID1]["status_src"]), (None, []))

    def test_status_comes_from_t3_and_names_its_source(self):
        rows = self.rebuild({SID1: "settled"})
        self.assertEqual((rows[SID1]["status"], rows[SID1]["status_src"]), ("settled", ["T3 Code"]))
        self.assertEqual((rows[SID2]["status"], rows[SID2]["status_src"]), (None, []))


class LiveFromFileTime(RowsCarryTheState):
    def test_recently_written_session_is_live_and_an_old_one_is_not(self):
        import time
        now = int(time.time() * 1000)
        self.mtime_ms = {SID1: now - 3000, SID2: now - 3600 * 1000}
        rows = self.rebuild({SID1: "settled", SID2: "settled"})
        self.assertEqual((rows[SID1]["status"], rows[SID2]["status"]), ("live", "settled"))
        self.assertEqual(rows[SID1]["status_src"], ["session file"])

    def test_session_without_a_file_time_is_not_live(self):
        self.mtime_ms = {}
        self.assertIsNone(self.rebuild({})[SID1]["status"])


class CombinedStatus(unittest.TestCase):
    """One status for a session from every app that knows one; None when no app does."""

    def test_nobody_knows(self):
        self.assertEqual(status.combine(t3_state=None), (None, []))

    def test_t3_state_is_the_status(self):
        for s in ("active", "settled", "snoozed"):
            self.assertEqual(status.combine(t3_state=s), (s, ["T3 Code"]))

    def test_t3_archive_is_a_settled_session_and_the_source_says_so(self):
        # archive is a way to put a session away (Claude Desktop's own switch), not a status
        self.assertEqual(status.combine(t3_state="archived"), ("settled", ["T3 Code (archived)"]))

    def test_the_status_never_says_archived(self):
        for t3_state in (None, "active", "settled", "snoozed", "archived"):
            for idle in (None, 1, 9999):
                self.assertNotEqual(status.combine(t3_state=t3_state, idle_s=idle)[0], "archived")

    def test_missing_keys_are_tolerated(self):
        self.assertEqual(status.combine(), (None, []))

    def test_a_session_written_just_now_is_live_in_any_app(self):
        # no T3 involved: a terminal or VS Code session is live too
        self.assertEqual(status.combine(t3_state=None, idle_s=5), ("live", ["session file"]))

    def test_live_wins_over_every_other_state(self):
        for t3_state in ("active", "settled", "snoozed", "archived"):
            self.assertEqual(status.combine(t3_state=t3_state, idle_s=1)[0], "live")

    def test_live_window_edges(self):
        self.assertEqual(status.combine(idle_s=status.LIVE_S - 1)[0], "live")
        self.assertEqual(status.combine(idle_s=status.LIVE_S)[0], None)
        self.assertEqual(status.combine(idle_s=3600, t3_state="settled")[0], "settled")

    def test_a_clock_slightly_ahead_is_live_but_a_file_from_the_far_future_is_not(self):
        self.assertEqual(status.combine(idle_s=-2)[0], "live")
        self.assertEqual(status.combine(idle_s=-86400)[0], None)

    def test_unknown_idle_is_not_live(self):
        self.assertEqual(status.combine(idle_s=None, t3_state="active")[0], "active")


class SessionOfThread(unittest.TestCase):
    """The link a T3 thread gives names the thread; the session is the native id T3 keeps for it."""

    def setUp(self):
        self.f = FakeDb()
        self.addCleanup(self.f.close)

    def test_started_thread_gives_its_claude_session(self):
        self.f.thread("mcp:launch:abc", SID1)
        self.assertEqual(t3.session_of_thread("mcp:launch:abc", self.f.path), SID1)

    def test_pending_thread_gives_none(self):
        # a thread T3 has not run yet names its provider thread "pending:…", not a session id
        self.f.thread("mcp:launch:new", SID1, provider_thread="provider-thread:provider:claudeAgent:native-thread:pending%3Arun%3Athread")
        self.assertIsNone(t3.session_of_thread("mcp:launch:new", self.f.path))

    def test_pending_provider_thread_falls_back_to_its_run_attempt(self):
        # T3 keeps the provider thread "pending" after the first run; the real session id is in the run attempt
        self.f.thread("mcp:launch:run", SID1, provider_thread="provider-thread:provider:claudeAgent:native-thread:pending%3Arun")
        self.f.attempt("mcp:launch:run", SID2)
        self.assertEqual(t3.session_of_thread("mcp:launch:run", self.f.path), SID2)

    def test_antigravity_thread_resolves_from_provider_thread_and_attempt(self):
        ag_pt = f"provider-thread:provider:antigravity:provider-instance:antigravity:native-thread:{SID1}"
        self.f.thread("mcp:launch:ag1", SID1, provider="antigravity", provider_thread=ag_pt)
        self.assertEqual(t3.session_of_thread("mcp:launch:ag1", self.f.path), SID1)
        pending = "provider-thread:provider:antigravity:native-thread:pending%3Arun"
        self.f.thread("mcp:launch:ag2", SID1, provider="antigravity", provider_thread=pending)
        self.f.attempt("mcp:launch:ag2", SID2, provider="antigravity")
        self.assertEqual(t3.session_of_thread("mcp:launch:ag2", self.f.path), SID2)

    def test_unknown_thread_and_unreadable_db_give_none(self):
        self.f.thread("mcp:launch:abc", SID1)
        self.assertIsNone(t3.session_of_thread("mcp:launch:other", self.f.path))
        self.assertIsNone(t3.session_of_thread("mcp:launch:abc", os.path.join(self.f.dir.name, "missing.sqlite")))


if __name__ == "__main__":
    unittest.main()
