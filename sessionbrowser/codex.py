"""Index, transcript reader and search for OpenAI Codex sessions (CLI, exec, IDE extension, desktop app, T3 Code).

Every Codex program writes the same rollout files: `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl`
and, once archived, `$CODEX_HOME/archived_sessions/`. Where to look, which copy of a rollout counts and how token
deltas come out of the cumulative counters follow ccusage's Codex adapter (github.com/ryoppippi/ccusage, MIT); the
conversation, which ccusage does not read, follows Codex's own `protocol.rs` and `rollout/src/policy.rs`.

Codex may compress old rollouts to `.jsonl.zst`; the standard library reads those since Python 3.14, on an older one
they are not listed.
"""
import base64
import collections
import glob
import json
import os
import re

try:
    from compression import zstd
except ImportError:  # Python before 3.14
    zstd = None

from .antigravity import EMAIL_RX, MAX_TEXT, MAX_TEXTS_TOTAL, page_of, parse_ts_ms, search_items
from .goals.store import _write_bytes

CACHE = os.path.join(os.path.expanduser("~"), ".claude", "cache", "codex_index.json")
CACHE_VERSION = 2
SUBDIRS = ("sessions", "archived_sessions")  # the active copy of a rollout wins over the archived one
EXTENSIONS = (".jsonl", ".jsonl.zst")

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# a reverted thread's file has a rollout id of its own after the thread id
ROLLOUT_RX = re.compile(rf"^rollout-(\d{{4}}-\d\d-\d\dT\d\d-\d\d-\d\d)-({_UUID})(?:_{_UUID})?\.jsonl(?:\.zst)?$")
# the IDE extension and the desktop app put their own context, under headings, before the person's text
IDE_CONTEXT_RX = re.compile(r"\s*# .*?^## My request for Codex:", re.S | re.M)
INJECTED_RX = re.compile(r"^\s*(?:# AGENTS\.md instructions|<([a-z_]*_[a-z_]*|skill)>.*</\1>\s*$)", re.S)
PATCH_FILE_RX = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)
KINDS = ("in", "cache_read", "cache_write", "out")


def _dict(v):
    return v if isinstance(v, dict) else {}


def _str(v):
    return v if isinstance(v, str) and v else None


def _int(v):
    return v if isinstance(v, int) and v > 0 else 0


def _folder(v):
    """A folder as the person writes it: without the \\\\?\\ prefix Windows programs put before long paths."""
    v = _str(v)
    return v[4:] if v and v.startswith("\\\\?\\") and v[5:6] == ":" else v


# ---------------------------------------------------------------- files


def default_homes(user_home=None):
    """Existing Codex homes: `$CODEX_HOME` (several with commas, as in ccusage), else ~/.codex."""
    raw = [p.strip() for p in os.environ.get("CODEX_HOME", "").split(",") if p.strip()]
    if not raw:
        base = user_home or (os.environ.get("USERPROFILE") if os.name == "nt" else None) or os.path.expanduser("~")
        raw = [os.path.join(base, ".codex")]
    homes = {}
    for p in raw:
        if os.path.isdir(p):
            rp = os.path.realpath(p)
            homes.setdefault(os.path.normcase(rp), rp)
    return list(homes.values())


def discover(homes):
    """{thread id: {path, home, size, mtime_ns}}: one file per thread. A thread that was reverted goes on in a new
    rollout, so the latest start time (it is in the name) wins; file times change when a folder is copied. Of the
    copies of one rollout an active file wins over an archived one, then a plain one over a compressed one."""
    best = {}
    for home in homes:
        for sub in SUBDIRS:
            for folder, _, names in os.walk(os.path.join(home, sub)):
                for name in names:
                    m = ROLLOUT_RX.match(name)
                    if not m or (zstd is None and name.endswith(".zst")):
                        continue
                    path = os.path.join(folder, name)
                    try:
                        st = os.stat(path)
                    except OSError:  # gone since it was listed
                        continue
                    rank = (m.group(1), sub == "sessions", not name.endswith(".zst"), st.st_mtime_ns)
                    if m.group(2) not in best or rank > best[m.group(2)]["rank"]:
                        best[m.group(2)] = {"path": path, "home": home, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "rank": rank}
    return best


def _open(path):
    if not path.endswith(".zst"):
        return open(path, "rb")
    if zstd is None:
        raise OSError("reading .zst needs Python 3.14")
    return zstd.open(path, "rb")


def _base_file(path, rollout_id):
    """The file of the rollout `path` continues, in the same Codex home, or None."""
    head = path
    while os.path.basename(head) not in SUBDIRS:
        parent = os.path.dirname(head)
        if parent == head:
            return None
        head = parent
    for sub in SUBDIRS:
        for ext in EXTENSIONS if zstd else EXTENSIONS[:1]:
            hits = glob.glob(os.path.join(glob.escape(os.path.dirname(head)), sub, "**", f"rollout-*{rollout_id}{ext}"), recursive=True)
            if hits:
                return hits[0]
    return None


def _records(path, end=None, seen=(), lost=None):
    """The rollout's lines as (type, payload, ms), `session_meta` once and first. A fork or a reverted thread may keep
    only what came after the split and name the file with its beginning (`history_base`): that part comes before its own.
    A beginning that is not there or cannot be read is left out and put into the list `lost`: the id of the missing
    rollout, or None for a file that is there but failed."""
    lost = [] if lost is None else lost
    with _open(path) as f:
        pos, started = 0, False
        for line in f:
            pos += len(line)
            if end is not None and pos > end:
                return
            try:
                d = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if not isinstance(d, dict) or not isinstance(d.get("payload"), dict):
                continue
            kind, payload = d.get("type"), d["payload"]
            if kind == "session_meta":
                if started:  # copied from the thread this one was forked from
                    continue
                started = True
                yield kind, payload, parse_ts_ms(d.get("timestamp"))
                base = _dict(payload.get("history_base"))
                rid = base.get("thread_id")
                named = isinstance(rid, str) and re.fullmatch(_UUID, rid)
                found = _base_file(path, rid) if named else None
                if named and not found:
                    lost.append(rid)
                if found and found != path and found not in seen:
                    try:
                        for r in _records(found, _int(base.get("end_byte_offset")), (*seen, path), lost):
                            if r[0] != "session_meta":
                                yield r
                    except Exception:  # busy or damaged (zstd has errors of its own): the rest is still worth showing
                        lost.append(None)
                continue
            yield kind, payload, parse_ts_ms(d.get("timestamp"))


# ---------------------------------------------------------------- one record


def _texts(content):
    return "\n".join(b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)) if isinstance(content, list) else ""


def _command(v):
    """A shell command as text; of `["bash", "-lc", "ls"]` only what the shell was asked to run."""
    if isinstance(v, list):
        v = [str(x) for x in v]
        return v[2] if len(v) == 3 and v[1].lower() in ("-lc", "-c", "-command", "/c") else " ".join(v)
    return v if isinstance(v, str) else ""


def tool_line(p):
    """One-line description of a tool call item, or None when the item is not a call."""
    kind, name, arg = p.get("type"), _str(p.get("name")) or "tool", ""
    if kind == "function_call":
        try:
            args = _dict(json.loads(p.get("arguments")))
        except (ValueError, TypeError):
            args = {}
        arg = next((c for c in (_command(args.get(k)) for k in ("command", "cmd", "path", "query", "url", "pattern", "message", "prompt")) if c), "")
    elif kind == "custom_tool_call":
        raw = _str(p.get("input")) or ""
        arg = ", ".join(PATCH_FILE_RX.findall(raw)) or raw
    elif kind == "local_shell_call":
        name, arg = "shell", _command(_dict(p.get("action")).get("command"))
    elif kind == "web_search_call":
        a = _dict(p.get("action"))
        name, arg = "web_search", _str(a.get("query")) or _str(a.get("url")) or ""
    else:
        return None
    arg = " ".join(arg.split())[:160]
    return f"{name}: {arg}" if arg else name


def _person_text(text):
    if not isinstance(text, str):
        return ""
    context = IDE_CONTEXT_RX.match(text)
    return text[context.end() if context else 0:].strip()


def _message(kind, p):
    """(role, text) of a record, or None. Role `raw_user` is a message as sent to the model: Codex sends its own
    context in that role too, so it counts only in a rollout that has no event naming what the person typed."""
    what = p.get("type")
    if kind == "event_msg":
        if what == "user_message":
            return "user", _person_text(p.get("message"))
        item = _dict(p.get("item"))
        if what == "item_completed" and item.get("type") == "UserMessage":  # "paginated" history writes this instead
            return "user", _person_text(_texts(item.get("content")))
    elif kind == "compacted":
        return "summary", (_str(p.get("message")) or "").strip()
    elif kind == "response_item":
        if what == "message":
            text = _texts(p.get("content"))
            if p.get("role") == "assistant":
                return "assistant", text.strip()
            if p.get("role") == "user" and not INJECTED_RX.match(text):
                return "raw_user", _person_text(text)
        else:
            line = tool_line(p)
            return ("tool", line) if line else None
    return None


def _one_user_source(items):
    """Drop the raw user messages when the events name the person's text, else call them the person's."""
    if any(i[0] == "user" for i in items):
        return [i for i in items if i[0] != "raw_user"]
    return [("user", *i[1:]) if i[0] == "raw_user" else i for i in items]


# ---------------------------------------------------------------- scanner and cache


def app_label(meta):
    origin, source = str(meta.get("originator") or "").lower(), meta.get("source")
    if origin.startswith("t3"):
        return "T3 · Codex"
    if "desktop" in origin:
        return "Codex App"
    if source == "exec":
        return "Codex exec"
    if source == "cli":
        return "Codex CLI"
    return "Codex VS Code" if "vscode" in origin else "Codex"


def _usage(v):
    """Codex counts cached input inside `input_tokens`; here every kind is apart. None for anything unreadable."""
    if not isinstance(v, dict) or not isinstance(v.get("input_tokens"), int):
        return None
    inp, read, write = _int(v["input_tokens"]), _int(v.get("cached_input_tokens")), _int(v.get("cache_write_input_tokens"))
    return {"in": max(0, inp - read - write), "cache_read": read, "cache_write": write, "out": _int(v.get("output_tokens"))}


def _parent_of(meta):
    """(is it a thread Codex started itself, id of the thread that started it)."""
    source = _dict(meta.get("source"))
    sub = source.get("subagent")
    spawn = _dict(_dict(sub).get("thread_spawn"))
    return bool(sub or source.get("internal")), _str(spawn.get("parent_thread_id")) or _str(meta.get("parent_thread_id"))


def scan_rollout(path):
    """One pass over a rollout; the raw facts in the shape of session_index.scan_session."""
    meta, items, cwds, answers = {}, [], [], collections.Counter()
    model = last_cwd = permission = first_ms = last_ms = ctx_kinds = ctx_window = previous = None
    tok, tok_by_model, lost = dict.fromkeys(KINDS, 0), {}, []
    for kind, p, ms in _records(path, lost=lost):
        if ms is not None:
            first_ms = ms if first_ms is None else min(first_ms, ms)
            last_ms = ms if last_ms is None else max(last_ms, ms)
        if kind in ("session_meta", "turn_context"):
            if kind == "session_meta":
                meta = p
            else:
                model = _str(p.get("model")) or model
                if model:
                    answers[model] += 0  # named even if it never answers
                policy = p.get("approval_policy")  # a name, or {name: its settings}
                permission = _str(policy) or next(iter(_dict(policy)), permission)
            folder = _folder(p.get("cwd"))
            if folder:
                last_cwd = folder
                if folder not in cwds:
                    cwds.append(folder)
            continue
        if kind == "event_msg" and p.get("type") == "token_count":
            info = _dict(p.get("info"))
            total, last = _usage(info.get("total_token_usage")), _usage(info.get("last_token_usage"))
            ctx_window = _int(info.get("model_context_window")) or ctx_window
            if last and any(last.values()):
                ctx_kinds = last
            if total and total == previous:  # the same counters written again
                continue
            delta = last or (total and {k: max(0, total[k] - (previous or {}).get(k, 0)) for k in KINDS})
            previous = total or previous
            if delta:
                per = tok_by_model.setdefault(model or "?", dict.fromkeys(KINDS, 0))
                for k in KINDS:
                    tok[k] += delta[k]
                    per[k] += delta[k]
            continue
        msg = _message(kind, p)
        if msg and msg[1]:
            items.append(msg)
            if msg[0] == "assistant" and model:
                answers[model] += 1
    users, texts, chars = [t for r, t in _one_user_source(items) if r == "user"], [], 0
    for t in users:
        if chars >= MAX_TEXTS_TOTAL:
            break
        texts.append(t[:MAX_TEXT])
        chars += len(texts[-1])
    internal, parent = _parent_of(meta)
    return {
        "source": "codex",
        "internal": internal,
        "parent": parent,
        "codex_account": _str(meta.get("creator_account_id")),
        "entrypoints": [app_label(meta)],
        "owner": None,
        "bridge": None,
        "cred_orgs": [],
        "ide": None,
        "has_ide": False,
        "ai_title": None,
        "summary": None,
        "first": texts[0] if texts else None,
        "cwd": cwds[0] if cwds else None,
        "last_cwd": last_cwd,
        "relocated": None,
        "cwds": cwds,
        "branch": _str(_dict(meta.get("git")).get("branch")),
        "first_ms": first_ms,
        "last_ms": last_ms,
        "models": [list(m) for m in answers.most_common()],
        "n_user": len(users),
        "n_assistant": sum(r == "assistant" for r, _ in items),
        "ctx_tokens": sum(ctx_kinds.values()) if ctx_kinds else 0,
        "ctx_window": ctx_window,
        "out_tokens": tok["out"],
        "ctx_kinds": ctx_kinds,
        "tok": tok,
        "tok_by_model": tok_by_model,
        "cost": None,
        "prs": [],
        "version": _str(meta.get("cli_version")),
        "permission": permission,
        "continued_in": None,
        "texts": texts,
        "lost": lost,
    }


def thread_names(home):
    """{thread id: the name given to it in Codex}; the file is append-only, so the last line of a thread wins."""
    names = {}
    try:
        with open(os.path.join(home, "session_index.jsonl"), encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = _dict(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                if _str(d.get("id")) and isinstance(d.get("thread_name"), str):
                    names[d["id"]] = d["thread_name"].strip()
    except OSError:
        pass
    return names


def login(home):
    """(e-mail, account id) of the ChatGPT account Codex is signed in to. Of auth.json only these two are taken; the
    tokens in it are never kept, shown or sent. (None, None) for an API key, a system keyring or no login."""
    try:
        with open(os.path.join(home, "auth.json"), encoding="utf-8") as f:
            tokens = _dict(_dict(json.load(f)).get("tokens"))
        part = tokens["id_token"].split(".")[1]
        claims = _dict(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))))
    except (OSError, ValueError, KeyError, IndexError, AttributeError, RecursionError):
        return None, None
    email = _str(claims.get("email")) or _str(_dict(claims.get("https://api.openai.com/profile")).get("email"))
    return (email if email and EMAIL_RX.match(email) else None), _str(tokens.get("account_id"))


def other_login(row):
    """Who Codex is signed in as now, when that is another account than the session's, else None. The session's
    account or the present one may be unknown: then there is nothing to say. Read afresh, not taken from the list."""
    email, account = login(row["codex_home"])
    if not row.get("codex_account") or not account or account == row["codex_account"]:
        return None
    return email or f"Codex {account[:8]}"


def _read_cache(path):
    try:
        with open(path, encoding="utf-8") as f:
            cache = _dict(json.load(f))
    except (OSError, ValueError):
        return {}
    return _dict(cache.get("files")) if cache.get("version") == CACHE_VERSION else {}


def _write_cache(path, files):
    """Save the scan cache; failing is not an error (see session_index._write_cache)."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _write_bytes(path, json.dumps({"version": CACHE_VERSION, "files": files}, ensure_ascii=False).encode("utf-8"))
    except (OSError, ValueError):
        pass


def load_index(homes=None, cache_path=None):
    """Return (sessions, number of files read again). Threads Codex started itself (sub-agents, reviews) are not
    sessions of their own: they are counted in `subagents` of the thread that started them."""
    homes = default_homes() if homes is None else homes
    cache_path = cache_path or CACHE
    cached, files, facts, scanned = _read_cache(cache_path), {}, {}, 0
    found = discover(homes)
    for entry in found.values():
        path, key = entry["path"], [entry["size"], entry["mtime_ns"]]
        hit = cached.get(path)
        # a beginning that was missing (it lies in another file, so the key says nothing of it) may be back
        if hit and hit.get("key") == key and not any(_base_file(path, rid) for rid in hit["data"]["lost"]):
            files[path], facts[path] = hit, hit["data"]
            continue
        try:
            data = facts[path] = scan_rollout(path)
            scanned += 1
            if None not in data["lost"]:  # a beginning that failed is not a success: the next run reads again
                files[path] = {"key": key, "data": data}
        except Exception:  # busy, gone, damaged: one file never costs the list
            if hit:  # what was read before, under its old key, so that the next run reads again
                files[path], facts[path] = hit, hit["data"]
    if scanned or set(files) != set(cached):
        _write_cache(cache_path, files)

    names = {home: thread_names(home) for home in homes}
    logins = {home: login(home) for home in homes}
    sessions, children = {}, collections.Counter()
    for tid, entry in found.items():
        data = facts.get(entry["path"])
        if data is None:
            continue
        if data["internal"]:
            children[data["parent"]] += 1
            continue
        s = {k: v for k, v in data.items() if k != "lost"}
        s.update(id=tid, path=entry["path"], codex_home=entry["home"], size=entry["size"], mtime_ms=entry["mtime_ns"] // 1_000_000)
        s["custom_title"] = names[entry["home"]].get(tid) or None
        email, account = logins[entry["home"]]
        # an old rollout does not say whose it is: the present login is the best guess, as for Antigravity
        known = email if s["codex_account"] in (None, account) else None
        s["email"], s["account_src"] = known, "auth.json" if known else ("session_meta" if s["codex_account"] else None)
        sessions[tid] = s
    for tid, s in sessions.items():
        s["subagents"] = children[tid]
    return list(sessions.values()), scanned


# ---------------------------------------------------------------- transcript and search


def read_transcript(path, before=None, limit=150, max_chars=20000, terms=None):
    """The conversation in the shape of `session_index.read_transcript`."""
    found = []
    for kind, p, ms in _records(path):
        msg = _message(kind, p)
        if msg and msg[1]:
            found.append((*msg, ms))
    items = []
    for role, text, ms in _one_user_source(found):
        if role == "tool" and items and items[-1]["role"] == "tool":
            items[-1]["text"] += "\n" + text
        else:
            items.append({"role": role, "ts": ms, "text": text if max_chars is None else text[:max_chars]})
    return page_of(items, before, limit, terms)


def search_file(path, words):
    """Snippet of the first hit if the session's messages contain every term in `words`, else None."""
    try:
        items = read_transcript(path, limit=10**9, max_chars=None)["items"]
    except Exception:  # one file that cannot be read never costs the search
        return None
    return search_items(items, words, "Codex")


def search_all(rows_by_id, words, pool=None):
    """{session id: snippet} for Codex rows whose messages contain every term in `words`. Every file is parsed whole:
    `pool`, an optional concurrent.futures executor, spreads them over processes."""
    if not words or not rows_by_id:
        return {}
    paths, results = [r["path"] for r in rows_by_id.values()], None
    if pool is not None:
        try:
            results = list(pool.map(search_file, paths, [words] * len(paths), chunksize=2))
        except Exception:  # a broken pool must not cost the user the search
            results = None
    if results is None:
        results = [search_file(p, words) for p in paths]
    return {sid: snippet for sid, snippet in zip(rows_by_id, results) if snippet is not None}
