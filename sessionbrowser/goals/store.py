"""Goal graph model and its files in ~/.claude/goals/.

graph.json   nodes and child->parent edges; small, may be edited by hand (it is validated on load)
links.jsonl  session->node links, append-only; the last record for a (session, node) pair wins
backups/     the previous graph.json before every write

Work and personal goals live in one graph but meet only in `shared` nodes: a work node may hang under
a work or shared parent, a personal node under a personal or shared one, a shared node only under a
shared one. A session's side comes from its folder (side_of_cwd), and a session sees only the nodes of
its own side plus the shared ones.
"""
import contextlib
import json
import os
import re
import threading
import time

from .. import i18n

HOME = os.path.expanduser("~")
GOALS_DIR = os.environ.get("GOALS_DIR") or os.path.join(HOME, ".claude", "goals")

SIDES = ("work", "personal", "shared")
KINDS = ("project", "area")  # project: finite, has a %; area: never finished, only contribution
STATUSES = ("active", "done", "paused", "proposed", "rejected")
LINK_STATUSES = ("proposed", "accepted", "rejected")
LINK_ROLES = ("main", "also")
AUTO_SOURCES = ("classifier", "rule")  # link records the classifier wrote; any other source is a person's decision
# the two summaries the program writes itself; every other one is the model's or a person's words
RULE_SUMMARY = i18n.Text("matched by ticket, folder or branch")
RECLASSIFIED = i18n.Text("reclassified")
OWN_SUMMARIES = (RULE_SUMMARY, RECLASSIFIED)
# what the same two looked like in links.jsonl before the program's texts became English
OLD_SUMMARIES = {"совпадение по тикету/папке/ветке": RULE_SUMMARY, "переклассифицировано": RECLASSIFIED}
DEFAULT_SIDE_RULES = ()  # no built-in folders: the user names them in config.json (side_rules)
DEFAULT_SESSION_SIDE = None  # a folder no rule names (home, temp): no side, the session is not sent to the model
STALE_LOCK = 120  # seconds; a lock older than this was left by a killed process
QUEUE_STALE = 15  # the same for queue.lock, which nobody holds longer than a file write
KEEP_BACKUPS = 50

TRANSLIT = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
     "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


class GoalError(i18n.TextError):
    """Why an action was refused."""


def _norm(path):
    return (path or "").replace("\\", "/").rstrip("/").lower()


def side_of_cwd(cwd, rules=DEFAULT_SIDE_RULES, default=DEFAULT_SESSION_SIDE):
    """The side of the first rule whose folder contains cwd, else `default`.

    A session is never 'shared' by default: shared nodes are only the abstract tops (career, income), and a
    session that could only see those would keep proposing new shared nodes full of details."""
    p = _norm(cwd)
    if p:
        for prefix, side in rules:
            q = _norm(prefix)
            if p == q or p.startswith(q + "/"):
                return side
    return default


def parent_side_allowed(child_side, parent_side):
    return parent_side == "shared" or parent_side == child_side


def _sides_apart(child, child_side, parent, parent_side):
    return GoalError("{0} ({1}) cannot hang under {2} ({3}): work and personal sides meet only in shared nodes",
                     child, child_side, parent, parent_side)


def slugify(title):
    out = []
    for ch in title.lower():
        if ch in TRANSLIT:
            out.append(TRANSLIT[ch])
        elif ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("-")
    return re.sub(r"-+", "-", "".join(out)).strip("-")[:40].strip("-")


def _check_weight(weight):
    if weight is None:
        return
    if not isinstance(weight, (int, float)) or isinstance(weight, bool) or not 0 <= weight <= 1:
        raise GoalError("edge weight must be between 0 and 1, got {0}", repr(weight))


class Graph:
    def __init__(self):
        self.nodes = {}  # id -> node dict
        self.edges = []  # {"child", "parent", "weight" (0..1 or None), "note"}

    # ------------------------------------------------------------ reading

    def parents(self, nid):
        return [e["parent"] for e in self.edges if e["child"] == nid]

    def children(self, nid):
        return [e["child"] for e in self.edges if e["parent"] == nid]

    def edge(self, child, parent):
        for e in self.edges:
            if e["child"] == child and e["parent"] == parent:
                return e
        return None

    def roots(self):
        has_parent = {e["child"] for e in self.edges}
        return [n for n in self.nodes if n not in has_parent]

    def ancestors(self, nid):
        seen, todo = set(), list(self.parents(nid))
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(self.parents(n))
        return seen

    def descendants(self, nid):
        seen, todo = set(), list(self.children(nid))
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(self.children(n))
        return seen

    def visible_to(self, side):
        """Nodes a session of this side may see: its own side and the shared ones."""
        return [n for n, d in self.nodes.items() if d["side"] in (side, "shared")]

    def path_up(self, nid):
        """Titles from the node to the top along the first parent, e.g. 'data < search < shop'."""
        out, seen = [], set()
        while nid and nid not in seen:
            seen.add(nid)
            out.append(self.nodes[nid]["title"])
            ps = self.parents(nid)
            nid = ps[0] if ps else None
        return " < ".join(out)

    # ------------------------------------------------------------ changes

    def _new_id(self, title):
        base = slugify(title) or "n" + os.urandom(3).hex()
        nid, k = base, 2
        while nid in self.nodes:
            nid, k = f"{base}-{k}", k + 1
        return nid

    def add_node(self, title, side, kind="project", parents=(), weight=None, node_id=None, status="active",
                 description="", criteria=(), match=None, created_by="manual"):
        title = (title or "").strip()
        if not title:
            raise GoalError("a node needs a title")
        if side not in SIDES:
            raise GoalError("side {0}: must be one of {1}", repr(side), ", ".join(SIDES))
        if kind not in KINDS:
            raise GoalError("kind {0}: must be one of {1}", repr(kind), ", ".join(KINDS))
        if status not in STATUSES:
            raise GoalError("status {0}: must be one of {1}", repr(status), ", ".join(STATUSES))
        if node_id is not None and node_id in self.nodes:
            raise GoalError("node {0} already exists", node_id)
        nid = node_id or self._new_id(title)
        self.nodes[nid] = {
            "title": title, "side": side, "kind": kind, "status": status, "description": description,
            "criteria": [{"text": c, "done": False} for c in criteria],
            "match": {"tickets": [], "cwd": [], "branch": []} | (match or {}),
            "created_by": created_by, "created_at": int(time.time() * 1000),
        }
        try:
            for p in parents:
                self.add_edge(nid, p, weight=weight)
        except GoalError:
            self.remove_node(nid)
            raise
        return nid

    def update_node(self, nid, **fields):
        node = self._get(nid)
        new = dict(node, **fields)
        if new["side"] not in SIDES or new["kind"] not in KINDS or new["status"] not in STATUSES:
            raise GoalError("invalid value: {0}", fields)
        if not str(new["title"]).strip():
            raise GoalError("a node needs a title")
        if new["side"] != node["side"]:
            for p in self.parents(nid):
                if not parent_side_allowed(new["side"], self.nodes[p]["side"]):
                    raise _sides_apart(nid, new["side"], p, self.nodes[p]["side"])
            for c in self.children(nid):
                if not parent_side_allowed(self.nodes[c]["side"], new["side"]):
                    raise _sides_apart(c, self.nodes[c]["side"], nid, new["side"])
        node.update(fields)

    def remove_node(self, nid):
        self._get(nid)
        self.edges = [e for e in self.edges if nid not in (e["child"], e["parent"])]
        del self.nodes[nid]

    def set_criterion(self, nid, index, done):
        crit = self._get(nid)["criteria"]
        if not 0 <= index < len(crit):
            raise GoalError("{0} has no criterion #{1}", nid, index + 1)
        crit[index]["done"] = bool(done)

    def add_criterion(self, nid, text):
        self._get(nid)["criteria"].append({"text": text, "done": False})

    def add_edge(self, child, parent, weight=None, note=""):
        c, p = self._get(child), self._get(parent)
        if child == parent or child in self.ancestors(parent):
            raise GoalError("edge {0} -> {1} makes a cycle", child, parent)
        if self.edge(child, parent):
            raise GoalError("edge {0} -> {1} already exists", child, parent)
        if not parent_side_allowed(c["side"], p["side"]):
            raise _sides_apart(child, c["side"], parent, p["side"])
        _check_weight(weight)
        self._check_weight_sum(parent, extra=weight or 0)
        self.edges.append({"child": child, "parent": parent, "weight": weight, "note": note})

    def set_weight(self, child, parent, weight):
        e = self.edge(child, parent)
        if not e:
            raise GoalError("no edge {0} -> {1}", child, parent)
        _check_weight(weight)
        self._check_weight_sum(parent, extra=(weight or 0) - (e["weight"] or 0))
        e["weight"] = weight

    def remove_edge(self, child, parent):
        if not self.edge(child, parent):
            raise GoalError("no edge {0} -> {1}", child, parent)
        self.edges = [e for e in self.edges if not (e["child"] == child and e["parent"] == parent)]

    def merge_into(self, a, b):
        """Fold node `a` into `b`: b takes a's parents, children, criteria, description and match; a is removed.
        Where b already has an edge to the same node, b's edge (and weight) stays. Raises GoalError and leaves the
        graph half-changed on a cycle, a side rule or a weight sum: call it on a copy or inside Store.edit()."""
        na, nb = self._get(a), self._get(b)
        if a == b:
            raise GoalError("a node cannot be merged into itself")
        if na["side"] != nb["side"]:
            raise GoalError("only nodes of the same side can be merged: {0}", f"{a} ({na['side']}), {b} ({nb['side']})")
        ups = [e for e in self.edges if e["child"] == a]
        downs = [e for e in self.edges if e["parent"] == a]
        self.remove_node(a)
        for e in ups:
            if e["parent"] != b and not self.edge(b, e["parent"]):
                self.add_edge(b, e["parent"], weight=e["weight"], note=e["note"])
        for e in downs:
            if e["child"] != b and not self.edge(e["child"], b):
                self.add_edge(e["child"], b, weight=e["weight"], note=e["note"])
        have = {c["text"] for c in nb["criteria"]}
        nb["criteria"] += [dict(c) for c in na["criteria"] if c["text"] not in have]
        if not nb.get("description"):
            nb["description"] = na.get("description", "")
        ma, mb = na.get("match") or {}, nb.get("match") or {}
        nb["match"] = {k: sorted(set(mb.get(k) or []) | set(ma.get(k) or [])) for k in set(ma) | set(mb)}

    def _check_weight_sum(self, parent, extra=0):
        total = sum(e["weight"] or 0 for e in self.edges if e["parent"] == parent) + extra
        if total > 1 + 1e-9:
            raise GoalError("the weights of {0}'s children would sum to {1} > 1", parent, f"{total:.2f}")

    def _get(self, nid):
        if nid not in self.nodes:
            raise GoalError("no node {0}", repr(nid))
        return self.nodes[nid]

    # ------------------------------------------------------------ JSON

    def to_json(self):
        return {"version": 1, "nodes": self.nodes, "edges": self.edges}

    @classmethod
    def from_json(cls, data):
        """Rebuild through add_node/add_edge so a hand-edited file passes the same checks."""
        g = cls()
        for nid, n in (data.get("nodes") or {}).items():
            g.add_node(n.get("title", ""), side=n.get("side"), kind=n.get("kind", "project"), node_id=nid,
                       status=n.get("status", "active"), description=n.get("description", ""),
                       match=n.get("match"), created_by=n.get("created_by", "manual"))
            g.nodes[nid]["criteria"] = [{"text": c["text"], "done": bool(c.get("done"))}
                                        for c in n.get("criteria") or []]
            g.nodes[nid]["created_at"] = n.get("created_at", g.nodes[nid]["created_at"])
            for k, v in n.items():  # keep fields this version does not know
                g.nodes[nid].setdefault(k, v)
        for e in data.get("edges") or []:
            g.add_edge(e["child"], e["parent"], weight=e.get("weight"), note=e.get("note", ""))
        return g


def _check_link(rec):
    if not rec.get("session_id") or not rec.get("node_id"):
        raise GoalError("a link needs session_id and node_id")
    if rec.setdefault("status", "accepted") not in LINK_STATUSES:
        raise GoalError("link status {0}", repr(rec["status"]))
    if rec.setdefault("role", "main") not in LINK_ROLES:
        raise GoalError("link role {0}", repr(rec["role"]))
    pe = rec.get("progress_estimate")
    if pe is not None and not (isinstance(pe, (int, float)) and 0 <= pe <= 100):
        raise GoalError("progress estimate {0} is outside 0..100", repr(pe))


RETRIES = 100  # x RETRY_PAUSE: how long a Windows sharing violation may last before it is an error
RETRY_PAUSE = 0.02


def _retry(fn):
    """On Windows a file another thread or process has open for reading cannot be replaced, and a file being
    replaced cannot be opened for a moment: both raise PermissionError. They pass in milliseconds."""
    for _ in range(RETRIES - 1):
        try:
            return fn()
        except PermissionError:
            time.sleep(RETRY_PAUSE)
    return fn()


def _read_bytes(path):
    """File contents; FileNotFoundError when it does not exist (never an empty result for a busy file)."""
    def read():
        with open(path, "rb") as f:
            return f.read()
    return _retry(read)


def _write_bytes(path, data):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        _retry(lambda: os.replace(tmp, path))
    except OSError:
        with contextlib.suppress(OSError):  # the old file stays; no temp files pile up next to it
            os.remove(tmp)
        raise


def _break_stale_lock(path, seen):
    """Remove the lock file only if it still holds the token `seen` (the stale one we looked at). Two waiters can
    both see a stale lock; the second must not delete the fresh lock the first one has just taken."""
    aside = f"{path}.{os.urandom(4).hex()}.stale"
    try:
        os.rename(path, aside)
    except (FileNotFoundError, PermissionError):
        return False
    with open(aside, "rb") as f:
        got = f.read()
    if got == seen:
        os.remove(aside)
        return True
    try:
        os.rename(aside, path)  # it was somebody's fresh lock: put it back
    except FileExistsError:
        os.remove(aside)  # a third process took the place meanwhile; that one holds the lock now
    return False


def _at(item):
    v = item.get("at")
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _backup_stamp(ns=None):
    ns = time.time_ns() if ns is None else ns
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(ns // 10**9)) + f"-{ns % 10**9:09d}"


def _backup_path(folder):
    """A free name for the next backup; the caller holds the lock. The clock can stand still between two writes (on
    Windows before Python 3.13 it moves every ~15 ms), and the second one must not replace the first one's backup."""
    ns = time.time_ns()
    while os.path.exists(path := os.path.join(folder, f"graph-{_backup_stamp(ns)}.json")):
        ns += 1
    return path


class Store:
    def __init__(self, root=None):
        self.root = root or GOALS_DIR
        self.graph_path = os.path.join(self.root, "graph.json")
        self.links_path = os.path.join(self.root, "links.jsonl")
        self.lock_path = os.path.join(self.root, "graph.lock")
        self.config_path = os.path.join(self.root, "config.json")
        self.state_path = os.path.join(self.root, "classified.json")
        self.inbox_dir = os.path.join(self.root, "inbox")  # one file per session from the Stop hook, no lock needed
        self.queue_path = os.path.join(self.root, "queue.json")  # the worker's queue; it merges the inbox into it
        self.queue_lock_path = os.path.join(self.root, "queue.lock")  # its own lock, never the graph's
        self.worker_lock_path = os.path.join(self.root, "worker.lock")  # held by the running worker (worker.WorkerLock)
        self.backups = os.path.join(self.root, "backups")
        os.makedirs(self.backups, exist_ok=True)

    def config(self):
        try:
            return json.loads(_read_bytes(self.config_path).decode("utf-8"))
        except FileNotFoundError:
            return {}

    def side_rules(self):
        return self.config().get("side_rules") or DEFAULT_SIDE_RULES

    def mixed_rules(self):
        """Folders that hold both work and personal sessions (`mixed_folders` in config.json), as rules."""
        folders = self.config().get("mixed_folders") or ()
        return [[f, "mixed"] for f in ([folders] if isinstance(folders, str) else folders)]

    def side_of(self, cwd):
        return self.side_of_session({"cwd": cwd})

    def side_of_session(self, s):
        """Side from every folder the session was in (`cwds`, and start, last, relocated): any work folder makes it work.
        None when no folder is named by a rule and config.json sets no default_side, and for a session that was in a
        mixed folder and in no work one: it may be either."""
        rules = self.side_rules()
        folders = (s.get("cwd"), s.get("last_cwd"), s.get("relocated"), *(s.get("cwds") or ()))
        sides = {side_of_cwd(p, rules, None) for p in folders if p}
        sides.discard(None)
        if "work" in sides:
            return "work"
        mixed = self.mixed_rules()
        if any(side_of_cwd(p, mixed, None) for p in folders if p):
            return None
        if sides:
            return sorted(sides)[0]
        return self.config().get("default_side") or DEFAULT_SESSION_SIDE

    def load_graph(self):
        try:
            raw = _read_bytes(self.graph_path)
        except FileNotFoundError:
            return Graph()
        return Graph.from_json(json.loads(raw.decode("utf-8")))

    def _save_graph(self, g):
        data = (json.dumps(g.to_json(), ensure_ascii=False, indent=1) + "\n").encode("utf-8")
        Graph.from_json(json.loads(data.decode("utf-8")))  # never write what cannot be read back
        if os.path.exists(self.graph_path):
            old = _read_bytes(self.graph_path)
            if old == data:
                return
            _write_bytes(_backup_path(self.backups), old)
            for name in sorted(os.listdir(self.backups))[:-KEEP_BACKUPS]:
                os.remove(os.path.join(self.backups, name))
        _write_bytes(self.graph_path, data)

    @contextlib.contextmanager
    def _lock(self, wait, path=None, stale=STALE_LOCK):
        path = path or self.lock_path
        deadline = time.time() + wait
        token = f"{os.getpid()}-{threading.get_ident()}-{os.urandom(4).hex()}".encode()
        while True:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, token)
                os.close(fd)
                break
            except (FileExistsError, PermissionError):  # Windows: PermissionError while the lock is being deleted
                try:
                    seen = _read_bytes(path)
                    if time.time() - os.path.getmtime(path) > stale and _break_stale_lock(path, seen):
                        continue
                except FileNotFoundError:
                    continue
                if time.time() >= deadline:
                    raise GoalError("the graph is busy in another process {0}" if path == self.lock_path
                                    else "the file is busy in another process {0}", f"({path})")
                time.sleep(0.05)
        try:
            yield
        finally:
            with contextlib.suppress(FileNotFoundError):
                _retry(lambda: os.remove(path))

    # ------------------------------------------------------------ queue of the Stop hook

    def queue_lock(self, wait=10):
        # held for milliseconds, so a lock this old was left by a killed hook or worker: do not make every hook
        # on the machine wait the graph's STALE_LOCK for it
        return self._lock(wait, self.queue_lock_path, stale=QUEUE_STALE)

    def queue(self):
        """session id -> {"path": transcript, "cwd", "at": ms of the last Stop, and after a failed call "tries" and
        "retry_at" (seconds, like file mtimes)}. Entries that are not objects (a hand edit) are dropped."""
        try:
            q = json.loads(_read_bytes(self.queue_path).decode("utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError:  # a hand-edited or broken file: pending work is lost, attachment is not
            return {}
        return {k: v for k, v in q.items() if isinstance(v, dict)} if isinstance(q, dict) else {}

    def put_inbox(self, sid, item):
        """The Stop hook's write: one file per session, replaced whole (a later Stop of the same session wins). No
        lock to wait for, so a busy or abandoned queue.lock can never cost a turn its entry. `sid` must be a safe
        file name (hook.SID_RX)."""
        os.makedirs(self.inbox_dir, exist_ok=True)
        _write_bytes(os.path.join(self.inbox_dir, sid + ".json"), json.dumps(item, ensure_ascii=False).encode("utf-8"))

    def inbox(self):
        """session id -> entry, without taking anything (for a look and for tests)."""
        out = {}
        for name in self._inbox_names():
            if name.endswith(".json"):
                with contextlib.suppress(OSError, ValueError):
                    out[name[:-5]] = json.loads(_read_bytes(os.path.join(self.inbox_dir, name)).decode("utf-8"))
        return out

    def _inbox_names(self):
        try:
            return sorted(os.listdir(self.inbox_dir))
        except FileNotFoundError:
            return []

    def take_inbox(self):
        """Take every inbox entry: each file is first renamed aside, so a Stop that writes the same session meanwhile
        makes a new file (taken next time) instead of being deleted unread. Returns (entries, files set aside): the
        caller removes those files with drop_taken() only after the entries are safely in queue.json, so a failed
        write or a killed worker leaves them to be taken again. A file that cannot be read now stays aside; a broken
        one (bad JSON) goes; a hook's temp file older than an hour (the hook was killed mid-write) is removed."""
        out, taken = {}, []
        for name in self._inbox_names():
            path = os.path.join(self.inbox_dir, name)
            if name.endswith(".json"):
                aside = f"{path}.{os.urandom(4).hex()}.taking"
                try:
                    _retry(lambda: os.replace(path, aside))
                except FileNotFoundError:
                    continue
            elif name.endswith(".taking"):
                aside = path
            else:
                with contextlib.suppress(OSError):
                    if time.time() - os.path.getmtime(path) > 3600:
                        os.remove(path)
                continue
            sid = name.split(".json")[0]
            try:
                item = json.loads(_read_bytes(aside).decode("utf-8"))
            except OSError:
                continue  # not readable now: it stays aside and is taken next time
            except ValueError:
                item = None
            taken.append(aside)
            if isinstance(item, dict) and (sid not in out or _at(item) >= _at(out[sid])):
                out[sid] = item
        return out, taken

    @staticmethod
    def drop_taken(paths):
        for p in paths:
            with contextlib.suppress(FileNotFoundError):
                _retry(lambda: os.remove(p))

    def inbox_waiting(self):
        return any(n.endswith((".json", ".taking")) for n in self._inbox_names())

    def change_queue(self, fn, wait=10):
        """Run fn(queue) under the queue lock; it changes the dict in place; written only if it changed."""
        with self.queue_lock(wait):
            q = self.queue()
            before = json.dumps(q, sort_keys=True)
            fn(q)
            if json.dumps(q, sort_keys=True) != before:
                _write_bytes(self.queue_path, (json.dumps(q, ensure_ascii=False, indent=0) + "\n").encode("utf-8"))
            return q

    @contextlib.contextmanager
    def edit(self, wait=10):
        """Load the graph under a lock, let the caller change it, save it if no exception escaped."""
        with self._lock(wait):
            g = self.load_graph()
            yield g
            self._save_graph(g)

    @contextlib.contextmanager
    def edit_with_links(self, wait=10):
        """Like edit(), for a change of the graph that also writes links (merge, delete): yields (graph, current
        links, list to put new link records in). Under one lock: the links are read after the lock is taken, the
        new records are validated before anything is written, then the graph is saved and the records appended.
        A refusal at any check leaves both files as they were."""
        with self._lock(wait):
            g, out = self.load_graph(), []
            yield g, self.links(), out
            recs = self._prepare_links(out)
            self._save_graph(g)
            self._append_unlocked(recs)

    @contextlib.contextmanager
    def edit_links(self, wait=10):
        """For links that depend on what is in the store now: yields (graph, links, list for new records), all read
        and the records appended under one lock, so a node removed or a decision made meanwhile is seen."""
        with self._lock(wait):
            out = []
            yield self.load_graph(), self.links(), out
            self._append_unlocked(self._prepare_links(out))

    def append_link(self, rec):
        return self.append_links([rec])[0]

    def append_links(self, recs):
        """Validate all, then write all in one append under the lock: a batch lands whole or not at all."""
        recs = self._prepare_links(recs)
        with self._lock(10):
            self._append_unlocked(recs)
        return recs

    @staticmethod
    def _prepare_links(recs):
        recs = [dict(r) for r in recs]
        now = int(time.time() * 1000)
        for r in recs:
            _check_link(r)
            r.setdefault("at", now)
        return recs

    def _append_unlocked(self, recs):
        if not recs:
            return
        data = b"".join((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8") for r in recs)

        def append():
            with open(self.links_path, "ab+") as f:
                f.seek(0, os.SEEK_END)
                if f.tell():
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":  # a torn last line from a crash: do not glue onto it
                        f.write(b"\n")
                f.write(data)
        _retry(append)

    def link_log(self):
        try:
            raw = _read_bytes(self.links_path)
        except FileNotFoundError:
            return []
        out = []
        for line in raw.split(b"\n"):
            try:  # line by line: a torn line (even inside a multi-byte letter) costs only itself
                rec = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out

    def state(self):
        """session id -> what the classifier last did with it (transcript size/mtime, result)."""
        try:
            return json.loads(_read_bytes(self.state_path).decode("utf-8"))
        except FileNotFoundError:
            return {}

    def set_state(self, sid, rec):
        with self._lock(10):
            st = self.state()
            st[sid] = dict(rec, at=int(time.time() * 1000))
            _write_bytes(self.state_path, (json.dumps(st, ensure_ascii=False, indent=0) + "\n").encode("utf-8"))

    def links(self):
        """Current state: the last record for every (session, node) pair."""
        last = {}
        for rec in self.link_log():
            last[(rec.get("session_id"), rec.get("node_id"))] = rec
        for rec in last.values():  # a person's summary that happens to be the same words stays as it was typed
            if rec.get("source") in AUTO_SOURCES and isinstance(rec.get("summary"), str):
                rec["summary"] = OLD_SUMMARIES.get(rec["summary"], rec["summary"])
        return list(last.values())
