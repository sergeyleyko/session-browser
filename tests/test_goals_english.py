"""The texts of the goals: the code holds no Russian, the page gets its messages in the language it asked for, a person's
own words are never translated, records written before the texts became English are still read, and the README's `goals`
examples run as written.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_goals_english.py
"""
import ast
import contextlib
import glob
import io
import json
import os
import re
import shlex
import tempfile
import unittest
from unittest import mock

from sessionbrowser import server
from sessionbrowser.goals import cli, classify, web
from sessionbrowser.goals import store as gs

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CYRILLIC = re.compile("[А-Яа-яЁё]")
# the Russian the package is allowed to hold: the alphabet of titles turned into ids, and the two old summaries
ALLOWED = {"абвгдеёжзийклмнопрстуфхцчшщъыьэюя", "совпадение по тикету/папке/ветке", "переклассифицировано"}


def russian_strings(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return {n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and CYRILLIC.search(n.value)}


class SourceTest(unittest.TestCase):
    def test_no_russian_in_the_goals_code(self):
        files = [os.path.relpath(p, REPO) for p in glob.glob(os.path.join(REPO, "sessionbrowser", "goals", "*.py"))]
        self.assertGreater(len(files), 5)
        found = set()
        for rel in files + [os.path.join("hooks", "goals_stop.py")]:
            found |= russian_strings(rel)
        self.assertEqual(found, ALLOWED)

    def test_port_taken_by_another_program(self):
        err = io.StringIO()
        err.reconfigure = lambda **kw: None
        with mock.patch.object(server, "Server", side_effect=OSError), \
                mock.patch.object(server, "already_running", return_value=False), \
                mock.patch("sys.argv", ["session-browser", "--port", "8799"]), \
                mock.patch("sys.stdout", err), mock.patch("sys.stderr", err):
            self.assertEqual(server.main(), 1)
        self.assertIn("Port 8799 is taken by another program", err.getvalue())


class PageTextsTest(unittest.TestCase):
    """What an action of the page answers, in the language of its request."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = gs.Store(tmp.name)

    def error(self, code, **body):
        with self.assertRaises(gs.GoalError) as e:
            web.act(self.store, body, {})
        return e.exception.to(code)

    def test_an_error_in_three_languages(self):
        ask = {"action": "node_status", "node_id": "nope", "status": "done"}
        self.assertEqual(self.error("en", **ask), "no node 'nope'")
        self.assertEqual(self.error("ru", **ask), "нет узла 'nope'")
        self.assertEqual(self.error("de", **ask), "kein Knoten 'nope'")

    def test_an_error_prints_in_english_whatever_the_page_speaks(self):
        with self.store.edit() as g:
            g.add_node("A", side="work", kind="area")
        with self.assertRaises(gs.GoalError) as e:
            web.act(self.store, {"action": "merge", "node_id": "a", "into": "a"}, {})
        self.assertEqual(str(e.exception), "a node cannot be merged into itself")
        self.assertEqual(e.exception.to("ru"), "узел нельзя слить с самим собой")

    def test_a_message_in_russian_keeps_the_title(self):
        # titles that are texts or templates of ours: they are a person's words here
        for title in ("Goals", "{1} and {0}", "Link accepted", "no node {0}"):
            with self.subTest(title=title):
                msg, extra = web.act(self.store, {"action": "node_add", "title": title, "side": "work", "kind": "area"}, {})
                self.assertEqual(msg, f"Node added: «{title}»")
                self.assertEqual(msg.to("ru"), f"Добавлен узел «{title}»")
                msg, _ = web.act(self.store, {"action": "node_status", "node_id": extra["id"], "status": "done"}, {})
                self.assertEqual(msg.to("ru"), f"«{title}»: статус done")
                self.assertEqual(msg.to("en"), f"«{title}»: status done")

    def test_words_of_the_user_inside_an_error_stay(self):
        """An error may quote the text of the page's message about a merge."""
        words = "branch A merged into main"
        ask = {"action": "node_status", "node_id": words, "status": "done"}
        self.assertEqual(self.error("en", **ask), "no node 'branch A merged into main'")
        self.assertEqual(self.error("ru", **ask), "нет узла 'branch A merged into main'")

    def test_busy_files(self):
        st = self.store
        for lock, path, en, ru in ((st._lock, st.lock_path, "the graph is busy in another process", "граф занят другим процессом"),
                                   (st.queue_lock, st.queue_lock_path, "the file is busy in another process", "файл занят другим процессом")):
            with lock(1), self.assertRaises(gs.GoalError) as e, lock(0):
                pass
            self.assertEqual(str(e.exception), f"{en} ({path})")
            self.assertEqual(e.exception.to("ru"), f"{ru} ({path})")


class OldRecordsTest(unittest.TestCase):
    """links.jsonl keeps every record ever written; before the texts became English the program wrote two summaries of
    its own in Russian. The literals are what stands in those files."""
    RULE, GONE = "совпадение по тикету/папке/ветке", "переклассифицировано"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = gs.Store(tmp.name)
        with self.store.edit() as g:
            g.add_node("Shop", side="shared", kind="area")
            g.add_node("Search", side="shared", kind="area")

    def put(self, **rec):
        with open(self.store.links_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"session_id": "s1", "node_id": "shop", "at": 1, **rec}, ensure_ascii=False) + "\n")

    def test_the_programs_own_summaries_are_read_in_english(self):
        self.put(source="rule", summary=self.RULE)
        self.put(source="classifier", summary=self.GONE, node_id="search", status="rejected")
        self.assertEqual({l["node_id"]: l["summary"] for l in self.store.links()},
                         {"shop": "matched by ticket, folder or branch", "search": "reclassified"})

    def test_the_same_words_typed_by_a_person_stay(self):
        self.put(source="manual", summary=self.RULE)
        self.put(source="goal-command", summary=self.GONE, node_id="search")
        self.assertEqual({l["summary"] for l in self.store.links()}, {self.RULE, self.GONE})

    def test_other_summaries_stay(self):
        self.put(source="classifier", summary="переклассифицировано вручную")  # the model's words, in its own language
        self.assertEqual(self.store.links()[0]["summary"], "переклассифицировано вручную")

    def test_the_page_learns_whose_summary_it_is(self):
        self.put(source="rule", summary=self.RULE)
        self.put(source="classifier", summary="Added filters", node_id="search")
        links = {l["node_id"]: l for l in web.snapshot(self.store, {})["links"]}
        self.assertIs(links["shop"]["own_summary"], True)
        self.assertIs(links["search"]["own_summary"], False)

    def test_a_person_typing_our_words_is_not_us(self):
        self.put(source="manual", summary="reclassified")
        self.assertIs(web.snapshot(self.store, {})["links"][0]["own_summary"], False)

    def test_a_decision_remembers_that_the_summary_is_ours(self):
        """Accepting a link makes its record a person's; the summary is still the program's text."""
        self.put(source="rule", summary=self.RULE, status="proposed")
        web.act(self.store, {"action": "link_status", "session_id": "s1", "node_id": "shop", "status": "accepted"}, {})
        web.act(self.store, {"action": "link_status", "session_id": "s1", "node_id": "shop", "status": "rejected"}, {})
        (l,) = web.snapshot(self.store, {})["links"]
        self.assertEqual((l["source"], l["summary"], l["own_summary"]), ("manual", "matched by ticket, folder or branch", True))

    def test_a_merge_remembers_it_too(self):
        for status in ("accepted", "proposed"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as d:
                self.store = gs.Store(d)
                with self.store.edit() as g:
                    g.add_node("Shop", side="shared", kind="area")
                    g.add_node("Search", side="shared", kind="area")
                self.put(source="rule", summary=self.RULE, status=status)
                web.act(self.store, {"action": "merge", "node_id": "shop", "into": "search"}, {})
                (l,) = web.snapshot(self.store, {})["links"]
                self.assertEqual((l["node_id"], l["own_summary"]), ("search", True))

    def test_the_cli_shows_them_in_english(self):
        self.put(source="rule", summary=self.RULE)
        row = {"id": "s1", "cwd": None, "last_cwd": None, "relocated": None}
        out = io.StringIO()
        with mock.patch.object(cli, "find_session", return_value=row), contextlib.redirect_stdout(out):
            cli.main(["--dir", self.store.root, "session", "s1"])
        self.assertIn("rule]  matched by ticket, folder or branch\n", out.getvalue())

    def test_an_error_kept_in_russian_is_asked_again(self):
        """classified.json: a failed session has no key, whatever language its reason is in."""
        self.store.set_state("s1", {"key": None, "cli_org": "o", "result": "ошибка: claude -p: лимит"})
        s = {"id": "s1", "size": 1, "mtime_ms": 2, "orgs": ["o"], "org": "o", "cwd": "D:/nowhere", "last_cwd": "D:/nowhere"}
        with mock.patch.object(classify, "orgs_of", return_value={"o"}):
            self.assertEqual(classify.classify_session(self.store, s, cli_org="o"),
                             "folder without a rule: skipped (goals link, or a rule in config.json)")


class OutcomeTest(unittest.TestCase):
    """The worker keeps a session in its queue only after a failure."""

    def test_failed(self):
        for outcome, expected in (("error: claude -p: limit reached", True), ("error: timeout after 300 s", True),
                                  ("ok: shop-search(a), data(p)", False), ("ok: error-rate(a)", False), ("ok: no fitting node", False),
                                  ("skip", False), ("unchanged", False), ("another account: skipped", False)):
            with self.subTest(outcome=outcome):
                self.assertIs(classify.failed(outcome), expected)


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--dir", self.dir, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_empty_graph(self):
        self.assertEqual(self.run_cli("show"), (0, "(the graph is empty)\n", ""))

    def test_errors(self):
        self.assertEqual(self.run_cli("edit", "nope", "--title", "x"), (2, "", "error: no node 'nope'\n"))
        self.assertEqual(self.run_cli("add", "X", "--side", "work", "--parent", "nope"), (2, "", "error: no node 'nope'\n"))

    def test_an_error_quotes_braces_of_the_user_as_they_are(self):
        self.assertEqual(self.run_cli("edit", "{0} {5}", "--title", "x"), (2, "", "error: no node '{0} {5}'\n"))
        # find_session's errors are whole sentences with the user's words already inside, not templates
        with mock.patch.object(cli, "_sessions", return_value=[]):
            code, _, err = self.run_cli("classify", "{5}")
        self.assertEqual((code, err), (2, "error: session '{5}': 0 found, exactly one is needed\n"))

    def test_tree_line(self):
        self.run_cli("add", "Shop", "--side", "work", "--kind", "area")
        self.run_cli("add", "Search", "--side", "work", "--parent", "shop")
        for i in range(2):
            gs.Store(self.dir).append_link({"session_id": f"s{i}", "node_id": "search", "active_ms": 5_400_000,
                                            "out_tokens": 2000, "progress_estimate": 40})
            line = self.run_cli("show")[1].splitlines()[1]
            self.assertIn("40% ~estimate", line)
            self.assertIn(("· 1 session, 1.5 h, 2k tok", "· 2 sessions, 3.0 h, 4k tok")[i], line)

    def test_id_with_a_space_is_refused(self):
        code, _, err = self.run_cli("add", "X", "--side", "work", "--id", "my search")
        self.assertEqual((code, err), (2, "error: node id: lowercase Latin letters, digits and hyphens\n"))

    def test_classify_prints_the_prompt_and_the_outcome_untouched(self):
        rows = [{"id": "s1"}]
        for argv, answer in ((["--dry-run"], "Goal graph\nuser: {0} merged into main"), ([], "unchanged")):
            with mock.patch.object(cli, "_sessions", return_value=rows), mock.patch.object(cli, "_cli_org", return_value="o"), \
                    mock.patch.object(classify, "classify_session", return_value=answer):
                self.assertEqual(self.run_cli("classify", "s1", *argv)[1], answer + "\n")

    def test_readme_examples_run_as_written(self):
        with open(os.path.join(REPO, "README.md"), encoding="utf-8") as f:
            block = next(b for b in f.read().split("```")[1::2] if "\ngoals add " in b)
        lines = [shlex.split(l, comments=True)[1:] for l in block.splitlines() if re.match("goals (show|add|edit|edge) ", l)]
        self.assertGreaterEqual(len(lines), 5)
        for argv in lines:
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual((code, err), (0, ""))
        nodes = gs.Store(self.dir).load_graph().nodes
        self.assertEqual([c["done"] for c in nodes["shop-search"]["criteria"]], [True, False])


if __name__ == "__main__":
    unittest.main()
