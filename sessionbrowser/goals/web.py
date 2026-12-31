"""What the “Goals” tab of the session page reads and does: one snapshot for the page and the editing actions.

Every number on the page comes from progress.py through snapshot(); the page computes nothing. Every change goes
through Store (lock, validation, backups). A person's decision on a link is written with source "manual", so the
classifier never overwrites it. Messages are i18n.Text: English, and the server says them in the page's language.
"""
import os
import re

from . import progress
from ..i18n import Text
from .store import AUTO_SOURCES, HOME, LINK_STATUSES, OWN_SUMMARIES, GoalError, Store


def goals_root():
    """Read per call, not at import: tests and a second server point GOALS_DIR elsewhere."""
    return os.environ.get("GOALS_DIR") or os.path.join(HOME, ".claude", "goals")


def current_store():
    return Store(goals_root())


def read_snapshot(rows):
    """The page asks on every load, also on the sessions tab: a person who never used goals gets no folder."""
    if not os.path.isdir(goals_root()):
        return {"nodes": {}, "edges": [], "progress": {}, "contrib": {}, "feed": {}, "links": [],
                "inbox": {"sessions": [], "nodes": []}}
    return snapshot(current_store(), rows)


def snapshot(store, rows):
    """rows: session id -> session row of the page (title, cwd, last_ms)."""
    g, links = store.load_graph(), store.links()
    out = []
    for l in links:
        if l.get("node_id") not in g.nodes:
            continue
        row = rows.get(l.get("session_id")) or {}
        out.append(dict(l, title=row.get("title"), cwd=row.get("last_cwd") or row.get("cwd"),
                        last_ms=row.get("last_ms") or l.get("session_last_ms"), known=bool(row),
                        own_summary=_own_summary(l)))
    groups = {}
    for l in out:
        if l.get("status") == "proposed" and g.nodes[l["node_id"]]["status"] != "rejected":
            grp = groups.setdefault(l["session_id"], {"session_id": l["session_id"], "title": l["title"],
                                                     "cwd": l["cwd"], "last_ms": l["last_ms"], "links": []})
            grp["links"].append(l)
    inbox = {
        "sessions": sorted(groups.values(), key=lambda s: -(s["last_ms"] or 0)),
        "nodes": sorted((n for n, d in g.nodes.items() if d["status"] == "proposed"),
                        key=lambda n: g.nodes[n]["title"].lower()),
    }
    return {"nodes": g.nodes, "edges": g.edges, "progress": progress.node_progress(g, links),
            "contrib": progress.contributions(g, links), "links": out, "inbox": inbox,
            # the page shows a link's date from the session list (last_ms above); the feed is ordered by the same
            "feed": progress.feed(g, links, {sid: r.get("last_ms") for sid, r in rows.items()})}


ID_RX = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
LINK_RANK = {"rejected": 0, "proposed": 1, "accepted": 2}


def _need(body, *keys):
    """Required string fields (ids, titles, statuses); anything else is the page's mistake, answered with 400."""
    for k in keys:
        if body.get(k) in (None, ""):
            raise GoalError("field {0} is required", k)
    return [_str(body, k) for k in keys]


def _str(body, key):
    """An optional string field: None when absent."""
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise GoalError("field {0} must be a string", key)
    return v


def _session_side(store, rec, rows):
    """The side a link record knows (classifier records carry it), else the side of the session's folders."""
    if rec.get("side"):
        return rec["side"]
    sid = rec.get("session_id")
    return store.side_of_session(rows[sid]) if sid in rows else None


def _current(store, sid, nid):
    for l in store.links():
        if l.get("session_id") == sid and l.get("node_id") == nid:
            return l
    raise GoalError("session {0} has no link to node {1}", sid, nid)


def _own_summary(rec):
    """Is the summary the program's own text (the page translates it), not the model's or a person's words?"""
    return bool(rec.get("own_summary")) or rec.get("source") in AUTO_SOURCES and rec.get("summary") in OWN_SUMMARIES


def _decided(rec, **fields):
    """A person's copy of a link record: the classifier leaves pairs whose last record is not its own."""
    out = {k: v for k, v in rec.items() if k != "at"}
    if _own_summary(rec):  # the source that told whose text it is goes away with the next line
        out["own_summary"] = True
    out.update(fields, source="manual")
    return out


def _title(g, nid):
    return g.nodes[nid]["title"] if nid in g.nodes else nid


def _rejections(links, nid):
    """A removed node's links, rejected: a later node that gets the same id must not inherit them."""
    return [_decided(l, status="rejected") for l in links if l.get("node_id") == nid and l.get("status") != "rejected"]


def _merged_links(links, a, b):
    """Records that move node a's links onto b. Where the session is on both, the stronger record stays:
    accepted > proposed > rejected, and a person's rejection on b is never overruled. A moved record a person
    decided (accepted) becomes manual; a proposal stays the classifier's, nobody decided it."""
    on_b = {l.get("session_id"): l for l in links if l.get("node_id") == b}
    out = []
    for l in links:
        if l.get("node_id") != a or l.get("status") == "rejected":
            continue
        kept = on_b.get(l.get("session_id"))
        b_wins = kept is not None and (
            (kept.get("status") == "rejected" and kept.get("source") not in AUTO_SOURCES)
            or LINK_RANK.get(kept.get("status"), 0) >= LINK_RANK.get(l.get("status"), 0))
        if not b_wins:
            if l.get("status") != "proposed":
                moved = _decided(l)
            else:
                moved = {k: v for k, v in l.items() if k != "at"}
            moved.update(node_id=b, merged_from=a)
            out.append(moved)
    return out


def check_new_id(nid):
    """The rule for an id a person types; the page and `goals add` share it."""
    if nid and not ID_RX.fullmatch(nid):
        raise GoalError("node id: lowercase Latin letters, digits and hyphens")


def check_new_side(store, g, links, nid, new_side, rows):
    """The side rule holds for sessions too: a node may not change to a side its sessions cannot see. The page and
    `goals edit` share it."""
    if not new_side or new_side == g._get(nid)["side"]:
        return
    for l in links:
        if l.get("node_id") == nid and l.get("status") != "rejected":
            s = _session_side(store, l, rows)
            if s is not None and new_side not in (s, "shared"):
                raise GoalError("a {0} session ({1}) is linked to the node: move or reject it first",
                                s, str(l.get("session_id"))[:8])


def delete_node(g, links, out, nid):
    """Remove a node and reject its links, inside Store.edit_with_links; returns its title."""
    title = _title(g, nid)
    g.remove_node(nid)
    out += _rejections(links, nid)
    return title


def act(store, body, rows):
    """Do one action from the page; returns (message, extra fields for the answer). Raises GoalError."""
    a = body.get("action")
    extra = {}
    if a == "link_status":
        sid, nid, status = _need(body, "session_id", "node_id", "status")
        if status not in ("accepted", "rejected"):
            raise GoalError("link status {0}: must be accepted or rejected", repr(status))
        cur = _current(store, sid, nid)
        if status == "accepted" and nid not in store.load_graph().nodes:
            raise GoalError("no node {0}", repr(nid))
        store.append_link(_decided(cur, status=status))
        msg = Text("Link accepted") if status == "accepted" else Text("Link rejected")
    elif a == "link_move":
        sid, nid, to = _need(body, "session_id", "node_id", "to")
        cur = _current(store, sid, nid)
        g = store.load_graph()
        if to not in g.nodes:
            raise GoalError("no node {0}", repr(to))
        if to == nid:
            raise GoalError("the session is already linked to this node")
        side = _session_side(store, cur, rows)
        if side is None and nid in g.nodes and g.nodes[nid]["side"] != "shared":
            side = g.nodes[nid]["side"]  # nothing else tells: the side of the node it was on
        to_side = g.nodes[to]["side"]
        if side is not None and to_side not in (side, "shared"):
            raise GoalError("a {0} session cannot be linked to node {1} ({2}): the sides do not mix", side, to, to_side)
        moved = _decided(cur, node_id=to, status="accepted", criteria_done=[])
        moved.pop("progress_estimate", None)  # an estimate of the other node's progress
        store.append_links([_decided(cur, status="rejected"), moved])
        msg = Text("Moved to {0}", f"«{_title(g, to)}»")
    elif a == "link_criteria":
        sid, nid = _need(body, "session_id", "node_id")
        cur = _current(store, sid, nid)
        if cur.get("status") == "rejected":
            raise GoalError("the link is rejected: its criteria are not ticked")
        texts = set(cur.get("criteria_done") or [])
        with store.edit() as g:
            crit = g._get(nid)["criteria"]
            hits = [i for i, c in enumerate(crit) if c["text"] in texts]
            if not hits:
                raise GoalError("node {0} has none of this link's criteria", nid)
            for i in hits:
                g.set_criterion(nid, i, True)
        msg = Text("Criteria ticked: {0}", len(hits))
    elif a == "node_status":
        nid, status = _need(body, "node_id", "status")
        with store.edit() as g:
            g.update_node(nid, status=status)
        msg = Text("{0}: status {1}", f"«{_title(g, nid)}»", status)
    elif a == "node_add":
        title, side, kind = _need(body, "title", "side", "kind")
        parent, new_id = _str(body, "parent"), _str(body, "node_id")
        check_new_id(new_id)
        crit = body.get("criteria") or []
        if not isinstance(crit, list) or not all(isinstance(c, str) for c in crit):
            raise GoalError("field criteria must be a list of strings")
        with store.edit() as g:
            nid = g.add_node(title, side=side, kind=kind, parents=[parent] if parent else [],
                             weight=body.get("weight"), node_id=new_id or None,
                             description=_str(body, "description") or "", criteria=[c.strip() for c in crit if c.strip()])
        extra["id"] = nid
        msg = Text("Node added: {0}", f"«{_title(g, nid)}»")
    elif a == "node_update":
        (nid,) = _need(body, "node_id")
        fields = {k: _str(body, k) for k in ("title", "description", "kind", "status", "side") if k in body}
        if "title" in fields:
            fields["title"] = (fields["title"] or "").strip()
        with store.edit_with_links() as (g, links, _):
            check_new_side(store, g, links, nid, fields.get("side"), rows)
            g.update_node(nid, **fields)
        msg = Text("Saved")
    elif a == "criterion":
        (nid,) = _need(body, "node_id")
        index, done = body.get("index"), body.get("done")
        if not isinstance(index, int) or isinstance(index, bool):
            raise GoalError("{0} has no criterion #{1}", nid, index)
        if not isinstance(done, bool):
            raise GoalError("field done: true or false")
        with store.edit() as g:
            g.set_criterion(nid, index, done)
        msg = Text("Criterion ticked") if done else Text("Criterion unticked")
    elif a == "criterion_add":
        nid, text = _need(body, "node_id", "text")
        if not text.strip():
            raise GoalError("field {0} is required", "text")
        with store.edit() as g:
            g.add_criterion(nid, text.strip())
        msg = Text("Criterion added")
    elif a == "node_delete":
        (nid,) = _need(body, "node_id")
        with store.edit_with_links() as (g, links, out):
            title = delete_node(g, links, out, nid)
        msg = Text("Node deleted: {0}", f"«{title}»")
    elif a == "edge_add":
        child, parent = _need(body, "child", "parent")
        with store.edit() as g:
            g.add_edge(child, parent, weight=body.get("weight"), note=_str(body, "note") or "")
        msg = Text("Link between nodes added")
    elif a == "edge_remove":
        child, parent = _need(body, "child", "parent")
        with store.edit() as g:
            g.remove_edge(child, parent)
        msg = Text("Link between nodes removed")
    elif a == "edge_weight":
        child, parent = _need(body, "child", "parent")
        with store.edit() as g:
            g.set_weight(child, parent, body.get("weight"))
        msg = Text("Weight saved")
    elif a == "merge":
        nid, into = _need(body, "node_id", "into")
        with store.edit_with_links() as (g, links, out):  # a refused merge raises here and nothing is written
            title = _title(g, nid)
            g.merge_into(nid, into)
            out += _merged_links(links, nid, into) + _rejections(links, nid)
        msg = Text("{0} merged into {1}", f"«{title}»", f"«{_title(g, into)}»")
    else:
        raise GoalError("unknown action: {0}", a)
    return msg, extra
