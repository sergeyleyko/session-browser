"""Codex sessions across the list, search, export, terminal, T3, command line, goals and the page. Made-up data."""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

from page_harness import NODE, function_source, run_node, statement_source
from sessionbrowser import claude_sessions, codex, server, session_index as si, t3
from sessionbrowser.goals import classify, cli as goals_cli
from sessionbrowser.goals.store import Store
from test_codex import SID1, SID2, Base, answer, meta, tokens, turn, usage, user_event, write_auth, write_rollout
from test_page_drawer import page_script
from test_t3 import NOW, FakeDb


class Stack(Base):
    def setUp(self):
        super().setUp()
        self.work = os.path.join(self.tmp.name, "work")
        self.projects = os.path.join(self.tmp.name, "projects")
        os.makedirs(self.work)
        os.makedirs(self.projects)
        self.addCleanup(setattr, server.LANG, "code", getattr(server.LANG, "code", "en"))
        server.LANG.code = "en"
        write_rollout(self.home, [meta(cwd=self.work), turn(cwd=self.work), user_event("please find it"),
                                  tokens(usage(100, 40, 25)), answer("the needle", ts="2026-12-01T10:00:05.000Z")])

    def rows(self):
        raw, _ = si.load_all_sessions(projects=self.projects, cache_path=os.path.join(self.tmp.name, "c.json"), ag_roots=[],
                                      ag_cache_path=os.path.join(self.tmp.name, "a.json"), parallel=False,
                                      codex_homes=[self.home], codex_cache_path=self.cache)
        return {s["id"]: si.describe(s) for s in raw}


class ListAndActions(Stack):
    def test_row_for_the_page(self):
        r = self.rows()[SID1]
        self.assertEqual((r["source"], r["app"], r["title"], r["desktop_state"], r["providers"]),
                         ("codex", "Codex CLI", "please find it", "na", ["codex"]))
        self.assertEqual((r["account_key"], r["account_label"], r["ctx_window"]), ("codex", "Codex", 258400))
        self.assertNotIn("texts", r)
        self.assertNotIn("ag_surface", r)

    def test_account_column(self):
        write_auth(self.home, email="Me@example.com", account="acc-1")
        write_rollout(self.home, [meta(SID2, creator_account_id="0123456789"), user_event("x")], sid=SID2)
        rows = self.rows()
        self.assertEqual((rows[SID1]["account_key"], rows[SID1]["account_label"]), ("codex:me@example.com", "Me@example.com"))
        self.assertEqual((rows[SID2]["account_key"], rows[SID2]["account_label"]), ("codex:01234567", "Codex 01234567"))

    def test_search_transcript_and_export(self):
        rows = self.rows()
        self.assertEqual(si.search_all_sessions(rows, "needle"), {SID1: "Codex: the needle"})
        self.assertEqual([i["text"] for i in si.read_session_transcript(rows[SID1])["items"]], ["please find it", "the needle"])
        md = si.export_markdown(rows[SID1]["path"], rows[SID1], lang="en")
        self.assertIn("## Codex", md)
        self.assertNotIn("## Claude", md)
        self.assertIn("<h2>Codex", si.export_html(rows[SID1]["path"], rows[SID1]))

    def test_terminal_resumes_the_session_in_codex(self):
        row = self.rows()[SID1]
        with mock.patch.object(server.shutil, "which", lambda c: None), self.assertRaises(server.ActionError) as e:
            server.open_terminal(row)
        self.assertIn("codex", str(e.exception))
        with mock.patch.object(server.shutil, "which", lambda c: f"C:/bin/{c}.cmd"), mock.patch.object(server.subprocess, "Popen") as popen:
            server.open_terminal(row)
        popen.assert_called_once_with(["C:/bin/wt.cmd", "-d", self.work, "C:/bin/codex.cmd", "resume", SID1])

    def test_terminal_refuses_an_id_that_is_not_one_and_works_without_windows_terminal(self):
        row = self.rows()[SID1]
        with mock.patch.object(server.shutil, "which", lambda c: None if c == "wt" else f"C:/bin/{c}.cmd"), \
                mock.patch.object(server.subprocess, "Popen") as popen:
            with self.assertRaises(server.ActionError):
                server.open_terminal(dict(row, id="x & calc"))
            popen.assert_not_called()
            server.open_terminal(row)
        self.assertEqual(popen.call_args.args[0], ["cmd", "/k", "C:/bin/codex.cmd", "resume", SID1])

    def post_open_terminal(self, row, **body):
        sent, handler = [], mock.Mock(path="/api/open-terminal", headers={})
        data = json.dumps({"id": row["id"], **body}).encode()
        handler.headers, handler.rfile = {"Content-Length": str(len(data))}, io.BytesIO(data)
        handler.send_json = lambda code, d: sent.append((code, d))
        with mock.patch.object(server, "get_row", lambda i: row), mock.patch.object(server, "open_terminal", lambda r: "opened"):
            server.Handler.do_POST(handler)
        return sent

    def test_terminal_asks_before_the_conversation_goes_to_another_account(self):
        write_auth(self.home, email="new@example.com", account="acc-2")
        write_rollout(self.home, [meta(SID2, creator_account_id="acc-1"), user_event("x")], sid=SID2)
        rows = self.rows()
        (code, body), = self.post_open_terminal(rows[SID2])
        self.assertEqual(code, 409)
        self.assertIn("new@example.com", body["warning"])
        self.assertIn("Codex acc-1", body["warning"])
        self.assertEqual(self.post_open_terminal(rows[SID2], confirm=True), [(200, {"message": "opened"})])
        self.assertEqual(self.post_open_terminal(rows[SID1]), [(200, {"message": "opened"})])  # whose it was is not known

    def test_search_hands_codex_files_to_the_pool(self):
        with mock.patch.object(codex, "search_all", return_value={}) as search:
            si.search_all_sessions(self.rows(), "needle", "the pool")
        self.assertEqual(search.call_args.args[2], "the pool")

    def test_desktop_refuses_a_codex_session(self):
        with self.assertRaises(si.AdoptError):
            si.adopt_into_desktop(self.rows()[SID1], self.tmp.name, ("a", "o"), 1)

    def test_t3_thread_gives_state_link_and_app(self):
        thread = {SID1: {"state": "settled", "t3_url": "t3code://v2/p/t", "branch": "b", "worktree_path": None}}
        raw, _ = codex.load_index(homes=[self.home], cache_path=self.cache)
        with mock.patch.object(server.si, "load_all_sessions", lambda: (raw, 1)), mock.patch.object(server.t3, "load_threads", lambda: thread), \
                mock.patch.object(server.si, "desktop_root", lambda: None), mock.patch.object(server.si, "cli_current", lambda: None), \
                mock.patch.object(server, "load_hidden", lambda: {}), mock.patch.object(server, "load_colors", lambda: {}), \
                mock.patch.multiple(server.State, rows={}, hay={}, meta={}):
            row = server.rebuild()[0][SID1]
        self.assertEqual((row["app"], row["t3_url"], row["branch"], row["t3_state"]), ("T3 · Codex", "t3code://v2/p/t", "b", "settled"))


class T3Threads(unittest.TestCase):
    def test_codex_threads_are_read(self):
        f = FakeDb()
        self.addCleanup(f.close)
        f.thread("t1", SID1, provider="codex", provider_thread=f"provider-thread:provider:codex:native-thread:{SID1}")
        self.assertEqual(t3.load_states(f.path, now=NOW), {SID1: "active"})


class CommandLine(Stack):
    def run_main(self, **patch):
        buf = io.StringIO()
        defaults = dict(PROJECTS=self.projects, AG_ROOTS=[], CODEX_HOMES=[self.home], CODEX_CACHE=self.cache)
        with mock.patch.multiple(claude_sessions, **{**defaults, **patch}), mock.patch("sessionbrowser.t3.load_threads", dict), \
                mock.patch("sys.argv", ["claude-sessions", "--since", "2026-11-01", "--full-id"]), contextlib.redirect_stdout(buf):
            claude_sessions.main()
        return buf.getvalue()

    def test_listing_has_codex_sessions(self):
        out = self.run_main()
        self.assertIn(SID1, out)
        self.assertIn("| Codex CLI |", out)

    def test_listing_shows_the_name_given_in_codex(self):
        with open(os.path.join(self.home, "session_index.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": SID1, "thread_name": "Named by hand"}) + "\n")
        self.assertIn("Named by hand", self.run_main())

    def test_other_projects_folder_does_not_read_the_real_codex(self):
        with mock.patch.object(codex, "load_index", side_effect=AssertionError("must not read the real Codex")):
            self.assertIn("0 session(s)", self.run_main(CODEX_HOMES=None))

    def test_goals_find_the_session_and_link_it_with_its_stats(self):
        store = Store(os.path.join(self.tmp.name, "goals"))
        with store.edit() as g:
            nid = g.add_node("Goal", side="personal", kind="area")
        with mock.patch.multiple(goals_cli, PROJECTS=self.projects, AG_ROOTS=[], CODEX_HOMES=[self.home], CODEX_CACHE=self.cache), \
                contextlib.redirect_stdout(io.StringIO()):
            goals_cli.run(goals_cli.build_parser().parse_args(["link", SID1, nid, "--summary", "s"]), store)
        link, = store.links()
        self.assertEqual((link["session_id"], link["out_tokens"], link["active_ms"]), (SID1, 25, 5000))

    def test_the_classifier_never_sends_a_codex_session(self):
        s, = codex.load_index(homes=[self.home], cache_path=self.cache)[0]
        s["codex_account"] = "org-1"  # an OpenAI account is not an organisation of the console's Claude
        called = []
        classify.classify_session(Store(os.path.join(self.tmp.name, "g2")), s, lambda *a, **k: called.append(a), cli_org="org-1")
        self.assertEqual(called, [])


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def test_desktop_buttons_are_for_claude_sessions_only(self):
        out = json.loads(run_node(page_script("""
            rows = [row("C", {source: "codex"}), row("A")];
            await load();
            const marks = () => ['data-act="adopt"', 'id="dDesk"', 'id="dAcc"', 'data-act="term"'].map(m => actionsHtml.includes(m));
            openSession("C"); out.push(marks()); openSession("A"); out.push(marks());
            const off = ids => { S.checked = new Set(ids); renderSelection(); return $("bAdopt").disabled; };
            $("rows").querySelectorAll = () => [];
            out.push([off(["C"]), off(["C", "A"])]);
        """, function_source("renderSelection") + "\nconst fillBulkAccounts = () => {};")))
        self.assertEqual(out, [[False, False, False, True], [True, True, True, True], [True, False]])

    def test_resume_command_and_context_window(self):
        src = "\n".join([statement_source("const WHO = "), statement_source("const resumeCommand = "), function_source("ctxWindow")])
        out = json.loads(run_node(src + """
process.stdout.write(JSON.stringify([
  resumeCommand({id: "1", cwd: "D:\\\\p", source: "codex"}), resumeCommand({id: "1", cwd: "D:\\\\p", source: "claude"}),
  resumeCommand({id: "1", cwd: "D:\\\\p", source: "antigravity", ag_surface: "cli"}),
  ctxWindow({ctx_window: 258400, models: [["gpt-5.5", 1]]}, 5), ctxWindow({models: [["claude-haiku-4-5", 1]]}, 5)]));
"""))
        self.assertEqual(out, ['cd "D:\\p"; codex resume 1', 'cd "D:\\p"; claude -r 1', 'cd "D:\\p"; agy --conversation 1', 258400, 200000])


if __name__ == "__main__":
    unittest.main()
