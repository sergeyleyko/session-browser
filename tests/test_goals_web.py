"""Tests for the goal routes of the server (/api/goals) and the actions behind them (sessionbrowser/goals/web.py).

Every test runs a real server on a free port against a temporary GOALS_DIR, so the token and Host checks, the
JSON shape and the files on disk are all checked together.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_goals_web.py
"""
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from sessionbrowser import server
from sessionbrowser.goals import progress
from sessionbrowser.goals import store as gs
from goals_testutil import write_rules

W1, W2, P1 = "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002", "bbbbbbbb-0000-0000-0000-000000000001"
ROWS = {
    W1: {"id": W1, "title": "Search: data", "cwd": "D:\\work\\ml", "last_cwd": None, "relocated": None, "last_ms": 2000},
    W2: {"id": W2, "title": "Search: weights", "cwd": "C:\\Users\\x", "last_cwd": "D:\\work\\ml", "relocated": None, "last_ms": 3000},
    P1: {"id": P1, "title": "Side project", "cwd": "D:\\personal\\sideproj", "last_cwd": None, "relocated": None, "last_ms": 1000},
}


def seed(root):
    """career(shared area) <- app(work area) <- search(work project, 2 criteria) <- data(work project)
    career <- pet(personal project); prop: a proposed work node under app."""
    st = write_rules(gs.Store(root))
    with st.edit() as g:
        g.add_node("Career", "shared", "area", node_id="career")
        g.add_node("App", "work", "area", node_id="app", parents=["career"])
        g.add_node("Search", "work", "project", node_id="search", parents=["app"], criteria=["weights", "metric"])
        g.add_node("Data", "work", "project", node_id="data", parents=["search"], weight=0.5)
        g.add_node("Pet project", "personal", "project", node_id="pet", parents=["career"])
        g.add_node("Prices", "work", "project", node_id="prop", parents=["app"], status="proposed",
                   criteria=["tariffs"], created_by="classifier")
    st.append_links([
        {"session_id": W1, "node_id": "data", "status": "proposed", "source": "classifier", "side": "work",
         "summary": "data collected", "criteria_done": [], "confidence": 0.6, "active_ms": 3_600_000,
         "out_tokens": 1000, "session_last_ms": 2000},
        {"session_id": W1, "node_id": "search", "role": "also", "status": "proposed", "source": "classifier",
         "side": "work", "summary": "weights", "criteria_done": ["weights"], "confidence": 0.5, "session_last_ms": 2000},
        {"session_id": W2, "node_id": "search", "status": "accepted", "source": "classifier", "side": "work",
         "summary": "trained", "criteria_done": [], "confidence": 0.9, "active_ms": 7_200_000, "session_last_ms": 3000},
        {"session_id": W2, "node_id": "prop", "role": "also", "status": "proposed", "source": "classifier",
         "side": "work", "summary": "tariffs", "criteria_done": ["tariffs"],
         "confidence": 0.4, "session_last_ms": 3000},
        {"session_id": P1, "node_id": "pet", "status": "accepted", "source": "rule", "side": "personal",
         "summary": "", "criteria_done": [], "confidence": 1, "session_last_ms": 1000},
    ])
    return st


def data_contrib(root, nid):
    st = gs.Store(root)
    return progress.contributions(st.load_graph(), st.links())[nid]["sessions"]


class GoalsApiTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.st = seed(self.dir)
        env = mock.patch.dict(os.environ, {"GOALS_DIR": self.dir})
        env.start()
        self.addCleanup(env.stop)
        rows = mock.patch.object(server.State, "rows", dict(ROWS))
        rows.start()
        self.addCleanup(rows.stop)
        self.srv = server.Server(("127.0.0.1", 0), server.Handler)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close(), t.join(5)))
        self.addCleanup(shutil.rmtree, self.dir, True)

    # ------------------------------------------------------------ helpers

    def call(self, method, path, body=None, token=True, lang="en", host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Host": host or f"127.0.0.1:{self.port}", "X-Lang": lang}
            if token:
                headers["X-Token"] = server.TOKEN
            data = None if body is None else json.dumps(body).encode("utf-8")
            if data is not None:
                headers["Content-Type"] = "application/json"
            c.request(method, path, body=data, headers=headers)
            r = c.getresponse()
            return r.status, json.loads(r.read().decode("utf-8"))
        finally:
            c.close()

    def act(self, expect=200, **body):
        code, data = self.call("POST", "/api/goals", body)
        self.assertEqual(code, expect, data)
        return data

    def files(self):
        out = []
        for name in ("graph.json", "links.jsonl"):
            with open(os.path.join(self.dir, name), "rb") as f:
                out.append(f.read())
        return out

    def link(self, sid, nid):
        return next(l for l in gs.Store(self.dir).links() if l["session_id"] == sid and l["node_id"] == nid)

    # ------------------------------------------------------------ access

    def test_token_and_host_are_checked(self):
        # no body: the server answers 403 before reading it, and on Windows an unread body resets the connection
        self.assertEqual(self.call("GET", "/api/goals", token=False)[0], 403)
        self.assertEqual(self.call("POST", "/api/goals", token=False)[0], 403)
        self.assertEqual(self.call("POST", "/api/goals", host="evil.example:80")[0], 403)
        self.assertEqual(self.call("POST", "/api/goals")[0], 400)  # the same request with both passes the checks

    def test_goals_dir_is_read_per_request(self):
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        with gs.Store(other).edit() as g:
            g.add_node("Other", "personal", "area", node_id="other")
        with mock.patch.dict(os.environ, {"GOALS_DIR": other}):
            code, data = self.call("GET", "/api/goals")
        self.assertEqual(code, 200)
        self.assertEqual(set(data["nodes"]), {"other"})

    # ------------------------------------------------------------ reading

    def test_snapshot_numbers_come_from_progress(self):
        code, data = self.call("GET", "/api/goals")
        self.assertEqual(code, 200)
        g, links = self.st.load_graph(), self.st.links()
        self.assertEqual(data["progress"], progress.node_progress(g, links))
        self.assertEqual(data["contrib"], progress.contributions(g, links))
        self.assertEqual(set(data["nodes"]), {"career", "app", "search", "data", "pet", "prop"})
        self.assertIn({"child": "data", "parent": "search", "weight": 0.5, "note": ""}, data["edges"])

    def test_snapshot_links_carry_session_facts(self):
        data = self.call("GET", "/api/goals")[1]
        l = next(l for l in data["links"] if l["session_id"] == W2 and l["node_id"] == "search")
        self.assertEqual((l["title"], l["cwd"], l["last_ms"]), ("Search: weights", "D:\\work\\ml", 3000))
        self.assertEqual(len(data["links"]), 5)  # current links only, one per (session, node)

    def test_snapshot_carries_the_feed(self):
        feed = self.call("GET", "/api/goals")[1]["feed"]
        # accepted links only (W1 and W2 on prop are proposals), from below, newest session first
        self.assertEqual(feed["career"], [[W2, "search"], [P1, "pet"]])
        self.assertEqual(feed["app"], [[W2, "search"]])
        self.assertEqual((feed["data"], feed["prop"], feed["pet"]), ([], [], [[P1, "pet"]]))
        server.State.rows[P1] = dict(ROWS[P1], last_ms=9000)  # the session went on after its link was written
        self.assertEqual(self.call("GET", "/api/goals")[1]["feed"]["career"], [[P1, "pet"], [W2, "search"]])

    def test_inbox_groups_proposed_links_by_session(self):
        inbox = self.call("GET", "/api/goals")[1]["inbox"]
        self.assertEqual([s["session_id"] for s in inbox["sessions"]], [W2, W1])  # newest session first
        w1 = inbox["sessions"][1]
        self.assertEqual(w1["title"], "Search: data")
        self.assertEqual(sorted(l["node_id"] for l in w1["links"]), ["data", "search"])
        self.assertEqual(inbox["nodes"], ["prop"])

    def test_inbox_drops_links_of_rejected_nodes(self):
        self.act(action="node_status", node_id="prop", status="rejected")
        inbox = self.call("GET", "/api/goals")[1]["inbox"]
        self.assertEqual([s["session_id"] for s in inbox["sessions"]], [W1])
        self.assertEqual(inbox["nodes"], [])

    # ------------------------------------------------------------ links

    def test_accept_link_is_manual(self):
        data = self.act(action="link_status", session_id=W1, node_id="data", status="accepted")
        l = self.link(W1, "data")
        self.assertEqual((l["status"], l["source"]), ("accepted", "manual"))
        self.assertEqual(l["summary"], "data collected")  # the rest of the record is kept
        self.assertEqual(l["active_ms"], 3_600_000)
        self.assertEqual(data["goals"]["contrib"]["data"]["sessions"], 1)  # the answer carries the new state

    def test_reject_link_is_manual(self):
        self.act(action="link_status", session_id=W2, node_id="search", status="rejected")
        l = self.link(W2, "search")
        self.assertEqual((l["status"], l["source"]), ("rejected", "manual"))
        self.assertEqual((l["active_ms"], l["session_last_ms"]), (7_200_000, 3000))  # stats kept for a re-accept

    def test_link_status_unknown_link(self):
        before = self.files()
        data = self.act(expect=400, action="link_status", session_id=P1, node_id="data", status="accepted")
        self.assertIn("has no link to node", data["error"])
        self.assertEqual(self.files(), before)

    def test_link_status_proposed_is_refused(self):
        before = self.files()
        self.act(expect=400, action="link_status", session_id=W2, node_id="search", status="proposed")
        self.assertEqual(self.files(), before)

    def test_move_link(self):
        self.act(action="link_move", session_id=W1, node_id="data", to="prop")
        old, new = self.link(W1, "data"), self.link(W1, "prop")
        self.assertEqual((old["status"], old["source"]), ("rejected", "manual"))
        self.assertEqual((new["status"], new["source"]), ("accepted", "manual"))
        self.assertEqual(new["summary"], "data collected")
        # the session's stats travel with it: contribution takes hours and tokens from these fields
        self.assertEqual((new["active_ms"], new["out_tokens"], new["session_last_ms"]), (3_600_000, 1000, 2000))
        self.assertEqual(self.call("GET", "/api/goals")[1]["contrib"]["prop"]["active_ms"], 3_600_000)

    def test_moved_link_drops_what_belongs_to_the_old_node(self):
        self.st.append_link(dict(self.link(W1, "search"), progress_estimate=40))
        self.act(action="link_move", session_id=W1, node_id="search", to="prop")
        new = self.link(W1, "prop")
        self.assertEqual(new["criteria_done"], [])  # criteria named for another node mean nothing here
        self.assertNotIn("progress_estimate", new)
        self.assertEqual(self.link(W1, "search")["criteria_done"], ["weights"])

    def test_move_link_across_sides_is_refused(self):
        before = self.files()
        data = self.act(expect=400, action="link_move", session_id=W1, node_id="data", to="pet")
        self.assertIn("the sides do not mix", data["error"])
        self.assertEqual(self.files(), before)

    def test_move_link_side_from_session_folders_when_record_has_none(self):
        self.st.append_link({"session_id": W2, "node_id": "app", "status": "proposed", "source": "classifier"})
        before = self.files()
        self.act(expect=400, action="link_move", session_id=W2, node_id="app", to="pet")  # W2 ended in D:\work
        self.assertEqual(self.files(), before)

    def test_apply_criteria(self):
        data = self.act(action="link_criteria", session_id=W1, node_id="search")
        crit = gs.Store(self.dir).load_graph().nodes["search"]["criteria"]
        self.assertEqual([c["done"] for c in crit], [True, False])
        self.assertIn("1", data["message"])
        self.assertEqual(self.link(W1, "search")["status"], "proposed")  # applying criteria does not accept the link

    def test_move_link_side_from_the_old_node_when_nothing_else_tells(self):
        self.st.append_link({"session_id": "unknown-session", "node_id": "data", "status": "proposed",
                             "source": "manual"})
        before = self.files()
        self.act(expect=400, action="link_move", session_id="unknown-session", node_id="data", to="pet")
        self.assertEqual(self.files(), before)
        self.act(action="link_move", session_id="unknown-session", node_id="data", to="career")  # shared is fine

    def test_apply_criteria_of_rejected_link_refused(self):
        self.act(action="link_status", session_id=W1, node_id="search", status="rejected")
        before = self.files()
        self.act(expect=400, action="link_criteria", session_id=W1, node_id="search")
        self.assertEqual(self.files(), before)

    def test_bad_field_types_are_400(self):
        before = self.files()
        for body in ({"action": "node_add", "title": "X", "side": "work", "kind": "area", "node_id": ["x"]},
                     {"action": "node_add", "title": "X", "side": "work", "kind": "area", "node_id": "<img>"},
                     {"action": "node_add", "title": "X", "side": "work", "kind": "area", "parent": ["app"]},
                     {"action": "edge_add", "child": ["data"], "parent": "app"},
                     {"action": "node_update", "node_id": "app", "description": {"a": 1}},
                     {"action": "criterion", "node_id": "search", "index": 0, "done": "false"},
                     {"action": "link_status", "session_id": W1, "node_id": ["data"], "status": "accepted"}):
            with self.subTest(body=body):
                self.act(expect=400, **body)
        self.assertEqual(self.files(), before)

    def test_reading_does_not_create_the_goals_folder(self):
        missing = os.path.join(self.dir, "not-yet")
        with mock.patch.dict(os.environ, {"GOALS_DIR": missing}):
            code, data = self.call("GET", "/api/goals")
        self.assertEqual(code, 200)
        self.assertEqual((data["nodes"], data["links"]), ({}, []))
        self.assertFalse(os.path.exists(missing))

    def test_apply_criteria_nothing_matches(self):
        self.st.append_link({"session_id": W2, "node_id": "data", "status": "proposed", "source": "classifier",
                             "criteria_done": ["another node's criterion"]})
        before = self.files()
        self.act(expect=400, action="link_criteria", session_id=W2, node_id="data")
        self.assertEqual(self.files(), before)

    # ------------------------------------------------------------ nodes

    def test_accept_and_reject_proposed_node(self):
        self.act(action="node_status", node_id="prop", status="active")
        self.assertEqual(gs.Store(self.dir).load_graph().nodes["prop"]["status"], "active")
        self.act(action="node_status", node_id="prop", status="rejected")
        self.assertEqual(gs.Store(self.dir).load_graph().nodes["prop"]["status"], "rejected")

    def test_bad_status_is_400(self):
        before = self.files()
        self.act(expect=400, action="node_status", node_id="prop", status="maybe")
        self.assertEqual(self.files(), before)

    def test_add_node(self):
        data = self.act(action="node_add", title="New metric", side="work", kind="project", parent="app",
                        description="something", criteria=["one", " ", "two"])
        nid = data["id"]
        g = gs.Store(self.dir).load_graph()
        n = g.nodes[nid]
        self.assertEqual((n["title"], n["side"], n["kind"], n["status"], n["description"]),
                         ("New metric", "work", "project", "active", "something"))
        self.assertEqual([c["text"] for c in n["criteria"]], ["one", "two"])
        self.assertEqual(g.parents(nid), ["app"])
        self.assertEqual(n["created_by"], "manual")

    def test_add_node_wrong_side_parent_changes_nothing(self):
        before = self.files()
        data = self.act(expect=400, action="node_add", title="Private", side="personal", kind="project", parent="app")
        self.assertIn("cannot hang under", data["error"])
        self.assertEqual(self.files(), before)

    def test_update_node(self):
        self.act(action="node_update", node_id="search", title="Search v2", description="d", kind="area",
                 status="paused")
        n = gs.Store(self.dir).load_graph().nodes["search"]
        self.assertEqual((n["title"], n["description"], n["kind"], n["status"]), ("Search v2", "d", "area", "paused"))

    def test_update_node_ignores_unknown_fields(self):
        self.act(action="node_update", node_id="search", created_by="evil", title="S")
        self.assertEqual(gs.Store(self.dir).load_graph().nodes["search"]["created_by"], "manual")

    def test_update_node_side_checked(self):
        before = self.files()
        self.act(expect=400, action="node_update", node_id="data", side="personal")
        self.assertEqual(self.files(), before)

    def test_side_change_refused_while_sessions_of_the_old_side_are_linked(self):
        before = self.files()
        data = self.act(expect=400, action="node_update", node_id="pet", side="work")  # no edge breaks: career is shared
        self.assertIn("personal", data["error"])
        self.assertEqual(self.files(), before)
        self.act(action="node_update", node_id="pet", side="shared")  # a personal session may sit on a shared node
        self.act(action="link_status", session_id=P1, node_id="pet", status="rejected")
        self.act(action="node_update", node_id="pet", side="work")  # a rejected link does not hold it
        self.assertEqual(gs.Store(self.dir).load_graph().nodes["pet"]["side"], "work")

    def test_side_change_reads_the_side_from_the_session_folders(self):
        self.act(action="node_add", title="Under career", side="shared", kind="area", parent="career", node_id="sh")
        self.st.append_link({"session_id": W2, "node_id": "sh", "status": "accepted", "source": "manual"})
        before = self.files()
        self.act(expect=400, action="node_update", node_id="sh", side="personal")  # W2 ended in D:\work
        self.assertEqual(self.files(), before)

    def test_criteria_edit(self):
        self.act(action="criterion", node_id="search", index=1, done=True)
        self.act(action="criterion_add", node_id="search", text="release")
        crit = gs.Store(self.dir).load_graph().nodes["search"]["criteria"]
        self.assertEqual([(c["text"], c["done"]) for c in crit], [("weights", False), ("metric", True), ("release", False)])
        self.act(expect=400, action="criterion", node_id="search", index=7, done=True)
        self.act(expect=400, action="criterion_add", node_id="search", text="  ")

    def test_delete_node_rejects_its_links(self):
        data = self.act(action="node_delete", node_id="data")
        self.assertNotIn("data", {l["node_id"] for l in data["goals"]["links"]})
        g = gs.Store(self.dir).load_graph()
        self.assertNotIn("data", g.nodes)
        self.assertEqual(self.link(W1, "data")["status"], "rejected")  # a new node with this id finds nothing
        self.assertEqual(self.link(W1, "data")["source"], "manual")

    # ------------------------------------------------------------ edges

    def test_edges(self):
        self.act(action="edge_add", child="prop", parent="search", weight=0.25)
        g = gs.Store(self.dir).load_graph()
        self.assertEqual(g.edge("prop", "search")["weight"], 0.25)
        self.act(action="edge_weight", child="prop", parent="search", weight=None)
        self.assertIsNone(gs.Store(self.dir).load_graph().edge("prop", "search")["weight"])
        self.act(action="edge_remove", child="prop", parent="search")
        self.assertIsNone(gs.Store(self.dir).load_graph().edge("prop", "search"))

    def test_edge_errors_change_nothing(self):
        before = self.files()
        self.act(expect=400, action="edge_add", child="app", parent="data")  # cycle
        self.act(expect=400, action="edge_add", child="pet", parent="app")  # personal under work
        self.act(expect=400, action="edge_weight", child="data", parent="search", weight=1.5)
        self.act(expect=400, action="edge_weight", child="data", parent="search", weight="0.5")
        self.act(expect=400, action="edge_remove", child="pet", parent="app")
        self.assertEqual(self.files(), before)

    # ------------------------------------------------------------ merge

    def test_merge(self):
        # prop (proposed, under app, one criterion, W2 proposed) into data (under search, W1 proposed)
        self.st.append_link({"session_id": W1, "node_id": "prop", "status": "accepted", "source": "classifier",
                             "summary": "duplicate", "active_ms": 5000, "out_tokens": 7, "session_last_ms": 2000})
        self.act(action="merge", node_id="prop", into="data")
        g = gs.Store(self.dir).load_graph()
        self.assertNotIn("prop", g.nodes)
        self.assertEqual(sorted(g.parents("data")), ["app", "search"])  # prop's parent edge moved
        self.assertEqual([c["text"] for c in g.nodes["data"]["criteria"]], ["tariffs"])
        moved = self.link(W2, "data")
        # nobody decided this one: it stays the classifier's proposal, the classifier may still revise it
        self.assertEqual((moved["status"], moved["source"], moved["summary"]), ("proposed", "classifier", "tariffs"))
        # W1 was accepted on prop and only proposed on data: the person's acceptance wins, it is not downgraded
        w1 = self.link(W1, "data")
        self.assertEqual((w1["status"], w1["source"], w1["summary"]), ("accepted", "manual", "duplicate"))
        # a moved record keeps the session's stats
        self.assertEqual((w1["active_ms"], w1["out_tokens"], w1["session_last_ms"]), (5000, 7, 2000))
        self.assertEqual(moved["session_last_ms"], 3000)
        self.assertEqual(self.link(W2, "prop")["status"], "rejected")
        self.assertEqual(self.link(W1, "prop")["status"], "rejected")
        self.assertEqual(data_contrib(self.dir, "data"), 1)

    def test_merge_keeps_the_stronger_record_of_the_target(self):
        # W2 is accepted on search and only proposed on prop: search's record stays as it is
        self.act(action="merge", node_id="prop", into="search")
        l = self.link(W2, "search")
        self.assertEqual((l["status"], l["source"], l["summary"]), ("accepted", "classifier", "trained"))

    def test_merge_never_overrules_a_person_on_the_target(self):
        # W2: a person rejected it on search, accepted it on prop; W1: proposed on both data and search
        self.act(action="link_status", session_id=W2, node_id="search", status="rejected")
        self.act(action="link_status", session_id=W2, node_id="prop", status="accepted")
        self.act(action="merge", node_id="prop", into="search")
        self.assertEqual(self.link(W2, "search")["status"], "rejected")
        self.act(action="merge", node_id="data", into="search")
        l = self.link(W1, "search")
        self.assertEqual((l["status"], l["summary"]), ("proposed", "weights"))  # equal: the target's record stays

    def test_merge_refused_on_bad_link_record_changes_nothing(self):
        # a hand-edited record the store refuses to write again: the graph must not be merged without its links
        with open(os.path.join(self.dir, "links.jsonl"), "ab") as f:
            f.write((json.dumps({"session_id": P1, "node_id": "prop", "status": "accepted", "source": "manual",
                                 "progress_estimate": 150}) + "\n").encode("utf-8"))
        before = self.files()
        self.act(expect=400, action="merge", node_id="prop", into="data")
        self.assertEqual(self.files(), before)
        self.assertEqual(os.listdir(os.path.join(self.dir, "backups")), [])

    def test_delete_refused_on_bad_link_record_changes_nothing(self):
        with open(os.path.join(self.dir, "links.jsonl"), "ab") as f:
            f.write((json.dumps({"session_id": P1, "node_id": "prop", "status": "accepted", "source": "manual",
                                 "role": "boss"}) + "\n").encode("utf-8"))
        before = self.files()
        self.act(expect=400, action="node_delete", node_id="prop")
        self.assertEqual(self.files(), before)

    def test_merge_moves_children_and_keeps_weights(self):
        self.act(action="edge_add", child="prop", parent="search", weight=0.3)
        self.act(action="node_add", title="Tariffs-1", side="work", kind="project", parent="prop", node_id="t1")
        self.act(action="merge", node_id="prop", into="data")
        g = gs.Store(self.dir).load_graph()
        self.assertNotIn("prop", g.nodes)
        self.assertEqual(g.parents("t1"), ["data"])
        self.assertEqual(sorted(g.parents("data")), ["app", "search"])
        self.assertEqual(g.edge("data", "search")["weight"], 0.5)  # data's own edge wins over prop's 0.3

    def test_merge_refused_on_cycle_changes_nothing(self):
        # app's child search would hang under data, which is below search
        before = self.files()
        data = self.act(expect=400, action="merge", node_id="app", into="data")
        self.assertIn("makes a cycle", data["error"])
        self.assertEqual(self.files(), before)
        self.assertEqual(os.listdir(os.path.join(self.dir, "backups")), [])

    def test_merge_refused_across_sides_changes_nothing(self):
        before = self.files()
        data = self.act(expect=400, action="merge", node_id="pet", into="data")
        self.assertIn("only nodes of the same side can be merged", data["error"])
        self.assertEqual(self.files(), before)

    def test_merge_refused_on_weight_sum_changes_nothing(self):
        self.act(action="node_add", title="X", side="work", kind="project", parent="search", weight=0.5, node_id="x")
        self.act(action="node_add", title="Y", side="work", kind="project", parent="app", node_id="y")
        self.act(action="node_add", title="Y1", side="work", kind="project", parent="y", weight=0.6, node_id="y1")
        before = self.files()
        self.act(expect=400, action="merge", node_id="y", into="search")  # y1 0.6 + data 0.5 + x 0.5 > 1
        self.assertEqual(self.files(), before)

    def test_merge_into_itself_or_missing(self):
        self.act(expect=400, action="merge", node_id="data", into="data")
        self.act(expect=400, action="merge", node_id="data", into="nope")

    # ------------------------------------------------------------ errors and language

    def test_unknown_action(self):
        self.act(expect=400, action="explode")

    def test_error_in_english(self):
        code, data = self.call("POST", "/api/goals", {"action": "edge_add", "child": "app", "parent": "data"}, lang="en")
        self.assertEqual(code, 400)
        self.assertIn("cycle", data["error"])
        code, data = self.call("POST", "/api/goals", {"action": "merge", "node_id": "pet", "into": "data"}, lang="en")
        self.assertIn("side", data["error"])
        code, data = self.call("POST", "/api/goals", {"action": "explode"}, lang="en")
        self.assertIn("unknown action", data["error"])

    def test_message_in_english(self):
        code, data = self.call("POST", "/api/goals", {"action": "node_status", "node_id": "prop", "status": "active"},
                               lang="en")
        self.assertEqual(code, 200)
        self.assertEqual(data["message"], "«Prices»: status active")  # the node's title is the user's, kept as is

    def test_error_and_message_in_russian(self):
        """X-Lang: ru gets the Russian catalog. The expected texts are Cyrillic on purpose."""
        code, data = self.call("POST", "/api/goals", {"action": "edge_add", "child": "app", "parent": "data"}, lang="ru")
        self.assertEqual((code, data["error"]), (400, "ребро app -> data даёт цикл"))
        code, data = self.call("POST", "/api/goals", {"action": "node_status", "node_id": "prop", "status": "active"},
                               lang="ru")
        self.assertEqual((code, data["message"]), (200, "«Prices»: статус active"))

    def test_a_graph_spoilt_by_hand_is_told_in_the_language_of_the_page(self):
        path = os.path.join(self.dir, "graph.json")
        with open(path, encoding="utf-8") as f:
            graph = json.load(f)
        graph["nodes"]["app"]["kind"] = "goal"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(graph, f)
        for lang, expected in (("en", "kind 'goal': must be one of project, area"), ("ru", "вид 'goal': нужен один из project, area")):
            code, data = self.call("GET", "/api/goals", lang=lang)
            self.assertEqual((code, data["error"]), (400, expected))


if __name__ == "__main__":
    unittest.main()
