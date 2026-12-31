"""Attach a session to nodes of the goal graph: rules first, then a cheap headless `claude -p` call.

Privacy: a session is sent to the model only when its organisation (from the transcript) is the one the console
`claude` is logged into, so work transcripts never go out through a personal account and vice versa. Sessions with
an unknown or another organisation are left for `goals link` / `/goal` from inside the session.
The model sees only the nodes of the session's side plus the shared ones (store.Graph.visible_to).
"""
import json
import os
import re
import shutil
import subprocess
import time

from .. import i18n
from .. import session_index as si
from .store import AUTO_SOURCES, RECLASSIFIED, RULE_SUMMARY, GoalError, parent_side_allowed

AUTO_ACCEPT = 0.8  # a link to an existing node with at least this confidence needs no confirmation
ACTIVE_GAP_MS = 30 * 60 * 1000  # a pause longer than this between two messages is not working time
MAX_USER_CHARS = 6000
MAX_REPLY_CHARS = 1500
MODEL = "haiku"
FAILED = "error"  # how an outcome starts when the session has to be asked about again (failed())
TICKET_RX = re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d+\b")
# The only variables the child `claude -p` gets. An allowlist, not a blocklist: ANTHROPIC_BASE_URL/AUTH_TOKEN,
# CLAUDE_CONFIG_DIR and the like would send the transcript to another provider or account than the one whose
# organisation was checked (~/.claude.json), and the host's CLAUDE_CODE_* would make it act as a nested session.
ENV_ALLOWLIST = frozenset((
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "OS", "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS", "USERPROFILE", "USERNAME", "USERDOMAIN", "COMPUTERNAME", "HOMEDRIVE", "HOMEPATH", "HOME",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "TEMP", "TMP",
    "LANG", "LC_ALL", "TZ", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
))

SYSTEM = ("You attach a session of work with Claude Code to the goals in the user's goal graph. "
          "Answer only with JSON that follows the given schema.")
_LANG_NAME = re.compile(r"^[^\W\d_][\w ()-]{0,39}$")  # a language named in words: letters, spaces, brackets, a hyphen


def answer_language(env=None):
    """The language the model writes titles, criteria and summaries in: $GOALS_LANG, English when unset. A code of the
    page's language list (`uk`, `pt-BR`) gives its English name; any other short text of letters is taken as the name
    itself ("Brazilian Portuguese"); anything else (a line break, a sentence) is English, never part of the prompt."""
    v = ((os.environ if env is None else env).get("GOALS_LANG") or "").strip()
    code = re.split(r"[-_]", v.lower())[0]
    if code in i18n.ENGLISH_NAMES:
        return i18n.ENGLISH_NAMES[code]
    return v if _LANG_NAME.match(v) else "English"


def system_prompt(env=None):
    return f"{SYSTEM} Write every text you produce (node titles, criteria, summaries) in {answer_language(env)}."

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["skip", "links", "new_node"],
    "properties": {
        "skip": {"type": "boolean"},
        "links": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["node_id", "role", "summary", "criteria_done", "progress_estimate", "confidence"],
            "properties": {
                "node_id": {"type": "string"}, "role": {"enum": ["main", "also"]}, "summary": {"type": "string"},
                "criteria_done": {"type": "array", "items": {"type": "integer"}},
                "progress_estimate": {"type": ["number", "null"]}, "confidence": {"type": "number"}}}},
        "new_node": {"anyOf": [{"type": "null"}, {
            "type": "object", "additionalProperties": False,
            "required": ["title", "kind", "parent_ids", "criteria", "summary", "confidence"],
            "properties": {
                "title": {"type": "string"}, "kind": {"enum": ["project", "area"]},
                "parent_ids": {"type": "array", "items": {"type": "string"}},
                "criteria": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "string"}, "confidence": {"type": "number"}}}]},
    },
}

RULES_TEXT = """How to answer:
- links: the nodes this session really moved forward. Exactly one with role=main (if any fits), the others also.
  Take the deepest node that fits, not its parents: the contribution up the graph is counted by itself.
- new_node: if no node fits and the session is a step towards a meaningful goal, propose a goal node (not a retelling
  of the session): a short title; kind=project if the goal has an end, otherwise area; parent_ids only from the list
  above; for a project, 1–4 done criteria that can be checked. Otherwise null.
- skip=true if the session is empty or a service one (a greeting, a one-minute check of settings) and moves no goal.
- summary: one sentence saying what moved.
- criteria_done: the numbers of the node's criteria the session clearly met (by the text, not by a guess).
- progress_estimate: only for a project node without criteria, how complete it is in % after this session; otherwise null.
- confidence: from 0 to 1, how sure you are of this link."""


class ClassifyError(Exception):
    pass


def active_ms(timestamps, gap=ACTIVE_GAP_MS):
    ts = sorted(t for t in timestamps if t is not None)
    return sum(b - a for a, b in zip(ts, ts[1:]) if b - a <= gap)


def _pick_texts(texts, cap=MAX_USER_CHARS):
    """First three messages (the task) and then as many of the last ones as fit (where it ended)."""
    head, tail, used = list(texts[:3]), [], sum(len(t) for t in texts[:3])
    for t in reversed(texts[3:]):
        if used + len(t) > cap:
            break
        tail.append(t)
        used += len(t)
    skipped = len(texts) - len(head) - len(tail)
    return head + ([f"… messages left out: {skipped} …"] if skipped else []) + tail[::-1]


def session_facts(s):
    items = si.read_transcript(s["path"], limit=10**9)["items"]
    replies = [it["text"] for it in items if it["role"] == "assistant"]
    # every user message from the transcript: the index keeps only the start of a long session
    users = [it["text"][:si.MAX_TEXT] for it in items if it["role"] == "user"]
    title, _ = si.title_of(s)
    org, _, _ = si.account_of(s)
    return {
        "id": s["id"], "cwd": s.get("cwd"), "branch": s.get("branch"), "title": title,
        "prs": s.get("prs") or [], "texts": _pick_texts(users),
        "last_reply": replies[-1][-MAX_REPLY_CHARS:] if replies else "",
        "last_ms": s.get("last_ms"), "out_tokens": s.get("out_tokens") or 0, "org": org,
        "active_ms": active_ms([it["ts"] for it in items]),
    }


def _norm(p):
    return (p or "").replace("\\", "/").rstrip("/").lower()


def rule_matches(g, facts, visible):
    """Nodes whose `match` fits the session: a ticket in the branch or title, a folder prefix, a branch regex."""
    tickets = {t.upper() for t in TICKET_RX.findall(f"{facts.get('branch') or ''} {facts.get('title') or ''}")}
    cwd, branch = _norm(facts.get("cwd")), facts.get("branch") or ""
    hits = []
    for nid in visible:
        m = g.nodes[nid].get("match") or {}
        if tickets & {t.upper() for t in m.get("tickets") or []} \
                or any(cwd == _norm(p) or cwd.startswith(_norm(p) + "/") for p in m.get("cwd") or []) \
                or any(_search(rx, branch) for rx in m.get("branch") or [] if branch):
            hits.append(nid)
    return hits


def _search(rx, text):
    """A broken regex in a hand-edited graph matches nothing instead of stopping every classification."""
    try:
        return re.search(rx, text)
    except re.error:
        return None


def orgs_of(s):
    """Every organisation the transcript names (owner, bridge, credential lines)."""
    found = {(s.get("owner") or {}).get("org"), (s.get("bridge") or {}).get("org"), *(s.get("cred_orgs") or [])}
    found.discard(None)
    return found


def visible_nodes(g, side):
    return [n for n in g.visible_to(side) if g.nodes[n]["status"] != "rejected"]


def build_prompt(g, visible, facts, rules):
    lines = ["Goal graph (only what this session may see). id | kind | status | path to the top | criteria"]
    for nid in sorted(visible, key=g.path_up):
        n = g.nodes[nid]
        crit = "; ".join(f"{i}.[{'x' if c['done'] else ' '}] {c['text']}" for i, c in enumerate(n["criteria"], 1))
        lines.append(f"- {nid} | {n['kind']} | {n['status']} | {g.path_up(nid)}" + (f" | {crit}" if crit else ""))
    lines += ["", RULES_TEXT]
    if rules:
        lines.append(f"- Nodes {', '.join(rules)} matched the session by ticket, folder or branch: take one of them as "
                     "main unless the text clearly contradicts it.")
    lines += ["", "Session:", f"folder: {facts['cwd']}", f"branch: {facts['branch'] or '-'}",
              f"title: {facts['title'] or '-'}"]
    if facts["prs"]:
        lines.append("PR: " + ", ".join(facts["prs"]))
    lines.append("the user's messages (in order, cut short):")
    lines += [f"- {t}" for t in facts["texts"]] or ["- (none)"]
    if facts["last_reply"]:
        lines += ["Claude's last reply (its end):", facts["last_reply"]]
    return "\n".join(lines)


_running = []  # the run_process child being waited for, so the worker's watchdog can kill its tree before exiting


def run_process(cmd, input, timeout, env, cwd):
    """subprocess.run that cannot hang. subprocess.run kills only the child on a timeout and then waits for its
    pipes without a limit: a grandchild that inherited them (on Windows `claude` may start helpers) would keep the
    worker waiting for ever. Here the whole tree is killed on a timeout (or Ctrl+C), and pipes a process outside the
    tree still holds are left to communicate()'s reader threads (daemons): the call returns at once. Closing such a
    pipe here would wait on the read a thread is blocked in. Checked on Python 3.14, whose communicate() on Windows
    also writes stdin in a thread; an older one that writes it in the caller has no timeout there (the watchdog
    still ends the worker)."""
    kw = {"start_new_session": True} if os.name != "nt" else {}
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace", env=env, cwd=cwd, **kw)
    _running.append(p)
    try:
        out, err = p.communicate(input, timeout=timeout)
    except BaseException:
        _kill_tree(p)
        raise
    finally:
        _running.remove(p)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def kill_running():
    for p in list(_running):
        _kill_tree(p)


def _kill_tree(p):
    try:
        if os.name == "nt":
            taskkill = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "taskkill.exe")
            subprocess.run([taskkill, "/T", "/F", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        else:
            import signal
            os.killpg(p.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        p.kill()
    except OSError:
        pass


def claude_runner(prompt, model=MODEL, timeout=180):
    """One headless call: no tools, no hooks, no settings or CLAUDE.md, no MCP, nothing saved to disk."""
    exe = shutil.which("claude")
    if not exe:
        raise ClassifyError("the claude command is not in PATH")
    cmd = [exe, "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
           "--no-session-persistence", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
           "--settings", '{"disableAllHooks": true}', "--disable-slash-commands", "--system-prompt", system_prompt()]
    env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOWLIST}
    try:
        r = run_process(cmd, input=prompt, timeout=timeout, env=env, cwd=os.path.expanduser("~"))
    except subprocess.TimeoutExpired:
        raise ClassifyError(f"claude -p did not answer in {timeout} s")
    try:
        d = json.loads(r.stdout)
    except ValueError:
        raise ClassifyError(f"claude -p returned no JSON (exit code {r.returncode}): {(r.stderr or r.stdout)[:300]}")
    if d.get("is_error") or not isinstance(d.get("structured_output"), dict):
        raise ClassifyError(f"claude -p: {d.get('subtype')} {str(d.get('result'))[:300]}")
    return d["structured_output"], d.get("total_cost_usd") or 0


def _clean_links(out, g, visible, rules):
    """The model's links reduced to nodes it may see, one main, rule hits always present and accepted."""
    seen, links = set(), []
    for l in out.get("links") or []:
        nid = l.get("node_id")
        if nid not in visible or nid in seen:
            continue
        seen.add(nid)
        node = g.nodes[nid]
        crit = node["criteria"]
        done = [crit[i - 1]["text"] for i in l.get("criteria_done") or []
                if isinstance(i, int) and 1 <= i <= len(crit) and not crit[i - 1]["done"]]
        pe = l.get("progress_estimate")
        pe = None if node["kind"] != "project" or crit or not isinstance(pe, (int, float)) else max(0, min(100, pe))
        conf = l.get("confidence") if isinstance(l.get("confidence"), (int, float)) else 0
        links.append({"node_id": nid, "role": l.get("role") if l.get("role") in ("main", "also") else "also",
                      "summary": str(l.get("summary") or ""), "criteria_done": done, "progress_estimate": pe,
                      "confidence": conf, "source": "rule" if nid in rules else "classifier",
                      "status": "accepted" if conf >= AUTO_ACCEPT or nid in rules else "proposed"})
    for nid in rules:
        if nid not in seen:
            links.append({"node_id": nid, "role": "main", "summary": RULE_SUMMARY,
                          "criteria_done": [], "progress_estimate": None, "confidence": 1, "status": "accepted",
                          "source": "rule"})
    # exactly one main: a rule hit first, else the model's first main, else the first link
    first = next((l for l in links if l["node_id"] in rules), None) \
        or next((l for l in links if l["role"] == "main"), None) or (links[0] if links else None)
    for l in links:
        l["role"] = "main" if l is first else "also"
    return links


def _propose_node(store, nn, side):
    """The id of the node the model's new goal stands for: one in use or already proposed with the same title, else
    a new proposed node. None when the person rejected that goal."""
    title = str(nn.get("title") or "").strip()
    if not title:
        return None
    kind = nn.get("kind") if nn.get("kind") in ("project", "area") else "project"
    with store.edit() as g:
        named = {nid: n for nid, n in g.nodes.items() if n["title"].strip().lower() == title.lower()}
        for nid, n in named.items():
            if n["side"] in (side, "shared") and n["status"] in ("active", "done", "paused"):
                return nid  # the goal exists: the session is linked to it, not to a second one of the same name
        for nid, n in named.items():
            if n["side"] == side:
                if n["status"] == "proposed":
                    return nid
                if n["status"] == "rejected":  # the person said no to this goal: do not ask again
                    return None
        visible = set(visible_nodes(g, side))
        parents = [p for p in nn.get("parent_ids") or [] if p in visible and parent_side_allowed(side, g.nodes[p]["side"])]
        criteria = [str(c) for c in nn.get("criteria") or [] if str(c).strip()][:6] if kind == "project" else []
        nid = g.add_node(title, side=side, kind=kind, status="proposed", criteria=criteria, created_by="classifier")
        for p in dict.fromkeys(parents):
            try:
                g.add_edge(nid, p)
            except GoalError:
                pass  # e.g. the parent's explicit weights already add up to 1: leave it for the inbox
        return nid


def failed(outcome):
    """Did classify_session fail, so that the next run must ask again? Every other outcome is final."""
    return outcome.startswith(FAILED + ": ")


def classify_session(store, s, runner=claude_runner, cli_org=None, force=False, dry_run=False, applied=None):
    """Classify one session (a row of session_index.load_index); returns a short outcome string. `applied`, a dict,
    gets "result" once this call's links are written: a caller that then sees an exception (the last write,
    classified.json, failed) knows the model was asked and answered, and need not ask again."""
    state = store.state().get(s["id"]) or {}
    key = [s.get("size"), s.get("mtime_ms")]
    if not force and state.get("key") == key and state.get("cli_org") == cli_org:
        return "unchanged"
    orgs = orgs_of(s)
    if not orgs or orgs != {cli_org}:  # every organisation the transcript names must be the console's
        if not dry_run:
            store.set_state(s["id"], {"key": key, "cli_org": cli_org, "result": "other-account"})
        return "another account: skipped"
    side = store.side_of_session(s)
    if side is None:  # no key: a rule added to config.json later picks it up without --force
        if not dry_run:
            store.set_state(s["id"], {"key": None, "cli_org": cli_org, "result": "no-side"})
        return "folder without a rule: skipped (goals link, or a rule in config.json)"
    g = store.load_graph()
    visible = visible_nodes(g, side)
    facts = session_facts(s)
    rules = rule_matches(g, facts, visible)
    prompt = build_prompt(g, visible, facts, rules)
    if dry_run:
        return prompt
    try:
        out, cost = runner(prompt)
    except ClassifyError as e:  # no key: the next run asks again
        store.set_state(s["id"], {"key": None, "cli_org": cli_org, "result": f"error: {e}"})
        return f"{FAILED}: {e}"

    links = [] if out.get("skip") and not rules else _clean_links(out, g, set(visible), rules)
    nn = out.get("new_node") if not out.get("skip") else None
    if nn and not any(l["role"] == "main" and l["status"] == "accepted" for l in links):
        nid = _propose_node(store, nn, side)
        if nid and not any(l["node_id"] == nid for l in links):
            links.append({"node_id": nid, "role": "main" if not links else "also",
                          "summary": str(nn.get("summary") or ""), "criteria_done": [], "progress_estimate": None,
                          "confidence": nn.get("confidence") or 0, "status": "proposed"})
    stats = {"session_id": s["id"], "source": "classifier", "model": MODEL, "side": side,
             "session_last_ms": facts["last_ms"], "out_tokens": facts["out_tokens"], "active_ms": facts["active_ms"]}
    # the model took a while: the graph and the links are read again, and written, under one lock
    with store.edit_links() as (g, known, batch):
        still = set(visible_nodes(g, side))  # not removed, not rejected, not moved to the other side
        gone = [l["node_id"] for l in links if l["node_id"] not in still]
        if not gone:
            current = {l["node_id"]: l for l in known if l["session_id"] == s["id"]}
            # a pair a person decided (manual link, /goal, the inbox) stays as they left it
            links = [l for l in links if current.get(l["node_id"], {}).get("source", "classifier") in AUTO_SOURCES]
            new_ids = {l["node_id"] for l in links}
            now = int(time.time() * 1000)
            batch += [{**old, "status": "rejected", "summary": RECLASSIFIED, "at": now}
                      for nid, old in current.items()
                      if old.get("source") in AUTO_SOURCES and nid not in new_ids and old.get("status") != "rejected"]
            batch += [{**stats, **l} for l in links]
    if gone:  # nothing written and no key: the next run asks again, over the graph as it is now
        store.set_state(s["id"], {"key": None, "cli_org": cli_org, "result": "error: graph changed"})
        return (f"{FAILED}: while the model was answering, a node was removed, rejected or moved to the other side: "
                f"{', '.join(gone)}")
    result = "skip" if out.get("skip") and not links else "ok"
    if applied is not None:
        applied["result"] = result
    store.set_state(s["id"], {"key": key, "cli_org": cli_org, "result": result, "cost": cost})
    return result + ((": " + ", ".join(f"{l['node_id']}({l['status'][0]})" for l in links)) if links
                     else ": no fitting node" if result == "ok" else "")
