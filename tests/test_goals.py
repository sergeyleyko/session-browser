"""Tests for the goal graph (sessionbrowser/goals): sides, edges, storage, progress, CLI.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_goals.py
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from fractions import Fraction
from unittest import mock

from sessionbrowser.goals import cli, progress
from sessionbrowser.goals import store as gs
from goals_testutil import RULES, write_rules

SIDES = ("work", "personal", "shared")


def graph_with(*nodes):
    """nodes: (id, side, kind) tuples."""
    g = gs.Graph()
    for nid, side, kind in nodes:
        g.add_node(nid, side=side, kind=kind, node_id=nid)
    return g


class SideOfCwdTest(unittest.TestCase):
    def test_rules(self):
        cases = {
            "D:\\work\\app": "work",
            "d:/WORK/shop/shop": "work",
            "D:\\work": "work",
            "D:\\workX\\repo": "-",  # prefix must end at a path boundary
            "D:\\personal\\sideproj": "personal",
            "D:/personal/side-project/": "personal",
            "D:\\personaltools": "-",
            "C:\\Users\\me": "-",
            "": "-",
            None: "-",
        }
        for cwd, side in cases.items():
            with self.subTest(cwd=cwd):
                self.assertEqual(gs.side_of_cwd(cwd, RULES, default="-"), side)
                if side == "-":
                    self.assertIsNone(gs.side_of_cwd(cwd, RULES))  # unnamed folder: no side, not guessed

    def test_custom_rules_and_default(self):
        rules = [["E:/job", "work"]]
        self.assertEqual(gs.side_of_cwd("e:\\job\\x", rules), "work")
        self.assertIsNone(gs.side_of_cwd("D:\\work\\x", rules))
        d = tempfile.mkdtemp()
        try:
            st = gs.Store(d)
            self.assertIsNone(st.side_of("C:\\Users\\x"))
            with open(st.config_path, "wb") as f:
                f.write(json.dumps({"side_rules": rules, "default_side": "work"}).encode("utf-8"))
            self.assertEqual(st.side_of("C:\\Users\\x"), "work")
            self.assertEqual(st.side_of("E:/job/y"), "work")
            self.assertEqual(st.side_of("D:\\work\\x"), "work")  # by the default now, not by a rule
        finally:
            shutil.rmtree(d, ignore_errors=True)


class EdgeRulesTest(unittest.TestCase):
    ALLOWED = {("work", "work"), ("work", "shared"), ("personal", "personal"), ("personal", "shared"),
               ("shared", "shared")}

    def test_side_matrix(self):
        """Every (child side, parent side) pair: allowed only if named in ALLOWED."""
        for cs in SIDES:
            for ps in SIDES:
                with self.subTest(child=cs, parent=ps):
                    g = graph_with(("c", cs, "project"), ("p", ps, "project"))
                    if (cs, ps) in self.ALLOWED:
                        g.add_edge("c", "p")
                        self.assertEqual(g.parents("c"), ["p"])
                    else:
                        with self.assertRaises(gs.GoalError):
                            g.add_edge("c", "p")
                        self.assertEqual(g.parents("c"), [])

    def test_cycle_rejected(self):
        g = graph_with(("a", "work", "project"), ("b", "work", "project"), ("c", "work", "project"))
        g.add_edge("a", "b")
        g.add_edge("b", "c")
        with self.assertRaises(gs.GoalError):
            g.add_edge("c", "a")
        with self.assertRaises(gs.GoalError):
            g.add_edge("a", "a")
        self.assertEqual(g.parents("c"), [])

    def test_duplicate_and_unknown(self):
        g = graph_with(("a", "work", "project"), ("b", "work", "project"))
        g.add_edge("a", "b")
        with self.assertRaises(gs.GoalError):
            g.add_edge("a", "b")
        with self.assertRaises(gs.GoalError):
            g.add_edge("a", "zzz")

    def test_weights(self):
        g = graph_with(("a", "work", "project"), ("b", "work", "project"), ("p", "work", "project"))
        for bad in (-0.1, 1.01):
            with self.assertRaises(gs.GoalError):
                g.add_edge("a", "p", weight=bad)
        g.add_edge("a", "p", weight=0.7)
        with self.assertRaises(gs.GoalError):  # 0.7 + 0.4 > 1
            g.add_edge("b", "p", weight=0.4)
        g.add_edge("b", "p", weight=0.3)  # exactly 1 is fine
        self.assertEqual(sorted(g.children("p")), ["a", "b"])

    def test_set_weight_checks_sum(self):
        g = graph_with(("a", "work", "project"), ("b", "work", "project"), ("p", "work", "project"))
        g.add_edge("a", "p", weight=0.5)
        g.add_edge("b", "p", weight=0.5)
        with self.assertRaises(gs.GoalError):
            g.set_weight("a", "p", 0.6)
        g.set_weight("a", "p", 0.2)
        self.assertEqual(g.edge("a", "p")["weight"], 0.2)

    def test_side_change_checks_edges(self):
        g = graph_with(("c", "work", "project"), ("p", "shared", "area"))
        g.add_edge("c", "p")
        with self.assertRaises(gs.GoalError):  # the work child would then hang under a personal parent
            g.update_node("p", side="personal")
        self.assertEqual(g.nodes["p"]["side"], "shared")

    def test_visible_to(self):
        g = graph_with(("w", "work", "project"), ("p", "personal", "project"), ("s", "shared", "area"))
        self.assertEqual(sorted(g.visible_to("work")), ["s", "w"])
        self.assertEqual(sorted(g.visible_to("personal")), ["p", "s"])
        self.assertEqual(sorted(g.visible_to("shared")), ["s"])


class NodeTest(unittest.TestCase):
    def test_slug_ids(self):
        g = gs.Graph()
        # Cyrillic on purpose: the point is that such a title is transliterated into a Latin id
        a = g.add_node("Получение данных", side="work", kind="project")
        b = g.add_node("Получение данных", side="work", kind="project")
        c = g.add_node("Improve search v2!", side="work", kind="project")
        d = g.add_node("???", side="work", kind="project")
        self.assertEqual(a, "poluchenie-dannyh")
        self.assertEqual(b, "poluchenie-dannyh-2")
        self.assertEqual(c, "improve-search-v2")
        self.assertTrue(d.startswith("n"))

    def test_bad_values(self):
        g = gs.Graph()
        with self.assertRaises(gs.GoalError):
            g.add_node("x", side="job", kind="project")
        with self.assertRaises(gs.GoalError):
            g.add_node("x", side="work", kind="epic")
        with self.assertRaises(gs.GoalError):
            g.add_node("", side="work", kind="project")
        self.assertEqual(g.nodes, {})

    def test_add_with_parents_is_atomic(self):
        g = graph_with(("p", "personal", "area"))
        with self.assertRaises(gs.GoalError):
            g.add_node("child", side="work", kind="project", parents=["p"])
        self.assertNotIn("child", g.nodes)

    def test_remove_node_drops_edges(self):
        g = graph_with(("a", "work", "project"), ("b", "work", "project"), ("c", "work", "project"))
        g.add_edge("a", "b")
        g.add_edge("b", "c")
        g.remove_node("b")
        self.assertEqual(g.edges, [])
        self.assertNotIn("b", g.nodes)

    def test_from_json_validates(self):
        """A hand-edited file with a forbidden edge or a cycle is refused on load."""
        g = graph_with(("a", "work", "project"), ("b", "work", "project"))
        g.add_edge("a", "b")
        data = g.to_json()
        data["edges"].append({"child": "b", "parent": "a", "weight": None, "note": ""})
        with self.assertRaises(gs.GoalError):
            gs.Graph.from_json(data)
        data = g.to_json()
        data["nodes"]["b"]["side"] = "personal"
        with self.assertRaises(gs.GoalError):
            gs.Graph.from_json(data)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = write_rules(gs.Store(self.dir))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_missing_files_mean_empty(self):
        self.assertEqual(self.store.load_graph().nodes, {})
        self.assertEqual(self.store.links(), [])

    def test_roundtrip_utf8_lf_and_backup(self):
        with self.store.edit() as g:
            # Cyrillic on purpose: graph.json must hold the letters as UTF-8, not as \u escapes or cp1251
            g.add_node("Карьера", side="shared", kind="area", node_id="career")
        with open(self.store.graph_path, "rb") as f:
            raw = f.read()
        self.assertIn("Карьера".encode("utf-8"), raw)
        self.assertNotIn(b"\r\n", raw)
        self.assertEqual(os.listdir(self.store.backups), [])  # nothing to back up on the first write
        with self.store.edit() as g:
            g.update_node("career", title="Career")
        self.assertEqual(self.store.load_graph().nodes["career"]["title"], "Career")
        backups = os.listdir(self.store.backups)
        self.assertEqual(len(backups), 1)
        with open(os.path.join(self.store.backups, backups[0]), "rb") as f:
            old = json.loads(f.read().decode("utf-8"))
        self.assertEqual(old["nodes"]["career"]["title"], "Карьера")

    def test_failed_edit_writes_nothing(self):
        with self.store.edit() as g:
            g.add_node("a", side="work", kind="project", node_id="a")
        with self.assertRaises(RuntimeError):
            with self.store.edit() as g:
                g.add_node("b", side="work", kind="project", node_id="b")
                raise RuntimeError("boom")
        self.assertEqual(list(self.store.load_graph().nodes), ["a"])
        self.assertFalse(os.path.exists(self.store.lock_path))

    def test_lock_busy_and_stale(self):
        with open(self.store.lock_path, "w") as f:
            f.write("x")
        with self.assertRaises(gs.GoalError):
            with self.store.edit(wait=0.2):
                pass
        old = os.path.getmtime(self.store.lock_path) - 3600
        os.utime(self.store.lock_path, (old, old))
        with self.store.edit(wait=0.2) as g:  # a lock older than STALE_LOCK is taken over
            g.add_node("a", side="work", kind="project")
        self.assertFalse(os.path.exists(self.store.lock_path))

    def test_links_last_wins_per_pair(self):
        self.store.append_link({"session_id": "s1", "node_id": "a", "status": "proposed", "summary": "v1"})
        self.store.append_link({"session_id": "s1", "node_id": "b", "status": "accepted", "summary": "other"})
        self.store.append_link({"session_id": "s1", "node_id": "a", "status": "accepted", "summary": "v2"})
        links = {(l["session_id"], l["node_id"]): l for l in self.store.links()}
        self.assertEqual(len(links), 2)
        self.assertEqual(links[("s1", "a")]["summary"], "v2")
        self.assertEqual(links[("s1", "a")]["status"], "accepted")
        self.assertIn("at", links[("s1", "a")])

    def test_torn_tail_in_a_letter(self):
        """A crash in the middle of a Cyrillic letter must not break every read."""
        self.store.append_link({"session_id": "s1", "node_id": "a", "summary": "ok"})
        with open(self.store.links_path, "ab") as f:
            # a Cyrillic letter on purpose: it takes two bytes and the line is torn between them
            f.write('{"session_id": "s2", "node_id": "b", "summary": "Ж'.encode("utf-8")[:-1])
        self.assertEqual([l["session_id"] for l in self.store.links()], ["s1"])

    def test_a_summary_in_another_alphabet_comes_back_whole(self):
        # Cyrillic on purpose: the classifier writes in GOALS_LANG, and the letters must survive the file
        self.store.append_link({"session_id": "s1", "node_id": "a", "summary": "Добавлены фильтры"})
        self.assertEqual(self.store.links()[0]["summary"], "Добавлены фильтры")

    def test_append_after_torn_tail(self):
        self.store.append_link({"session_id": "s1", "node_id": "a"})
        with open(self.store.links_path, "ab") as f:
            f.write(b'{"session_id": "s2", "nod')
        self.store.append_link({"session_id": "s3", "node_id": "c"})
        self.assertEqual(sorted(l["session_id"] for l in self.store.links()), ["s1", "s3"])

    def test_append_links_is_one_write(self):
        self.store.append_links([{"session_id": "s1", "node_id": "a"}, {"session_id": "s1", "node_id": "b"}])
        self.assertEqual(len(self.store.links()), 2)
        with self.assertRaises(gs.GoalError):  # one bad record: nothing of the batch is written
            self.store.append_links([{"session_id": "s2", "node_id": "a"}, {"node_id": "x"}])
        self.assertEqual(len(self.store.links()), 2)

    def test_parallel_writers_and_readers(self):
        """On Windows a reader holding a file open made os.replace fail, and a lock file being
        deleted made O_EXCL raise PermissionError. Many threads write and read at once; nothing may be lost."""
        import threading
        errors, stop = [], threading.Event()
        n_threads, n_ops = 4, 40

        def writer(t):
            try:
                for i in range(n_ops):
                    self.store.set_state(f"{t}-{i}", {"result": "ok"})
                    self.store.append_links([{"session_id": f"{t}-{i}", "node_id": "n"}])
                    with self.store.edit(wait=30) as g:
                        g.add_node(f"n {t} {i}", side="work", kind="project")
            except Exception as e:
                errors.append(repr(e))

        def reader():
            try:
                while not stop.is_set():
                    self.store.state()
                    self.store.load_graph()
                    self.store.links()
            except Exception as e:
                errors.append(repr(e))

        readers = [threading.Thread(target=reader) for _ in range(3)]
        writers = [threading.Thread(target=writer, args=(t,)) for t in range(n_threads)]
        for th in readers + writers:
            th.start()
        for th in writers:
            th.join()
        stop.set()
        for th in readers:
            th.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.store.state()), n_threads * n_ops)
        self.assertEqual(len(self.store.links()), n_threads * n_ops)
        self.assertEqual(len(self.store.load_graph().nodes), n_threads * n_ops)

    def test_refused_replace_keeps_the_file_and_leaves_no_temp_file(self):
        path = os.path.join(self.dir, "x.json")
        gs._write_bytes(path, b"old")
        with mock.patch.object(gs, "RETRY_PAUSE", 0), \
                mock.patch("os.replace", side_effect=PermissionError(13, "used by another process")):
            with self.assertRaises(PermissionError):
                gs._write_bytes(path, b"new")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"old")
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("x.json")], ["x.json"])

    def test_backup_names_sort_by_time(self):
        # moments on both sides of a millisecond boundary: a stamp cut to the microsecond would not tell the last two
        # apart
        base = 1_700_000_000 * 10**9
        with mock.patch.object(gs.time, "time_ns", side_effect=[base + 999_999, base + 1_000_000, base + 1_000_001]):
            a, b, c = gs._backup_stamp(), gs._backup_stamp(), gs._backup_stamp()
        self.assertLess(a, b)
        self.assertLess(b, c)

    def test_writes_within_one_clock_tick_keep_every_backup(self):
        """On Windows before Python 3.13 the clock moves every ~15 ms: a second write took the first one's name."""
        st = gs.Store(self.dir)
        with mock.patch.object(gs.time, "time_ns", return_value=1_700_000_000 * 10**9):
            for title in ("a", "b", "c", "d"):
                with st.edit() as g:
                    g.add_node(title, side="work", node_id=title)
        kept = [json.loads(gs._read_bytes(os.path.join(st.backups, n)))["nodes"] for n in sorted(os.listdir(st.backups))]
        self.assertEqual([sorted(nodes) for nodes in kept], [["a"], ["a", "b"], ["a", "b", "c"]])

    def test_link_validation(self):
        for bad in ({"node_id": "a"}, {"session_id": "s", "node_id": "a", "status": "maybe"},
                    {"session_id": "s", "node_id": "a", "role": "boss"},
                    {"session_id": "s", "node_id": "a", "progress_estimate": 120}):
            with self.subTest(bad=bad), self.assertRaises(gs.GoalError):
                self.store.append_link(bad)
        self.assertEqual(self.store.links(), [])


def P(x):
    """Exact percentage for comparisons."""
    return Fraction(x).limit_denominator(10**6)


class ProgressTest(unittest.TestCase):
    def test_leaf_criteria(self):
        g = gs.Graph()
        g.add_node("leaf", side="work", kind="project", node_id="leaf", criteria=["a", "b", "c"])
        g.set_criterion("leaf", 0, True)
        r = progress.node_progress(g, [])["leaf"]
        self.assertEqual(P(r["pct"]), Fraction(100, 3))
        self.assertFalse(r["estimated"])

    def test_done_status_is_100(self):
        g = gs.Graph()
        g.add_node("leaf", side="work", kind="project", node_id="leaf", criteria=["a", "b"])
        g.update_node("leaf", status="done")
        self.assertEqual(progress.node_progress(g, [])["leaf"]["pct"], 100)

    def test_area_has_no_pct(self):
        g = graph_with(("career", "shared", "area"))
        self.assertIsNone(progress.node_progress(g, [])["career"]["pct"])

    def test_estimate_from_latest_session_not_latest_write(self):
        g = graph_with(("leaf", "work", "project"))
        links = [
            {"session_id": "new", "node_id": "leaf", "status": "accepted", "progress_estimate": 60,
             "session_last_ms": 2000, "at": 1},
            {"session_id": "old", "node_id": "leaf", "status": "accepted", "progress_estimate": 20,
             "session_last_ms": 1000, "at": 2},  # classified later, but the session is older
            {"session_id": "rej", "node_id": "leaf", "status": "rejected", "progress_estimate": 90,
             "session_last_ms": 3000, "at": 3},
        ]
        r = progress.node_progress(g, links)["leaf"]
        self.assertEqual(r["pct"], 60)
        self.assertTrue(r["estimated"])

    def test_unknown_leaf(self):
        g = graph_with(("leaf", "work", "project"))
        self.assertIsNone(progress.node_progress(g, [])["leaf"]["pct"])

    def test_parent_weights_and_unassigned(self):
        # p <- a (0.5, done) , b (0.3, criteria 1/2); 0.2 left over, nobody covers it
        g = graph_with(("p", "work", "project"), ("a", "work", "project"))
        g.add_node("b", side="work", kind="project", node_id="b", criteria=["x", "y"])
        g.set_criterion("b", 1, True)
        g.update_node("a", status="done")
        g.add_edge("a", "p", weight=0.5)
        g.add_edge("b", "p", weight=0.3)
        r = progress.node_progress(g, [])["p"]
        self.assertEqual(P(r["pct"]), 65)  # 0.5*100 + 0.3*50
        self.assertEqual(P(r["unassigned"]), Fraction(1, 5))

    def test_own_criteria_cover_remainder(self):
        g = graph_with(("a", "work", "project"))
        g.add_node("p", side="work", kind="project", node_id="p", criteria=["1", "2", "3", "4"])
        g.set_criterion("p", 2, True)
        g.update_node("a", status="done")
        g.add_edge("a", "p", weight=0.8)
        r = progress.node_progress(g, [])["p"]
        self.assertEqual(P(r["pct"]), 85)  # 0.8*100 + 0.2*(1/4)*100
        self.assertEqual(r["unassigned"], 0)

    def test_unspecified_weights_split_remainder(self):
        g = graph_with(("p", "work", "project"), ("a", "work", "project"), ("b", "work", "project"),
                       ("c", "work", "project"))
        g.update_node("a", status="done")
        g.add_edge("a", "p")  # gets (1-0.4)/2 = 0.3
        g.add_edge("b", "p")
        g.add_edge("c", "p", weight=0.4)
        g.update_node("c", status="done")
        r = progress.node_progress(g, [])["p"]
        self.assertEqual(P(r["pct"]), 70)  # 0.3*100 + 0.3*0 + 0.4*100
        self.assertEqual(r["unassigned"], 0)

    def test_area_child_does_not_count(self):
        g = graph_with(("p", "work", "project"), ("a", "work", "project"), ("x", "work", "area"))
        g.update_node("a", status="done")
        g.add_edge("a", "p")
        g.add_edge("x", "p")
        self.assertEqual(P(progress.node_progress(g, [])["p"]["pct"]), 100)

    def test_nothing_known_below_is_unknown(self):
        g = graph_with(("p", "work", "project"), ("a", "work", "project"))
        g.add_edge("a", "p")
        r = progress.node_progress(g, [])["p"]
        self.assertIsNone(r["pct"])  # not 0%: nothing below has been measured yet
        g.add_criterion("p", "own")
        self.assertEqual(progress.node_progress(g, [])["p"]["pct"], 0)  # own criteria are a measurement

    def test_unconfirmed_children_do_not_count(self):
        """A proposed or rejected child waits for the inbox, it does not change the parent."""
        for status in ("proposed", "rejected"):
            with self.subTest(status=status):
                g = graph_with(("p", "work", "project"), ("a", "work", "project"), ("x", "work", "project"))
                g.update_node("a", status="done")
                g.update_node("x", status=status)
                g.add_edge("a", "p")
                g.add_edge("x", "p")
                r = progress.node_progress(g, [])["p"]
                self.assertEqual(r["pct"], 100)
                self.assertFalse(r["partial"])
        g = graph_with(("p", "work", "project"), ("a", "work", "project"), ("x", "work", "project"))
        g.update_node("a", status="done")
        g.update_node("x", status="paused")  # paused is confirmed work that stands still: it counts
        g.add_edge("a", "p")
        g.add_edge("x", "p")
        self.assertEqual(progress.node_progress(g, [])["p"]["pct"], 50)

    def test_unknown_child_marks_parent(self):
        g = graph_with(("p", "work", "project"), ("a", "work", "project"), ("b", "work", "project"))
        g.update_node("a", status="done")
        g.add_edge("a", "p", weight=0.5)
        g.add_edge("b", "p", weight=0.5)  # b has no criteria and no estimate
        r = progress.node_progress(g, [])["p"]
        self.assertEqual(P(r["pct"]), 50)
        self.assertTrue(r["partial"])


class ContributionTest(unittest.TestCase):
    def diamond(self):
        #   top(area)
        #   /      \
        #  b        c
        #   \      /
        #     leaf
        g = graph_with(("top", "shared", "area"), ("b", "work", "project"), ("c", "work", "project"),
                       ("leaf", "work", "project"))
        g.add_edge("b", "top")
        g.add_edge("c", "top")
        g.add_edge("leaf", "b")
        g.add_edge("leaf", "c")
        return g

    def test_session_counted_once_through_diamond(self):
        g = self.diamond()
        links = [
            {"session_id": "s1", "node_id": "leaf", "status": "accepted", "active_ms": 600_000, "out_tokens": 100,
             "session_last_ms": 5},
            {"session_id": "s1", "node_id": "b", "status": "accepted", "active_ms": 600_000, "out_tokens": 100,
             "session_last_ms": 5},
            {"session_id": "s2", "node_id": "c", "status": "accepted", "active_ms": 60_000, "out_tokens": 7,
             "session_last_ms": 9},
            {"session_id": "s3", "node_id": "c", "status": "proposed", "active_ms": 1, "out_tokens": 1,
             "session_last_ms": 99},
        ]
        c = progress.contributions(g, links)
        self.assertEqual(c["top"]["sessions"], 2)
        self.assertEqual(c["top"]["active_ms"], 660_000)
        self.assertEqual(c["top"]["out_tokens"], 107)
        self.assertEqual(c["top"]["last_ms"], 9)
        self.assertEqual(c["b"]["sessions"], 1)
        self.assertEqual(c["leaf"]["sessions"], 1)
        self.assertEqual(c["c"]["sessions"], 2)
        self.assertEqual(c["top"]["own_sessions"], 0)

    def test_bare_manual_link_keeps_session_stats(self):
        g = self.diamond()
        links = [{"session_id": "s1", "node_id": "leaf", "status": "accepted", "active_ms": 500, "out_tokens": 9,
                  "session_last_ms": 7, "at": 1},
                 {"session_id": "s1", "node_id": "b", "status": "accepted", "source": "manual", "at": 2}]
        c = progress.contributions(g, links)
        self.assertEqual((c["top"]["active_ms"], c["top"]["out_tokens"], c["top"]["last_ms"]), (500, 9, 7))

    def test_unconfirmed_nodes_do_not_roll_up(self):
        """A session on a proposed node shows there but not above it; a rejected node counts nowhere."""
        g = self.diamond()
        g.add_node("new", side="work", kind="project", node_id="new", parents=["b"], status="proposed")
        g.add_node("mid", side="work", kind="project", node_id="mid", parents=["c"], status="proposed")
        g.add_node("deep", side="work", kind="project", node_id="deep", parents=["mid"])
        g.add_node("dead", side="work", kind="project", node_id="dead", parents=["c"], status="rejected")
        links = [{"session_id": "s1", "node_id": "new", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s2", "node_id": "deep", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s3", "node_id": "dead", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s4", "node_id": "leaf", "status": "accepted", "session_last_ms": 1}]
        c = progress.contributions(g, links)
        self.assertEqual(c["new"]["sessions"], 1)
        self.assertEqual(c["b"]["sessions"], 1)  # only s4 through leaf
        self.assertEqual(c["mid"]["sessions"], 1)  # s2 reaches the proposed node itself
        self.assertEqual(c["c"]["sessions"], 1)  # but not past it; s3 on a rejected node counts nowhere
        self.assertEqual(c["dead"]["sessions"], 0)
        self.assertEqual(c["top"]["sessions"], 1)

    def test_done_projects_counted_once(self):
        g = self.diamond()
        g.update_node("leaf", status="done")
        c = progress.contributions(g, [])
        self.assertEqual(c["top"]["done_projects"], 1)
        self.assertEqual(c["b"]["done_projects"], 1)


class FeedTest(unittest.TestCase):
    """The contribution feed of a node: the accepted links that count for it, (session, node) pairs, newest first."""

    diamond = ContributionTest.diamond

    def same_sessions_as_contributions(self, g, links, feed):
        c = progress.contributions(g, links)
        for nid in g.nodes:
            self.assertEqual(len({sid for sid, _ in feed[nid]}), c[nid]["sessions"], nid)

    def test_sessions_below_newest_first_once_per_node(self):
        g = self.diamond()
        links = [
            {"session_id": "s1", "node_id": "leaf", "status": "accepted", "session_last_ms": 10},
            {"session_id": "s1", "node_id": "b", "status": "accepted", "session_last_ms": 10},
            {"session_id": "s2", "node_id": "c", "status": "accepted", "session_last_ms": 30},
            {"session_id": "s3", "node_id": "c", "status": "proposed", "session_last_ms": 99},
            {"session_id": "s4", "node_id": "b", "status": "rejected", "session_last_ms": 50},
            {"session_id": "s5", "node_id": "top", "status": "accepted", "session_last_ms": 20},
        ]
        f = progress.feed(g, links)
        # s1 is on two nodes under top: one entry per node; equal times go by node id
        self.assertEqual(f["top"], [("s2", "c"), ("s5", "top"), ("s1", "b"), ("s1", "leaf")])
        self.assertEqual(f["b"], [("s1", "b"), ("s1", "leaf")])
        self.assertEqual(f["c"], [("s2", "c"), ("s1", "leaf")])  # the proposed s3 is not there
        self.assertEqual(f["leaf"], [("s1", "leaf")])
        self.same_sessions_as_contributions(g, links, f)

    def test_newer_record_first_when_session_times_tie(self):
        g = self.diamond()
        links = [{"session_id": "s1", "node_id": "b", "status": "accepted", "session_last_ms": 5, "at": 1},
                 {"session_id": "s2", "node_id": "c", "status": "accepted", "session_last_ms": 5, "at": 2},
                 {"session_id": "s3", "node_id": "leaf", "status": "accepted", "session_last_ms": 4, "at": 9}]
        self.assertEqual(progress.feed(g, links)["top"], [("s2", "c"), ("s1", "b"), ("s3", "leaf")])

    def test_fresh_session_activity_beats_the_record(self):
        """A record keeps the session's last activity from when it was written (a /goal link early in a long session);
        the session list knows a fresher one, and the feed goes by that."""
        g = self.diamond()
        links = [{"session_id": "s1", "node_id": "b", "status": "accepted", "session_last_ms": 10},
                 {"session_id": "s2", "node_id": "c", "status": "accepted", "session_last_ms": 30}]
        self.assertEqual(progress.feed(g, links, {"s1": 50})["top"], [("s1", "b"), ("s2", "c")])
        self.assertEqual(progress.feed(g, links, {"s1": None})["top"], [("s2", "c"), ("s1", "b")])

    def test_stops_where_contributions_stop(self):
        g = self.diamond()
        g.add_node("new", side="work", kind="project", node_id="new", parents=["b"], status="proposed")
        g.add_node("mid", side="work", kind="project", node_id="mid", parents=["c"], status="proposed")
        g.add_node("deep", side="work", kind="project", node_id="deep", parents=["mid"])
        g.add_node("dead", side="work", kind="project", node_id="dead", parents=["c"], status="rejected")
        links = [{"session_id": "s1", "node_id": "new", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s2", "node_id": "deep", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s3", "node_id": "dead", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s4", "node_id": "leaf", "status": "accepted", "session_last_ms": 1},
                 {"session_id": "s5", "node_id": "gone", "status": "accepted", "session_last_ms": 1}]
        f = progress.feed(g, links)
        self.assertEqual(f["new"], [("s1", "new")])  # a proposed node shows its own sessions
        self.assertEqual(f["b"], [("s4", "leaf")])  # but passes nothing up
        self.assertEqual(f["mid"], [("s2", "deep")])  # a session below reaches the proposed node
        self.assertEqual(f["c"], [("s4", "leaf")])  # and stops there; the rejected node's s3 is nowhere
        self.assertEqual(f["dead"], [])
        self.assertEqual(f["top"], [("s4", "leaf")])
        self.same_sessions_as_contributions(g, links, f)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        write_rules(gs.Store(self.dir))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["--dir", self.dir, *argv])
        return code, out.getvalue()

    def node_with_link(self, **link):
        self.run_cli("add", "Search", "--side", "work", "--id", "search")
        store = gs.Store(self.dir)
        store.append_link(dict({"session_id": "s1", "node_id": "search", "status": "accepted", "source": "manual"}, **link))
        return store

    def files(self, store):
        with open(store.graph_path, "rb") as g, open(store.links_path, "rb") as links:
            return g.read(), links.read()

    def test_edit_side_checks_the_sessions_of_the_node(self):
        rows = {"s1": {"id": "s1", "cwd": "D:\\work\\app", "last_cwd": None, "relocated": None}}
        for link in ({"side": "work"}, {}):  # the record names the side, or the session's folders do
            with self.subTest(link=link):
                shutil.rmtree(self.dir)
                write_rules(gs.Store(self.dir))
                store = self.node_with_link(**link)
                before = self.files(store)
                with mock.patch.object(cli, "_rows_by_id", return_value=rows), \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    code, _ = self.run_cli("edit", "search", "--side", "personal", "--title", "Other")
                self.assertNotEqual(code, 0)
                self.assertIn("s1", err.getvalue())
                self.assertEqual(self.files(store), before)

    def test_edit_side_is_allowed_when_no_session_stands_against_it(self):
        store = self.node_with_link(side="work")
        self.assertEqual(self.run_cli("edit", "search", "--side", "shared")[0], 0)
        self.assertEqual(store.load_graph().nodes["search"]["side"], "shared")

    def test_removed_node_does_not_hand_its_sessions_to_a_namesake(self):
        store = self.node_with_link(side="work")
        self.assertEqual(self.run_cli("rm", "search")[0], 0)
        self.run_cli("add", "Search", "--side", "work", "--id", "search")
        self.assertEqual([(l["status"], l["source"]) for l in store.links()], [("rejected", "manual")])

    def test_a_failed_write_leaves_no_temp_file(self):
        path = os.path.join(self.dir, "f.json")
        real = open

        def full(file, mode="r", *args, **kwargs):
            f = real(file, mode, *args, **kwargs)
            if str(file).endswith(".tmp"):
                f.write = mock.Mock(side_effect=OSError(28, "no space left"))
            return f

        with mock.patch("builtins.open", full), self.assertRaises(OSError):
            gs._write_bytes(path, b"x")
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith("f.json")], [])

    def test_two_copies_of_one_session_are_one_session(self):
        for project, mtime in (("z", 1_700_000_000), ("a", 1_700_000_100)):
            os.makedirs(os.path.join(self.dir, "projects", project))
            path = os.path.join(self.dir, "projects", project, "abc-1.jsonl")
            with open(path, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": project}}) + "\n")
            os.utime(path, (mtime, mtime))
        with mock.patch.object(cli, "PROJECTS", os.path.join(self.dir, "projects")), \
                mock.patch.object(cli, "_ag_roots_for_cli", return_value=[]):
            self.assertEqual(cli.find_session("abc")["first"], "a")
            real, stale = os.path.getmtime, os.path.join(self.dir, "projects", "z", "abc-1.jsonl")

            def getmtime(p):
                if p == stale:
                    raise FileNotFoundError(p)
                return real(p)

            with mock.patch("os.path.getmtime", getmtime):
                self.assertEqual(cli.find_session("abc")["first"], "a")

    def test_add_edge_show(self):
        self.assertEqual(self.run_cli("add", "Income", "--side", "shared", "--kind", "area", "--id", "income")[0], 0)
        self.run_cli("add", "Career", "--side", "shared", "--kind", "area", "--id", "career", "--parent", "income")
        self.run_cli("add", "Search", "--side", "work", "--id", "search", "--parent", "career",
                     "--criterion", "data", "--criterion", "model", "--ticket", "PROJ-123")
        code, out = self.run_cli("show")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        i_income = next(i for i, l in enumerate(lines) if "Income" in l)
        i_career = next(i for i, l in enumerate(lines) if "Career" in l)
        i_search = next(i for i, l in enumerate(lines) if "Search" in l)
        self.assertLess(i_income, i_career)
        self.assertLess(i_career, i_search)
        indent = lambda l: len(l) - len(l.lstrip())
        self.assertLess(indent(lines[i_income]), indent(lines[i_career]))
        self.assertLess(indent(lines[i_career]), indent(lines[i_search]))
        self.assertIn("0%", lines[i_search])
        g = gs.Store(self.dir).load_graph()
        self.assertEqual(g.nodes["search"]["match"]["tickets"], ["PROJ-123"])

    def test_show_side_filter(self):
        self.run_cli("add", "Top", "--side", "shared", "--kind", "area", "--id", "top")
        self.run_cli("add", "Job thing", "--side", "work", "--id", "w", "--parent", "top")
        self.run_cli("add", "Hobby thing", "--side", "personal", "--id", "p", "--parent", "top")
        _, out = self.run_cli("show", "--side", "personal")
        self.assertIn("Hobby thing", out)  # positive control
        self.assertIn("Top", out)
        self.assertNotIn("Job thing", out)

    def test_multi_parent_printed_once_in_full(self):
        self.run_cli("add", "A", "--side", "work", "--kind", "area", "--id", "a")
        self.run_cli("add", "B", "--side", "work", "--kind", "area", "--id", "b")
        self.run_cli("add", "Shared child", "--side", "work", "--id", "x", "--parent", "a", "--parent", "b")
        self.run_cli("add", "Grandchild", "--side", "work", "--id", "y", "--parent", "x")
        _, out = self.run_cli("show")
        self.assertEqual(out.count("Shared child"), 2)
        self.assertEqual(out.count("Grandchild"), 1)

    def test_forbidden_edge_is_an_error(self):
        self.run_cli("add", "Hobby", "--side", "personal", "--id", "p")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_cli("add", "Job", "--side", "work", "--id", "w", "--parent", "p")
        self.assertEqual(code, 2)
        self.assertNotIn("w", gs.Store(self.dir).load_graph().nodes)

    def test_link_side_check(self):
        self.run_cli("add", "Hobby", "--side", "personal", "--id", "p")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_cli("link", "s-work", "p", "--cwd", "D:\\work\\app")
        self.assertEqual(code, 2)
        self.assertEqual(gs.Store(self.dir).links(), [])
        code, _ = self.run_cli("link", "s-dev", "p", "--cwd", "D:\\personal\\sideproj", "--summary", "ok")
        self.assertEqual(code, 0)  # positive control: the same node from its own side
        self.assertEqual([l["session_id"] for l in gs.Store(self.dir).links()], ["s-dev"])

    def test_link_checks_the_node_as_it_is_when_the_link_is_written(self):
        """Reading a transcript takes a while: a node moved to the other side meanwhile takes no work session."""
        self.run_cli("add", "Job", "--side", "work", "--id", "w")
        real = gs.Store.side_of

        def side_of(store, cwd):
            with store.edit() as g:
                g.update_node("w", side="personal")
            return real(store, cwd)

        with mock.patch.object(gs.Store, "side_of", side_of), contextlib.redirect_stderr(io.StringIO()):
            code, _ = self.run_cli("link", "s-work", "w", "--cwd", "D:\\work\\app")
        self.assertEqual(code, 2)
        self.assertEqual(gs.Store(self.dir).links(), [])

    def test_edge_note_keeps_weight(self):
        """`--note` on an existing edge changed the weight to None and dropped the note."""
        self.run_cli("add", "P", "--side", "work", "--id", "p")
        self.run_cli("add", "C", "--side", "work", "--id", "c")
        self.run_cli("edge", "c", "p", "--weight", "0.4")
        self.assertEqual(self.run_cli("edge", "c", "p", "--note", "main contribution")[0], 0)
        e = gs.Store(self.dir).load_graph().edge("c", "p")
        self.assertEqual((e["weight"], e["note"]), (0.4, "main contribution"))
        self.run_cli("edge", "c", "p", "--weight", "0.6")
        e = gs.Store(self.dir).load_graph().edge("c", "p")
        self.assertEqual((e["weight"], e["note"]), (0.6, "main contribution"))

    def test_bad_branch_regex_refused(self):
        """A broken regex must not reach the graph."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, _ = self.run_cli("add", "X", "--side", "work", "--id", "x", "--branch-match", "(")
            self.assertEqual(code, 2)
            self.run_cli("add", "Y", "--side", "work", "--id", "y")
            code, _ = self.run_cli("edit", "y", "--branch-match", "[")
        self.assertEqual(code, 2)
        g = gs.Store(self.dir).load_graph()
        self.assertNotIn("x", g.nodes)
        self.assertEqual(g.nodes["y"]["match"]["branch"], [])

    def test_manual_estimate_is_the_latest(self):
        """A manual estimate without a transcript had no session time and never won."""
        self.run_cli("add", "P", "--side", "work", "--id", "p")
        st = gs.Store(self.dir)
        st.append_link({"session_id": "old", "node_id": "p", "progress_estimate": 20, "session_last_ms": 1000})
        self.run_cli("link", "manual-s", "p", "--cwd", "D:\\work\\app", "--progress", "70")
        _, out = self.run_cli("show")
        self.assertIn("70%", out)

    def test_link_from_transcript_carries_active_time(self):
        """A session linked only by hand (/goal) showed 0 h: the record had no active_ms."""
        sid = "cccccccc-0000-0000-0000-000000000001"
        projects = os.path.join(self.dir, "projects")
        os.makedirs(os.path.join(projects, "slug"))
        stamps = ["10:00:00", "10:02:00", "10:05:00", "10:06:00", "12:00:00", "12:00:30"]  # pause 10:06-12:00
        with open(os.path.join(projects, "slug", sid + ".jsonl"), "w", encoding="utf-8", newline="\n") as f:
            for i, t in enumerate(stamps):
                role = "user" if i % 2 == 0 else "assistant"
                msg = {"role": role, "content": "task" if role == "user" else [{"type": "text", "text": "ok"}]}
                if role == "assistant":
                    msg.update(id=f"m{i}", model="claude-opus-5-5", usage={"output_tokens": 10})
                f.write(json.dumps({"type": role, "message": msg, "cwd": "D:\\personal\\x",
                                    "timestamp": f"2026-11-20T{t}.000Z"}, ensure_ascii=False) + "\n")
        self.run_cli("add", "P", "--side", "personal", "--id", "p")
        with mock.patch.object(cli, "PROJECTS", projects):
            self.assertEqual(self.run_cli("link", sid, "p")[0], 0)
        rec = gs.Store(self.dir).links()[0]
        self.assertEqual(rec["active_ms"], (2 + 3 + 1 + 0.5) * 60_000)  # 10:00-10:06 and 12:00-12:00:30
        self.assertEqual(rec["out_tokens"], 30)
        st = gs.Store(self.dir)
        self.assertEqual(progress.contributions(st.load_graph(), st.links())["p"]["active_ms"], 390_000)


class MergeSourcesTest(unittest.TestCase):
    def test_automatic_rejection_on_target_does_not_block_merge(self):
        """A rejection the classifier or a rule wrote is nobody's decision: the accepted link from the merged node
        moves onto the target. A person's rejection there stays (positive control)."""
        from sessionbrowser.goals import web
        for source, moves in (("classifier", True), ("rule", True), ("manual", False), ("goal-cmd", False)):
            with self.subTest(source=source):
                links = [{"session_id": "s", "node_id": "a", "status": "accepted", "source": "classifier"},
                         {"session_id": "s", "node_id": "b", "status": "rejected", "source": source}]
                out = web._merged_links(links, "a", "b")
                self.assertEqual([l["status"] for l in out], ["accepted"] if moves else [])


class StaleLockTest(unittest.TestCase):
    """A waiter must not delete a fresh lock another process took a moment ago."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "graph.lock")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, token):
        with open(self.path, "wb") as f:
            f.write(token.encode())

    def test_breaks_only_the_lock_it_saw(self):
        self.write("old-token")
        self.assertTrue(gs._break_stale_lock(self.path, b"old-token"))
        self.assertFalse(os.path.exists(self.path))
        self.write("fresh-token")  # someone took the lock between our check and our break
        self.assertFalse(gs._break_stale_lock(self.path, b"old-token"))
        with open(self.path, "rb") as f:
            self.assertEqual(f.read(), b"fresh-token")
        self.assertEqual(os.listdir(self.dir), ["graph.lock"])  # no leftovers

    def test_gone_lock(self):
        self.assertFalse(gs._break_stale_lock(self.path, b"x"))

    def test_permission_error_on_create_is_waited_out(self):
        """Windows raises PermissionError, not FileExistsError, while another process deletes the lock file.
        Deterministic: the stress test only hits this by chance."""
        store = gs.Store(self.dir)
        real_open, calls = os.open, []

        def busy_once(path, *a, **kw):
            if path == store.lock_path and not calls:
                calls.append(path)
                raise PermissionError(13, "busy")
            return real_open(path, *a, **kw)

        with mock.patch.object(gs.os, "open", busy_once):
            with store.edit(wait=2) as g:
                g.add_node("a", side="work", kind="project", node_id="a")
        self.assertEqual(calls, [store.lock_path])  # the error really happened
        self.assertIn("a", store.load_graph().nodes)


class AntigravitySessionLookup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.projects = os.path.join(self.tmp.name, "projects")
        os.makedirs(self.projects)

    def test_patched_projects_does_not_read_real_antigravity(self):
        from sessionbrowser import antigravity as ag
        with mock.patch.object(cli, "PROJECTS", self.projects), \
                mock.patch.object(cli, "AG_ROOTS", None), \
                mock.patch.object(ag, "load_index", side_effect=AssertionError("must not read real Antigravity")):
            with self.assertRaises(gs.GoalError):
                cli.find_session("11111111")

    def test_find_session_finds_antigravity_when_roots_configured(self):
        from sessionbrowser import antigravity as ag
        sid = "11111111-1111-4111-8111-111111111111"
        fake = {"id": sid, "source": "antigravity", "cwd": self.tmp.name, "last_cwd": self.tmp.name, "relocated": None}
        with mock.patch.object(cli, "PROJECTS", self.projects), \
                mock.patch.object(cli, "AG_ROOTS", [("Antigravity App", "app", self.tmp.name)]), \
                mock.patch.object(cli, "AG_CACHE", os.path.join(self.tmp.name, "c.json")), \
                mock.patch.object(ag, "load_index", return_value=([fake], 0)):
            self.assertEqual(cli.find_session(sid[:8])["id"], sid)

    def test_codex_is_read_only_when_configured_or_with_the_real_projects(self):
        from sessionbrowser import codex
        sid = "01990000-0000-7000-8000-000000000001"
        with mock.patch.multiple(cli, PROJECTS=self.projects, AG_ROOTS=[]), \
                mock.patch.object(codex, "load_index", side_effect=AssertionError("must not read real Codex")):
            with self.assertRaises(gs.GoalError):
                cli.find_session(sid[:8])
        with mock.patch.multiple(cli, PROJECTS=self.projects, AG_ROOTS=[], CODEX_HOMES=[self.tmp.name]), \
                mock.patch.object(codex, "load_index", return_value=([{"id": sid, "source": "codex"}], 0)):
            self.assertEqual(cli.find_session(sid[:8])["id"], sid)


if __name__ == "__main__":
    unittest.main()
