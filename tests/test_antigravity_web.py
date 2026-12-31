"""Integration tests for Antigravity and T3-Antigravity across server, export, CLI, and goals."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from sessionbrowser import antigravity as ag
from sessionbrowser import claude_sessions, server, session_index as si
from sessionbrowser.goals import cli as goals_cli
from sessionbrowser.goals.store import Store
from test_antigravity import make_summary_db, write_transcript

SID_AG_APP = "aaaa1111-1111-4111-8111-111111111111"
SID_AG_CLI = "bbbb2222-2222-4222-8222-222222222222"
SID_AG_T3 = "cccc3333-3333-4333-8333-333333333333"
SID_CLAUDE = "dddd4444-4444-4444-8444-444444444444"


class AntigravityIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workdir = os.path.join(self.tmp.name, "work")
        os.makedirs(self.workdir)
        self.app_root = os.path.join(self.tmp.name, "ag_app")
        self.cli_root = os.path.join(self.tmp.name, "ag_cli")
        self.t3_root = os.path.join(self.tmp.name, "t3_acp")
        self.cache = os.path.join(self.tmp.name, "ag_cache.json")
        self.claude_projects = os.path.join(self.tmp.name, "claude_projects")
        os.makedirs(os.path.join(self.claude_projects, "proj"))
        self.roots = [
            ("Antigravity App", "app", self.app_root),
            ("Antigravity CLI", "cli", self.cli_root),
            ("T3 · Antigravity", "t3", self.t3_root),
        ]
        self.addCleanup(setattr, server.LANG, "code", getattr(server.LANG, "code", "en"))
        server.LANG.code = "en"

        uri_work = "file:///" + self.workdir.replace("\\", "/").lstrip("/")
        make_summary_db(self.app_root, [
            {"id": SID_AG_APP, "title": "AG App Session", "step_count": 2, "workspace_uris": [uri_work]},
        ])
        write_transcript(self.app_root, SID_AG_APP, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:00:00Z",
             "content": "<USER_REQUEST>\nhello from app user\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:00:05Z",
             "model": "gemini-4-neon-high", "input_tokens": 100, "output_tokens": 25, "content": "app answer needle"},
        ])
        make_summary_db(self.cli_root, [
            {"id": SID_AG_CLI, "title": "AG CLI Session", "step_count": 2, "workspace_uris": [uri_work]},
        ])
        write_transcript(self.cli_root, SID_AG_CLI, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:01:00Z",
             "content": "<USER_REQUEST>\nhello from cli user\n</USER_REQUEST>"},
        ])
        make_summary_db(self.t3_root, [
            {"id": SID_AG_T3, "title": "AG T3 Session", "step_count": 2, "workspace_uris": [uri_work]},
        ])
        write_transcript(self.t3_root, SID_AG_T3, [
            {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-19T20:02:00Z",
             "content": "<USER_REQUEST>\nhello from t3 user\n</USER_REQUEST>"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T20:02:05Z",
             "model": "gemini-pro-orchestrator-neon", "input_tokens": 80, "output_tokens": 15, "content": "t3 answer"},
        ])
        # A Claude session
        cpath = os.path.join(self.claude_projects, "proj", f"{SID_CLAUDE}.jsonl")
        with open(cpath, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user", "timestamp": "2026-12-19T20:03:00Z", "cwd": self.workdir,
                "message": {"role": "user", "content": "claude prompt"},
            }) + "\n")
            f.write(json.dumps({
                "type": "assistant", "timestamp": "2026-12-19T20:03:05Z", "cwd": self.workdir,
                "message": {"id": "m1", "model": "claude-sonnet-4-6",
                            "content": [{"type": "text", "text": "claude reply"}],
                            "usage": {"input_tokens": 10, "output_tokens": 5}},
            }) + "\n")

    def test_describe_search_export_and_adopt_refusal(self):
        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        by_id = {s["id"]: si.describe(s) for s in ag_rows}
        app_row = by_id[SID_AG_APP]
        self.assertEqual(app_row["source"], "antigravity")
        self.assertEqual(app_row["desktop_state"], "na")
        self.assertEqual(app_row["account_label"], "Antigravity")
        self.assertEqual(app_row["app"], "Antigravity App")
        self.assertEqual(by_id[SID_AG_T3]["app"], "T3 · Antigravity")
        self.assertEqual(by_id[SID_AG_CLI]["app"], "Antigravity CLI")

        hits = si.search_all_sessions(by_id, "needle")
        self.assertEqual(set(hits), {SID_AG_APP})
        self.assertIn("app answer needle", hits[SID_AG_APP])

        md = si.export_markdown(app_row["path"], app_row, lang="en")
        self.assertIn("## Antigravity", md)
        self.assertNotIn("## Claude", md)
        self.assertIn("hello from app user", md)

        html = si.export_html(app_row["path"], app_row, lang="ru")  # Russian on purpose: labels come from the catalog
        self.assertIn("<h2>Вы", html)
        self.assertIn(">Печать / Сохранить как PDF</button>", html)
        self.assertIn("<h2>Antigravity", html)
        self.assertIn("app answer needle", html)

        with self.assertRaises(si.AdoptError):
            si.adopt_into_desktop(app_row, self.tmp.name, ("a", "o"), 123)

    def test_open_terminal_and_open_app_actions(self):
        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        by_id = {s["id"]: si.describe(s) for s in ag_rows}
        by_id[SID_AG_T3]["t3_url"] = f"t3code://v2/proj-1/thread-1"

        # CLI without agy in PATH -> ActionError
        with mock.patch.object(server.shutil, "which", lambda cmd: None):
            with self.assertRaises(server.ActionError) as cm:
                server.open_terminal(by_id[SID_AG_CLI])
            self.assertIn("agy", str(cm.exception))

        # CLI with agy in PATH -> launches agy --conversation <id>
        with mock.patch.object(server.shutil, "which", lambda cmd: "C:/bin/wt.exe" if cmd == "wt" else ("C:/bin/agy.exe" if cmd == "agy" else None)), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            server.open_terminal(by_id[SID_AG_CLI])
            popen.assert_called_once()
            cmd_args = popen.call_args[0][0]
            self.assertIn("--conversation", cmd_args)
            self.assertIn(SID_AG_CLI, cmd_args)

        # App/T3 -> opens terminal in cwd without claude -r
        with mock.patch.object(server.shutil, "which", lambda cmd: "C:/bin/wt.exe" if cmd == "wt" else None), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            server.open_terminal(by_id[SID_AG_APP])
            self.assertEqual(popen.call_args[0][0], ["C:/bin/wt.exe", "-d", self.workdir])

        # open_app target=t3 hands t3code:// link to open_os_link
        with mock.patch.object(server, "open_os_link", return_value="ok") as open_link:
            self.assertEqual(server.open_app(by_id[SID_AG_T3], "t3"), "ok")
            open_link.assert_called_once_with("t3code://v2/proj-1/thread-1")
        with self.assertRaises(server.ActionError):
            server.open_app(by_id[SID_AG_APP], "t3")

        # open_app target=antigravity launches exe
        fake_exe = os.path.join(self.tmp.name, "Antigravity.exe")
        with open(fake_exe, "wb") as f:
            f.write(b"")
        with mock.patch.object(server, "_find_antigravity_exe", lambda: fake_exe), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            server.open_app(by_id[SID_AG_APP], "antigravity")
            popen.assert_called_once_with([fake_exe])

    def test_adopt_many_skips_antigravity_and_refuses_all_antigravity(self):
        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        ag_row = si.describe(next(s for s in ag_rows if s["id"] == SID_AG_APP))
        root = os.path.join(self.tmp.name, "desktop")
        os.makedirs(os.path.join(root, "acc", "org"))
        claude_row = {
            "id": SID_CLAUDE, "source": "claude", "title": "Claude", "cwd": self.workdir, "last_cwd": self.workdir,
            "account_key": "org", "account_label": "me", "status": "settled",
            "desktop": [], "first_ms": 1, "last_ms": 2, "models": [],
        }
        meta = {
            "desktop_root": root,
            "desktop": {"account": "acc", "org": "org", "label": "me"},
            "desktop_accounts": [{"account": "acc", "org": "org", "label": "me", "current": True}],
        }
        with mock.patch.object(server.State, "rows", {SID_AG_APP: ag_row, SID_CLAUDE: claude_row}), \
                mock.patch.object(server.State, "meta", meta), \
                mock.patch.object(server, "rebuild", lambda: None):
            with self.assertRaises(server.ActionError):
                server.adopt_many([SID_AG_APP], "acc", True, now_ms=10)
            msg = server.adopt_many([SID_AG_APP, SID_CLAUDE], "acc", True, now_ms=10)
            self.assertIn("Listed in Desktop: 1", msg)
            self.assertIn("not Claude: 1", msg)

    def test_claude_sessions_cli_includes_antigravity_and_t3_branch(self):
        fake_threads = {SID_AG_T3: {"branch": "feat/t3-branch", "worktree_path": None}}
        buf = io.StringIO()
        with mock.patch.object(claude_sessions, "PROJECTS", self.claude_projects), \
                mock.patch.object(claude_sessions, "AG_ROOTS", self.roots), \
                mock.patch.object(claude_sessions, "AG_CACHE", self.cache), \
                mock.patch("sessionbrowser.t3.load_threads", lambda: fake_threads), \
                mock.patch("sys.argv", ["claude-sessions", "--since", "2026-12-01"]), \
                contextlib.redirect_stdout(buf):
            claude_sessions.main()
        out = buf.getvalue()
        self.assertIn("| App |", out)
        self.assertIn("Claude", out)
        self.assertIn("Antigravity App", out)
        self.assertIn("T3 · Antigravity", out)
        self.assertIn("feat/t3-branch", out)

    def test_goals_find_session_and_link_work_with_antigravity(self):
        gdir = os.path.join(self.tmp.name, "goals")
        store = Store(gdir)
        with store.edit() as g:
            nid = g.add_node("MyGoal", side="personal", kind="area")
        with mock.patch.object(goals_cli, "PROJECTS", self.claude_projects), \
                mock.patch.object(goals_cli, "AG_ROOTS", self.roots), \
                mock.patch.object(goals_cli, "AG_CACHE", self.cache):
            desc = goals_cli.describe_session(store, SID_AG_APP[:8])
            self.assertIn(SID_AG_APP, desc)
            args = goals_cli.build_parser().parse_args(["--dir", gdir, "link", SID_AG_APP[:8], nid, "--summary", "test"])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                goals_cli.run(args, store)
            links = store.links()
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0]["session_id"], SID_AG_APP)
            self.assertEqual(links[0]["out_tokens"], 25)
            self.assertEqual(links[0]["active_ms"], 5000)

    def test_goals_cli_patched_projects_does_not_read_real_antigravity(self):
        with mock.patch.object(goals_cli, "PROJECTS", self.claude_projects), \
                mock.patch.object(goals_cli, "AG_ROOTS", None), \
                mock.patch.object(ag, "load_index", side_effect=AssertionError("must not read real Antigravity")):
            with self.assertRaises(goals_cli.GoalError):
                goals_cli.find_session(SID_AG_APP[:8])

    def test_goals_classify_never_sends_antigravity_session(self):
        from sessionbrowser.goals import classify
        gdir = os.path.join(self.tmp.name, "goals_priv")
        store = Store(gdir)
        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        s = ag_rows[0]
        called = []
        res = classify.classify_session(store, s, lambda *a, **kw: called.append(a), cli_org="org-1")
        self.assertEqual(called, [])
        self.assertIn("another account", res)

    def test_desktop_adopt_api_returns_400_immediately_for_antigravity(self):
        import threading
        import urllib.error
        import urllib.request

        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        by_id = {s["id"]: si.describe(s) for s in ag_rows}
        meta = {"desktop": {"account": "a", "org": "o", "label": "me@x.test"}, "desktop_accounts": []}
        srv = server.Server(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(timeout=2)))

        with mock.patch.object(server.State, "rows", by_id), mock.patch.object(server.State, "meta", meta):
            r = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/desktop-adopt",
                data=json.dumps({"id": SID_AG_APP}).encode("utf-8"),
                headers={"X-Token": server.TOKEN, "X-Lang": "en", "Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(r, timeout=5)
            self.assertEqual(cm.exception.code, 400)
            cm.exception.close()

    def test_open_app_rejects_bad_t3_url_and_unknown_target(self):
        row = {"id": SID_AG_T3, "source": "antigravity", "t3_url": "t3code://v2/bad id/x"}
        with self.assertRaises(server.ActionError):
            server.open_app(row, "t3")
        with self.assertRaises(server.ActionError):
            server.open_app(row, "unknown")

    def test_t3_url_rejects_unsafe_segments(self):
        from sessionbrowser import t3
        self.assertIsNone(t3._t3_url("proj id", "tid"))
        self.assertIsNone(t3._t3_url("proj?a=1", "tid"))
        self.assertIsNone(t3._t3_url("proj", "a/b"))
        self.assertEqual(t3._t3_url("proj-1", "mcp:launch:abc"), "t3code://v2/proj-1/mcp:launch:abc")

    def test_t3_app_names_and_antigravity_describe_email(self):
        self.assertEqual(si.app_of({"entrypoints": ["t3-code"]}), "T3 · Claude")
        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache, app_email="User@Example.com")
        by_id = {s["id"]: si.describe(s) for s in ag_rows}
        self.assertEqual(by_id[SID_AG_APP]["account_label"], "User@Example.com")
        self.assertEqual(by_id[SID_AG_APP]["account_key"], "antigravity:user@example.com")
        self.assertEqual(by_id[SID_AG_APP]["account_src"], "app_storage.json")
        self.assertEqual(by_id[SID_AG_T3]["account_label"], "User@Example.com")
        self.assertEqual(by_id[SID_AG_T3]["account_key"], "antigravity:user@example.com")
        self.assertEqual(by_id[SID_AG_T3]["account_src"], "app_storage.json")
        self.assertEqual(by_id[SID_AG_CLI]["account_label"], "Antigravity")
        self.assertEqual(by_id[SID_AG_CLI]["account_key"], "antigravity")
        self.assertIsNone(by_id[SID_AG_CLI]["account_src"])

    def test_claude_sessions_cli_labels_t3_claude(self):
        t3_claude = os.path.join(self.claude_projects, "proj", "eeee5555-5555-4555-8555-555555555555.jsonl")
        with open(t3_claude, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "user", "entrypoint": "t3-code", "timestamp": "2026-12-19T20:04:00Z",
                "cwd": self.workdir, "message": {"role": "user", "content": "from t3 claude"},
            }) + "\n")
        buf = io.StringIO()
        with mock.patch.object(claude_sessions, "PROJECTS", self.claude_projects), \
                mock.patch.object(claude_sessions, "AG_ROOTS", self.roots), \
                mock.patch.object(claude_sessions, "AG_CACHE", self.cache), \
                mock.patch("sessionbrowser.t3.load_threads", lambda: {}), \
                mock.patch("sys.argv", ["claude-sessions", "--since", "2026-12-01"]), \
                contextlib.redirect_stdout(buf):
            claude_sessions.main()
        out = buf.getvalue()
        self.assertIn("T3 · Claude", out)
        self.assertIn("T3 · Antigravity", out)

    def test_http_round_trip_for_antigravity_endpoints(self):
        import threading
        import urllib.request

        ag_rows, _ = ag.load_index(roots=self.roots, cache_path=self.cache)
        by_id = {s["id"]: si.describe(s) for s in ag_rows}
        by_id[SID_AG_T3]["t3_url"] = "t3code://v2/proj-1/thread-1"
        meta = {"cli": {"org": "some-claude-org", "label": "me@example.com"}}
        srv = server.Server(("127.0.0.1", 0), server.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(timeout=2)))

        def req(path, body=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=data,
                headers={"X-Token": server.TOKEN, "X-Lang": "en", "Content-Type": "application/json"},
                method="POST" if data is not None else "GET",
            )
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")

        with mock.patch.object(server.State, "rows", by_id), \
                mock.patch.object(server.State, "meta", meta), \
                mock.patch.object(server, "open_os_link", return_value="Opened t3") as open_link, \
                mock.patch.object(server, "_find_antigravity_exe", return_value="C:/Antigravity.exe") as find_exe, \
                mock.patch.object(server.shutil, "which", lambda cmd: "C:/wt.exe" if cmd == "wt" else None), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            st, txt = req(f"/api/session/{SID_AG_APP}")
            self.assertEqual(st, 200)
            self.assertIn("app answer needle", txt)

            st, md = req(f"/api/session/{SID_AG_APP}/export?format=md")
            self.assertEqual(st, 200)
            self.assertIn("## Antigravity", md)

            st, res = req("/api/open-app", {"id": SID_AG_T3, "target": "t3"})
            self.assertEqual(st, 200)
            open_link.assert_called_once_with("t3code://v2/proj-1/thread-1")

            st, res = req("/api/open-app", {"id": SID_AG_APP, "target": "antigravity"})
            self.assertEqual(st, 200)
            find_exe.assert_called_once()
            popen.assert_called_once_with(["C:/Antigravity.exe"])

            # No 409 account-mismatch warning for Antigravity even though meta.cli is set
            st, res = req("/api/open-terminal", {"id": SID_AG_APP})
            self.assertEqual(st, 200)
            self.assertIn("Terminal opened", res)


if __name__ == "__main__":
    unittest.main()
