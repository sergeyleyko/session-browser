"""Progress of project nodes and contribution to every node, rolled up the DAG.

project leaf    % = done criteria / all criteria; without criteria, the estimate of the latest accepted
                session (by the session's own last activity, not by when it was classified); else unknown
project parent  sum(weight * child %) over project children. A child without a weight gets an equal share
                of what the explicit weights leave. What is left after that is covered by the parent's own
                criteria if it has any, otherwise it is "unassigned" work and the parent cannot reach 100%
status done     100%
area            no %, only contribution

Contribution of a node: distinct sessions linked to it or to any node below it (a session reached by two
paths counts once), their active time and output tokens, last activity, finished projects below.
"""
from fractions import Fraction


CONFIRMED = ("active", "done", "paused")  # proposed and rejected nodes wait for the inbox and roll nothing up


def _rollup(graph, nid):
    """Ancestors a session on `nid` counts for: climbing stops at unconfirmed nodes (they count it themselves)."""
    ok = lambda n: graph.nodes[n]["status"] in CONFIRMED
    seen, todo = set(), [nid] if ok(nid) else []
    while todo:
        for p in graph.parents(todo.pop()):
            if p not in seen:
                seen.add(p)
                if ok(p):
                    todo.append(p)
    return seen


def _accepted(links):
    return [l for l in links if l.get("status", "accepted") == "accepted"]


def _latest_estimate(links, nid):
    best = None
    for l in links:
        if l["node_id"] == nid and l.get("progress_estimate") is not None:
            if best is None or (l.get("session_last_ms") or 0) > (best.get("session_last_ms") or 0):
                best = l
    return None if best is None else Fraction(best["progress_estimate"]).limit_denominator(10**6)


def node_progress(graph, links):
    """id -> {"pct": float|None, "estimated": bool, "partial": bool, "unassigned": float}."""
    acc = _accepted(links)
    memo = {}

    def calc(nid):
        if nid in memo:
            return memo[nid]
        node = graph.nodes[nid]
        res = {"pct": None, "estimated": False, "partial": False, "unassigned": Fraction(0)}
        if node["kind"] == "area":
            memo[nid] = res
            return res
        if node["status"] == "done":
            res["pct"] = Fraction(100)
            memo[nid] = res
            return res
        crit = node["criteria"]
        crit_ratio = Fraction(sum(c["done"] for c in crit), len(crit)) if crit else None
        kids = [(c, graph.edge(c, nid)["weight"]) for c in graph.children(nid)
                if graph.nodes[c]["kind"] == "project" and graph.nodes[c]["status"] in CONFIRMED]
        if not kids:
            if crit_ratio is not None:
                res["pct"] = crit_ratio * 100
            else:
                est = _latest_estimate(acc, nid)
                if est is not None:
                    res["pct"], res["estimated"] = est, True
            memo[nid] = res
            return res
        explicit = sum(Fraction(w).limit_denominator(10**6) for _, w in kids if w is not None)
        n_free = sum(1 for _, w in kids if w is None)
        free_share = (1 - explicit) / n_free if n_free else Fraction(0)
        pct, known = Fraction(0), 0
        for c, w in kids:
            share = Fraction(w).limit_denominator(10**6) if w is not None else free_share
            sub = calc(c)
            if sub["pct"] is None:
                res["partial"] = True
            else:
                pct += share * sub["pct"]
                known += 1
            res["estimated"] |= sub["estimated"]
            res["partial"] |= sub["partial"]
        rest = 1 - explicit - free_share * n_free
        if rest > 0:
            if crit_ratio is not None:
                pct += rest * crit_ratio * 100
            else:
                res["unassigned"] = rest
        res["pct"] = pct if known or crit_ratio is not None else None  # nothing measured below: unknown, not 0%
        memo[nid] = res
        return res

    out = {}
    for nid in graph.nodes:
        r = calc(nid)
        out[nid] = {"pct": None if r["pct"] is None else float(r["pct"]), "estimated": r["estimated"],
                    "partial": r["partial"], "unassigned": float(r["unassigned"])}
    return out


def _counted(graph, links):
    """(link, nodes it counts for) for every accepted link of a node that exists and is not rejected: its own node
    and the ancestors _rollup reaches. contributions() and feed() both count from here, so they never disagree."""
    out = []
    for l in _accepted(links):
        if l["node_id"] not in graph.nodes or graph.nodes[l["node_id"]]["status"] == "rejected":
            continue
        out.append((l, {l["node_id"]} | _rollup(graph, l["node_id"])))
    return out


def contributions(graph, links):
    """id -> {"sessions", "own_sessions", "active_ms", "out_tokens", "last_ms", "done_projects"}."""
    per_session = {}  # session -> its newest link record, which carries the session's stats
    rank = lambda l: ("active_ms" in l, l.get("at") or 0)  # a record with the session's stats beats a bare one
    reach = {nid: set() for nid in graph.nodes}  # node -> sessions counted for it
    own = {nid: set() for nid in graph.nodes}  # node -> sessions linked to it directly
    for l, hit in _counted(graph, links):
        prev = per_session.get(l["session_id"])
        if prev is None or rank(l) >= rank(prev):
            per_session[l["session_id"]] = l
        own[l["node_id"]].add(l["session_id"])
        for nid in hit:
            reach[nid].add(l["session_id"])

    out = {}
    for nid in graph.nodes:
        sessions = reach[nid]
        below = graph.descendants(nid)
        out[nid] = {
            "sessions": len(sessions),
            "own_sessions": len(own[nid]),
            "active_ms": sum(per_session[s].get("active_ms") or 0 for s in sessions),
            "out_tokens": sum(per_session[s].get("out_tokens") or 0 for s in sessions),
            "last_ms": max((per_session[s].get("session_last_ms") or 0 for s in sessions), default=None),
            "done_projects": sum(1 for d in below
                                 if graph.nodes[d]["kind"] == "project" and graph.nodes[d]["status"] == "done"),
        }
    return out


def feed(graph, links, last_ms=None):
    """id -> [(session_id, node_id), ...]: the accepted links that count for the node (its own and those below, by
    the same rule as contributions), newest session first. A session on two nodes below shows once per node.
    last_ms: session -> its last activity as the session list knows it now; a record's own session_last_ms is from
    when it was written (a /goal link early in a long session) and is only the fallback."""
    out = {nid: [] for nid in graph.nodes}
    for l, hit in _counted(graph, links):
        for nid in hit:
            out[nid].append(l)
    when = lambda l: (last_ms or {}).get(l["session_id"]) or l.get("session_last_ms") or 0
    newest = lambda l: (-when(l), -(l.get("at") or 0), l["session_id"], l["node_id"])
    return {nid: [(l["session_id"], l["node_id"]) for l in sorted(ls, key=newest)] for nid, ls in out.items()}
