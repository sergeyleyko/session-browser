"""goals: the goal graph from the console.

  goals show [--side work|personal|shared]            the graph as an indented tree with progress
  goals session SESSION                               one session: side, links, the tree of its side (/goal)
  goals add TITLE --side S [--kind project|area] [--parent ID ...] [--weight W] [--criterion TEXT ...]
            [--ticket PROJ-123 ...] [--cwd-match ~/work/app ...] [--branch-match REGEX ...] [--id ID]
  goals edit ID [--title T] [--status S] [--kind K] [--side S] [--description D]
            [--add-criterion TEXT] [--done N] [--undone N] [--ticket ...] [--cwd-match ...] [--branch-match ...]
  goals edge CHILD PARENT [--weight W] [--note N] [--remove]
  goals rm ID
  goals link SESSION NODE [--summary S] [--progress P] [--role main|also] [--status S] [--source S]
            [--cwd CWD] [--force]
  goals classify SESSION [--force] [--dry-run]       rules + one cheap `claude -p` call
  goals backfill [--since 14d] [--side S] [--limit N] [--workers 4] [--force] [--dry-run]
  goals worker                                        classify what the Stop hook queued (normally started by it)
  goals hook-stop                                     the Stop hook itself (JSON on stdin)

Data: ~/.claude/goals/ (or --dir / $GOALS_DIR).
"""
import argparse
import datetime
import glob
import os
import re
import sys
import time

from . import progress
from .store import KINDS, LINK_ROLES, LINK_STATUSES, SIDES, STATUSES, GoalError, Store

PROJECTS = os.path.join(os.path.expanduser("~"), ".claude", "projects")
_DEFAULT_PROJECTS = PROJECTS
AG_ROOTS = None  # tests can override; when PROJECTS is patched without AG_ROOTS, real Antigravity roots are not read
AG_CACHE = None
CODEX_HOMES = None  # the same for the Codex homes
CODEX_CACHE = None


def _fmt_tokens(n):
    return f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def _bar(pct, width=10):
    full = round(pct / 100 * width)
    return "█" * full + "░" * (width - full)


def describe(nid, g, prog, contrib):
    n = g.nodes[nid]
    parts = [n["title"], f"[{nid} · {n['side']} · {n['kind']}" + ("" if n["status"] == "active" else
                                                                     f" · {n['status']}") + "]"]
    if n["kind"] == "project":
        p = prog[nid]
        if p["pct"] is None:
            parts.append("?%")
        else:
            txt = f"{_bar(p['pct'])} {p['pct']:.0f}%"
            if n["criteria"] and not g.children(nid):
                txt += f" ({sum(c['done'] for c in n['criteria'])}/{len(n['criteria'])})"
            if p["estimated"]:
                txt += " ~estimate"
            if p["partial"]:
                txt += " (not every child has an estimate)"
            if p["unassigned"] > 0:
                txt += f" · {p['unassigned'] * 100:.0f}% not broken down"
            parts.append(txt)
    c = contrib[nid]
    if c["sessions"]:
        bits = [f"{c['sessions']} session" + ("" if c["sessions"] == 1 else "s")]
        if c["active_ms"]:
            bits.append(f"{c['active_ms'] / 3_600_000:.1f} h")
        if c["out_tokens"]:
            bits.append(f"{_fmt_tokens(c['out_tokens'])} tok")
        if c["last_ms"]:
            bits.append("last " + datetime.datetime.fromtimestamp(c["last_ms"] / 1000).strftime("%m-%d"))
        parts.append("· " + ", ".join(bits))
    if c["done_projects"]:
        parts.append(f"· projects done: {c['done_projects']}")
    return "  ".join(parts)


def visible_part(g, visible):
    """The graph cut to `visible`: progress and contribution of a shared node then count only this side (a personal
    view must not show how many hours went into work goals below “Income”). Links to nodes outside it are ignored by
    progress.py as links to unknown nodes."""
    from .store import Graph
    sub = Graph()
    sub.nodes = {n: g.nodes[n] for n in visible}
    sub.edges = [e for e in g.edges if e["child"] in visible and e["parent"] in visible]
    return sub


def render_tree(g, links, side=None):
    visible = set(g.visible_to(side)) if side else set(g.nodes)
    if side:
        g = visible_part(g, visible)
    prog = progress.node_progress(g, links)
    contrib = progress.contributions(g, links)
    order = lambda ids: sorted(ids, key=lambda i: (g.nodes[i]["kind"] != "area", g.nodes[i]["status"] == "done",
                                                    g.nodes[i]["title"].lower()))
    roots = [n for n in visible if not any(p in visible for p in g.parents(n))]
    lines, printed = [], set()

    def walk(nid, depth, via):
        others = [g.nodes[p]["title"] for p in g.parents(nid) if p in visible and p != via]
        line = "  " * depth + describe(nid, g, prog, contrib)
        if nid in printed:
            lines.append("  " * depth + f"{g.nodes[nid]['title']}  [{nid}] ↗ see above")
            return
        printed.add(nid)
        if others:
            line += "  ↗ also in: " + ", ".join(others)
        lines.append(line)
        for c in order(k for k in g.children(nid) if k in visible):
            walk(c, depth + 1, nid)

    for r in order(roots):
        walk(r, 0, None)
    return "\n".join(lines) if lines else "(the graph is empty)"


def find_transcript(session):
    hits = glob.glob(os.path.join(PROJECTS, "*", session + "*.jsonl"))
    if len(hits) != 1:
        raise GoalError(f"session {session!r}: {len(hits)} transcripts found, exactly one is needed")
    return hits[0]


def _ag_roots_for_cli():
    return _roots_or_none_in_tests(AG_ROOTS)


def _codex_homes_for_cli():
    return _roots_or_none_in_tests(CODEX_HOMES)


def _roots_or_none_in_tests(override):
    if override is not None:
        return override
    return None if PROJECTS == _DEFAULT_PROJECTS else []


def find_session(session):
    """Find one Claude, Antigravity or Codex session by id prefix; raises GoalError if 0 or >1 match."""
    from .. import antigravity, codex
    from ..claude_sessions import fresher_copies
    from ..session_index import scan_session
    claude_hits = fresher_copies(glob.glob(os.path.join(PROJECTS, "*", session + "*.jsonl")))
    ag_roots = _ag_roots_for_cli()
    ag_hits = []
    if ag_roots != []:
        rows, _ = antigravity.load_index(roots=ag_roots, cache_path=AG_CACHE)
        ag_hits = [s for s in rows if s["id"].startswith(session)]
    codex_homes = _codex_homes_for_cli()
    if codex_homes != []:
        rows, _ = codex.load_index(homes=codex_homes, cache_path=CODEX_CACHE)
        ag_hits += [s for s in rows if s["id"].startswith(session)]
    total = len(claude_hits) + len(ag_hits)
    if total != 1:
        raise GoalError(f"session {session!r}: {total} transcripts found, exactly one is needed")
    if claude_hits:
        s = scan_session(claude_hits[0])
        s["source"] = "claude"
        s["path"] = claude_hits[0]
        return s
    return ag_hits[0]


def describe_session(store, session):
    """One session for /goal: its side, its links, and the tree of its side plus the shared nodes. Nothing of the
    other side is printed, not even a title: this text lands in the session's own transcript."""
    s = find_session(session)
    side = store.side_of_session(s)
    view = side or "shared"
    g, links = store.load_graph(), store.links()
    visible = set(g.visible_to(view))
    folders = " / ".join(dict.fromkeys(p for p in (s["cwd"], s["last_cwd"], s["relocated"]) if p)) or "-"
    lines = [f"session {s['id']}",
             f"side: {side} ({folders})" if side else
             f"side: unknown (no rule in config.json decides it for {folders}); only the shared nodes are shown"]
    mine = [l for l in links if l.get("session_id") == s["id"]]
    lines.append("links:")
    hidden = 0
    for l in sorted(mine, key=lambda l: (l.get("status") == "rejected", l.get("role") != "main", l["node_id"])):
        nid = l["node_id"]
        if nid not in visible:  # not even the id: it is the title transliterated
            hidden += 1
            continue
        line = (f"  {nid}  {g.nodes[nid]['title']}  "
                f"[{l.get('status', 'accepted')} · {l.get('role', 'main')} · {l.get('source', '?')}]")
        lines.append(line + (f"  {l['summary']}" if l.get("summary") else ""))
    if hidden:
        lines.append(f"  hidden: {hidden} (links to deleted nodes or nodes of the other side; change them on the Goals page)")
    if not mine:
        lines.append("  (none)")
    lines += ["", f"graph ({view}{' + shared' if side else ''}):", render_tree(g, links, view)]
    return "\n".join(lines)


def _match_updates(node, args):
    for rx in args.branch_match:
        try:
            re.compile(rx)
        except re.error as e:
            raise GoalError(f"branch pattern {rx!r} is not a valid regex: {e}")
    m = dict(node.get("match") or {})
    for key, vals in (("tickets", args.ticket), ("cwd", args.cwd_match), ("branch", args.branch_match)):
        if vals:
            m[key] = sorted(set(m.get(key) or []) | set(vals))
    return m


def build_parser():
    ap = argparse.ArgumentParser(prog="goals", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", help="folder with graph.json (default ~/.claude/goals or $GOALS_DIR)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("show")
    p.add_argument("--side", choices=SIDES)

    def match_args(p):
        p.add_argument("--ticket", action="append", default=[])
        p.add_argument("--cwd-match", action="append", default=[])
        p.add_argument("--branch-match", action="append", default=[])

    p = sub.add_parser("add")
    p.add_argument("title")
    p.add_argument("--side", required=True, choices=SIDES)
    p.add_argument("--kind", default="project", choices=KINDS)
    p.add_argument("--parent", action="append", default=[])
    p.add_argument("--weight", type=float)
    p.add_argument("--criterion", action="append", default=[])
    p.add_argument("--description", default="")
    p.add_argument("--id")
    match_args(p)

    p = sub.add_parser("edit")
    p.add_argument("id")
    p.add_argument("--title")
    p.add_argument("--status", choices=STATUSES)
    p.add_argument("--kind", choices=KINDS)
    p.add_argument("--side", choices=SIDES)
    p.add_argument("--description")
    p.add_argument("--add-criterion", action="append", default=[])
    p.add_argument("--done", type=int, action="append", default=[], help="criterion number, from 1")
    p.add_argument("--undone", type=int, action="append", default=[])
    match_args(p)

    p = sub.add_parser("edge")
    p.add_argument("child")
    p.add_argument("parent")
    p.add_argument("--weight", type=float)
    p.add_argument("--note")
    p.add_argument("--remove", action="store_true")

    p = sub.add_parser("rm")
    p.add_argument("id")

    p = sub.add_parser("link")
    p.add_argument("session")
    p.add_argument("node")
    p.add_argument("--summary", default="")
    p.add_argument("--progress", type=float)
    p.add_argument("--role", default="main", choices=LINK_ROLES)
    p.add_argument("--status", default="accepted", choices=LINK_STATUSES)
    p.add_argument("--source", default="manual")
    p.add_argument("--cwd", help="the session's folder; read from its transcript when omitted")
    p.add_argument("--force", action="store_true", help="link across the work/personal line anyway")

    p = sub.add_parser("classify", help="attach one session to the graph (rules + claude -p haiku)")
    p.add_argument("session", help="session id or its prefix")
    p.add_argument("--force", action="store_true", help="classify again even if the transcript did not change")
    p.add_argument("--dry-run", action="store_true", help="print the prompt, call nothing")

    p = sub.add_parser("backfill", help="classify every session active since a moment")
    p.add_argument("--since", default="14d", help="30m/12h/2d/1w or an ISO date (default 14d)")
    p.add_argument("--side", choices=SIDES)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="list what would be sent, call nothing")

    p = sub.add_parser("session", help="one session: its side, links and the tree of its side (for /goal)")
    p.add_argument("session", help="session id or its prefix")

    sub.add_parser("worker", help="classify the sessions the Stop hook queued (one at a time, exits when done)")
    sub.add_parser("hook-stop", help="the Stop hook: reads the hook JSON on stdin, queues the session")
    return ap


def _sessions():
    from ..session_index import load_index
    rows, _ = load_index()
    return [s for s in rows if s.get("n_user")]


def _rows_by_id():
    """Every session by id, as the page has them: what tells the side of a link record that names none."""
    from ..session_index import load_all_sessions
    rows, _ = load_all_sessions()
    return {s["id"]: s for s in rows}


def _cli_org():
    from ..session_index import cli_current
    return (cli_current() or {}).get("org")


def run_classify(args, store, runner=None):
    from . import classify
    rows = [s for s in _sessions() if s["id"].startswith(args.session)]
    if len(rows) != 1:
        raise GoalError(f"session {args.session!r}: {len(rows)} found, exactly one is needed")
    res = classify.classify_session(store, rows[0], runner or classify.claude_runner, _cli_org(),
                                    force=args.force, dry_run=args.dry_run)
    print(res)  # the outcome, or in a dry run the prompt as it would be sent


def run_backfill(args, store, runner=None):
    import concurrent.futures
    from . import classify
    from ..claude_sessions import parse_since
    from ..session_index import title_of
    lo = parse_since(args.since) * 1000
    rows = [s for s in _sessions() if (s.get("last_ms") or 0) >= lo
            and (not args.side or store.side_of_session(s) == args.side)]
    rows.sort(key=lambda s: s.get("last_ms") or 0, reverse=True)
    if args.limit:
        rows = rows[:args.limit]
    label = lambda s: f"{s['id'][:8]} {store.side_of_session(s) or '?':8} {title_of(s)[0][:70]!r}"
    if args.dry_run:
        cli_org = _cli_org()
        for s in rows:
            if classify.orgs_of(s) != {cli_org} or cli_org is None:
                verdict = "another account: will be skipped"
            elif store.side_of_session(s) is None:
                verdict = "folder without a rule: will be skipped"
            else:
                verdict = "will be sent"
            print(f"{label(s)}  {verdict}")
        print(f"\nsessions: {len(rows)}")
        return
    runner = runner or classify.claude_runner

    def one(s):
        try:
            # read before each send, like the worker: a run takes long and the console may log into another org
            cli_org = _cli_org()
            if not cli_org:  # not "another account": nothing is remembered, the next run asks again
                return s, "error: the console's organisation cannot be read"
            return s, classify.classify_session(store, s, runner, cli_org, force=args.force)
        except Exception as e:  # one bad transcript must not stop the run
            return s, f"error: {type(e).__name__}: {e}"

    counts = {}
    with concurrent.futures.ThreadPoolExecutor(max(1, args.workers)) as pool:
        for s, res in pool.map(one, rows):
            counts[res.split(":")[0]] = counts.get(res.split(":")[0], 0) + 1
            print(f"{label(s)}  -> {res}", flush=True)
    print("\ntotal: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))


def run(args, store):
    if args.cmd == "show":
        print(render_tree(store.load_graph(), store.links(), args.side))
    elif args.cmd == "add":
        from .web import check_new_id
        check_new_id(args.id)
        with store.edit() as g:
            nid = g.add_node(args.title, side=args.side, kind=args.kind, parents=args.parent, weight=args.weight,
                             node_id=args.id, description=args.description, criteria=args.criterion)
            g.update_node(nid, match=_match_updates(g.nodes[nid], args))
        print(nid)
    elif args.cmd == "edit":
        from .web import check_new_side
        rows = _rows_by_id() if args.side else {}
        with store.edit_with_links() as (g, links, _):
            node = g.nodes.get(args.id)
            if node is None:
                raise GoalError(f"no node {args.id!r}")
            fields = {k: getattr(args, k) for k in ("title", "status", "kind", "side", "description")
                      if getattr(args, k) is not None}
            fields["match"] = _match_updates(node, args)
            check_new_side(store, g, links, args.id, args.side, rows)
            g.update_node(args.id, **fields)
            for text in args.add_criterion:
                g.add_criterion(args.id, text)
            for n in args.done:
                g.set_criterion(args.id, n - 1, True)
            for n in args.undone:
                g.set_criterion(args.id, n - 1, False)
    elif args.cmd == "edge":
        with store.edit() as g:
            if args.remove:
                g.remove_edge(args.child, args.parent)
            elif g.edge(args.child, args.parent):  # change only what was given
                if args.weight is not None:
                    g.set_weight(args.child, args.parent, args.weight)
                if args.note is not None:
                    g.edge(args.child, args.parent)["note"] = args.note
            else:
                g.add_edge(args.child, args.parent, weight=args.weight, note=args.note or "")
    elif args.cmd == "rm":
        from .web import delete_node
        with store.edit_with_links() as (g, links, out):
            delete_node(g, links, out, args.id)
    elif args.cmd == "link":
        if args.node not in store.load_graph().nodes:  # before the transcript is read, which takes a while
            raise GoalError(f"no node {args.node!r}")
        rec = {"node_id": args.node, "role": args.role, "status": args.status, "source": args.source,
               "summary": args.summary}
        if args.progress is not None:
            rec["progress_estimate"] = args.progress
        if args.cwd is not None:  # no transcript to read: the link is about now
            rec.update(session_id=args.session, session_last_ms=int(time.time() * 1000))
            cwd = args.cwd
        else:
            from ..session_index import read_session_transcript
            from .classify import active_ms
            s = find_session(args.session)
            # the same stats the classifier writes: contribution takes hours from active_ms, a bare link shows 0 h
            items = read_session_transcript(s, limit=10**9)["items"]
            rec.update(session_id=s["id"], session_last_ms=s["last_ms"], out_tokens=s["out_tokens"],
                       active_ms=active_ms([it["ts"] for it in items]))
            cwd = " / ".join(p for p in (s["cwd"], s["last_cwd"], s["relocated"]) if p)
        side = store.side_of(cwd) if args.cwd is not None else store.side_of_session(s)
        with store.edit_links() as (g, _, out):  # the node as it is now: it may have been moved or removed meanwhile
            if args.node not in g.nodes:
                raise GoalError(f"no node {args.node!r}")
            node_side = g.nodes[args.node]["side"]
            # a folder no rule names has no side: the person linking it by hand decides
            if side is not None and node_side not in (side, "shared") and not args.force:
                raise GoalError(f"a session from {cwd} ({side}) cannot be linked to node {args.node} ({node_side})")
            out.append(rec)
        print(f"{rec['session_id']} -> {args.node}")
    elif args.cmd == "session":
        print(describe_session(store, args.session))
    elif args.cmd == "classify":
        run_classify(args, store)
    elif args.cmd == "backfill":
        run_backfill(args, store)
    return 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if args.cmd == "hook-stop":
        from . import hook
        return hook.main(root=args.dir)
    if args.cmd == "worker":
        from . import worker
        return worker.main(["--dir", args.dir] if args.dir else [])
    try:
        return run(args, Store(args.dir))
    except GoalError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
