"""Index of Claude Code, Codex and Antigravity sessions across every app, account and folder.

All apps (Desktop, VS Code, console, JetBrains terminal) write transcripts to
~/.claude/projects/<slug>/<session-id>.jsonl. This module reads them once, keeps a cache keyed by
file size + mtime, and derives for each session: launching app, account, title, folder, models,
token counts, and whether Claude Desktop lists it.

Used by server.py. Standard library only.
"""
import collections
import concurrent.futures
import datetime
import functools
import glob
import html as _html
import json
import os
import re

from . import antigravity, codex, i18n
from .claude_sessions import as_dict, clean_text, text_blocks, user_text
from .goals.store import _write_bytes

HOME = os.path.expanduser("~")
PROJECTS = os.path.join(HOME, ".claude", "projects")
CACHE = os.path.join(HOME, ".claude", "cache", "session_index.json")
CLAUDE_JSON = os.path.join(HOME, ".claude.json")

CACHE_VERSION = 7# bump when scan_session starts returning something different
MAX_TEXT = 400  # chars kept per user message (for search)
MAX_TEXTS_TOTAL = 40000  # chars kept per session
# request-log lines (about a fifth of a transcript's bytes) carry nothing we show
SKIP_PREFIX = '{"type":"api-request'
SKIP_BYTES = SKIP_PREFIX.encode()
SNIPPET = 160  # chars of context shown for a full-text hit
EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
UUID_RX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
APP_NAMES = {"claude-desktop": "Desktop", "claude-vscode": "VS Code", "cli": "Console", "sdk-cli": "SDK", "t3-code": "T3 · Claude"}
IDE_ATTACHMENTS = ("opened_file_in_ide", "selected_lines_in_ide")
UNKNOWN = "unknown"
OTHER_SOURCES = {"antigravity": "Antigravity", "codex": "Codex"}  # programs other than Claude Code: source -> name


class AdoptError(i18n.TextError):
    """Why a session cannot be listed in Desktop."""


def _ts_ms(value):
    try:
        return int(datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, AttributeError, TypeError):
        return None


def _add(lst, value):
    if value and value not in lst:
        lst.append(value)


def scan_session(path):
    """One pass over a transcript; returns a JSON-serialisable dict of raw facts."""
    entrypoints, cred_orgs, prs, texts = [], [], [], []
    owner = bridge = None
    custom_title = ai_title = summary = first = None
    cwd = last_cwd = relocated = branch = email = ide = None
    cwds = []  # every folder, in order of first appearance: a privacy rule must see the ones in the middle too
    has_ide = False
    first_ts = last_ts = None
    version = permission = cost = continued_in = None
    models = collections.Counter()
    out_by_msg = {}  # one API message is written as several lines sharing id and usage
    kinds_by_msg = {}  # same keying: id -> (model, {kind: tokens}); the last line of an id wins
    ctx_tokens = 0
    ctx_kinds = None
    n_user = n_assistant = text_chars = 0

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith(SKIP_PREFIX):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            _add(entrypoints, d.get("entrypoint"))
            ts = d.get("timestamp")
            if isinstance(ts, str):
                first_ts = ts if first_ts is None or ts < first_ts else first_ts
                last_ts = ts if last_ts is None or ts > last_ts else last_ts
            if d.get("cwd") and isinstance(d["cwd"], str):
                cwd = cwd or d["cwd"]
                last_cwd = d["cwd"]
                _add(cwds, last_cwd)
            if d.get("gitBranch") and isinstance(d["gitBranch"], str):
                branch = d["gitBranch"]
            if d.get("version"):
                version = d["version"]

            if t == "user":
                if d.get("isSidechain"):
                    continue
                txt = user_text(d)
                if txt:
                    n_user += 1
                    first = first or txt[:MAX_TEXT]
                    if text_chars < MAX_TEXTS_TOTAL:
                        texts.append(txt[:MAX_TEXT])
                        text_chars += min(len(txt), MAX_TEXT)
            elif t == "assistant":
                if d.get("isSidechain"):
                    continue
                msg = as_dict(d.get("message"))
                model = msg.get("model")
                usage = as_dict(msg.get("usage"))
                mid = msg.get("id") or d.get("uuid")
                if mid not in out_by_msg:
                    n_assistant += 1
                    if model and model != "<synthetic>":
                        models[model] += 1
                if usage:
                    out = usage.get("output_tokens") or 0
                    out_by_msg[mid] = out
                    kinds_by_msg[mid] = (model or "?", {
                        "in": usage.get("input_tokens") or 0,
                        "cache_read": usage.get("cache_read_input_tokens") or 0,
                        "cache_write": usage.get("cache_creation_input_tokens") or 0,
                        "out": out})
                    total = (
                        (usage.get("input_tokens") or 0)
                        + (usage.get("cache_read_input_tokens") or 0)
                        + (usage.get("cache_creation_input_tokens") or 0)
                        + out
                    )
                    if total:
                        ctx_tokens = total
                        ctx_kinds = {"in": usage.get("input_tokens") or 0,
                                     "cache_read": usage.get("cache_read_input_tokens") or 0,
                                     "cache_write": usage.get("cache_creation_input_tokens") or 0,
                                     "out": out}
                else:
                    out_by_msg.setdefault(mid, 0)
            elif t == "attachment":
                a = as_dict(d.get("attachment"))
                at = a.get("type")
                if at == "credential_org":
                    _add(cred_orgs, a.get("organizationUuid"))
                elif at == "session_context":
                    m = EMAIL_RX.search(str(as_dict(a.get("context")).get("userEmail") or ""))
                    if m:
                        email = m.group(0).rstrip(".")
                elif at in IDE_ATTACHMENTS:
                    has_ide = True
                if a.get("ideName"):
                    ide = a["ideName"]
            elif t == "session-owner":
                owner = {"account": d.get("accountUuid"), "org": d.get("organizationUuid")}
            elif t == "bridge-session":
                if d.get("ownerAccountUuid"):
                    bridge = {"account": d["ownerAccountUuid"], "org": d.get("ownerOrganizationUuid")}
            elif t == "custom-title":
                custom_title = d.get("customTitle") or custom_title
            elif t == "ai-title":
                ai_title = d.get("aiTitle") or ai_title
            elif t == "summary":
                summary = d.get("summary") or summary
            elif t == "relocated":
                if isinstance(d.get("relocatedCwd"), str):
                    relocated = d["relocatedCwd"] or relocated
                    _add(cwds, d["relocatedCwd"])
            elif t == "pr-link":
                _add(prs, d.get("prUrl"))
            elif t == "cost-state":
                cost = d.get("totalCostUSD")
            elif t == "permission-mode":
                permission = d.get("permissionMode") or permission
            elif t == "continued-in":
                continued_in = d.get("continuedInSessionId") or continued_in

    tok = dict.fromkeys(("in", "cache_read", "cache_write", "out"), 0)
    tok_by_model = {}
    for model, kinds in kinds_by_msg.values():
        per = tok_by_model.setdefault(model, dict.fromkeys(tok, 0))
        for k, v in kinds.items():
            tok[k] += v
            per[k] += v

    return {
        "id": os.path.basename(path)[:-6],
        "entrypoints": entrypoints,
        "owner": owner,
        "bridge": bridge,
        "cred_orgs": cred_orgs,
        "email": email,
        "ide": ide,
        "has_ide": has_ide,
        "custom_title": custom_title,
        "ai_title": ai_title,
        "summary": summary,
        "first": first,
        "cwd": cwd,
        "last_cwd": last_cwd,
        "relocated": relocated,
        "cwds": cwds,
        "branch": branch,
        "first_ms": _ts_ms(first_ts),
        "last_ms": _ts_ms(last_ts),
        "models": models.most_common(),
        "n_user": n_user,
        "n_assistant": n_assistant,
        "ctx_tokens": ctx_tokens,
        "out_tokens": sum(out_by_msg.values()),
        "ctx_kinds": ctx_kinds,
        "tok": tok,
        "tok_by_model": tok_by_model,
        "cost": cost,
        "prs": prs,
        "version": version,
        "permission": permission,
        "continued_in": continued_in,
        "texts": texts,
    }


# ---------------------------------------------------------------- cache


def _read_cache(cache_path):
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        return {}
    return cache.get("files", {}) if cache.get("version") == CACHE_VERSION else {}


def _write_cache(cache_path, files):
    """Save the scan cache. It only saves time, so failing (busy, disk full, a lone surrogate in a text) is not an
    error: the list is already built."""
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        data = json.dumps({"version": CACHE_VERSION, "files": files}, ensure_ascii=False)
        _write_bytes(cache_path, data.encode("utf-8"))
    except (OSError, ValueError):
        pass


def _scan_or_skip(scan, path):
    """None for a file that cannot be read (busy, no access, gone since it was found) or that the scanner fails on:
    one transcript never costs the whole list."""
    try:
        return scan(path)
    except Exception:
        return None


def _scan_many(paths, scan, parallel):
    scan = functools.partial(_scan_or_skip, scan)
    if parallel and len(paths) > 8:
        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
                return list(pool.map(scan, paths, chunksize=4))
        except Exception:  # a broken pool must not cost the user the listing
            pass
    return [scan(p) for p in paths]


def load_index(projects=PROJECTS, cache_path=CACHE, scan=scan_session, parallel=True):
    """Return (sessions, number of files re-read). Only files whose size or mtime changed are re-read."""
    cached = _read_cache(cache_path)
    files, todo = {}, []
    for path in glob.glob(os.path.join(projects, "*", "*.jsonl")):
        try:
            st = os.stat(path)
        except OSError:
            continue
        key = [st.st_size, st.st_mtime_ns]
        hit = cached.get(path)
        if hit and hit.get("key") == key:
            files[path] = hit
        else:
            todo.append((path, key))
    for (path, key), data in zip(todo, _scan_many([p for p, _ in todo], scan, parallel)):
        if data is not None:  # a failure is not cached: the next run reads the file again
            files[path] = {"key": key, "data": data}
    if todo or set(files) != set(cached):
        _write_cache(cache_path, files)

    sessions = []
    for path, entry in files.items():
        s = dict(entry["data"])
        s["source"] = "claude"
        s["path"] = path
        s["size"] = entry["key"][0]
        s["mtime_ms"] = entry["key"][1] // 1_000_000
        sub = os.path.join(path[:-6], "subagents")
        s["subagents"] = len(glob.glob(os.path.join(sub, "*.jsonl"))) if os.path.isdir(sub) else 0
        sessions.append(s)
    newest = {}  # one id in two project folders (a moved or copied transcript): the fresher copy is the session
    for s in sorted(sessions, key=lambda s: s["mtime_ms"]):
        newest[s["id"]] = s
    return list(newest.values()), len(todo)


def load_all_sessions(projects=PROJECTS, cache_path=CACHE, ag_roots=None, ag_cache_path=None, parallel=True,
                      codex_homes=None, codex_cache_path=None):
    """Load Claude Code, Antigravity and Codex sessions together; returns (sessions, total_scanned)."""
    claude_rows, scanned_c = load_index(projects=projects, cache_path=cache_path, parallel=parallel)
    ag_rows, scanned_a = antigravity.load_index(roots=ag_roots, cache_path=ag_cache_path)
    codex_rows, scanned_x = codex.load_index(homes=codex_homes, cache_path=codex_cache_path)
    by_id = {s["id"]: s for s in claude_rows}
    for s in ag_rows + codex_rows:
        if s["id"] not in by_id:
            by_id[s["id"]] = s
    return list(by_id.values()), scanned_c + scanned_a + scanned_x


# ---------------------------------------------------------------- derived facts


def app_of(s):
    """Where the session was started."""
    eps = s.get("entrypoints") or []
    if not eps:
        return UNKNOWN
    if eps[0] == "cli":
        if s.get("ide"):
            return f"{s['ide']} (console)"
        if s.get("has_ide"):
            return "IDE (console)"
    return APP_NAMES.get(eps[0], eps[0])


def account_of(s):
    """(org, account, evidence) by descending reliability; all None when the transcript says nothing."""
    if s.get("owner"):
        return s["owner"].get("org"), s["owner"].get("account"), "session-owner"
    if s.get("bridge"):
        return s["bridge"].get("org"), s["bridge"].get("account"), "bridge-session"
    if s.get("cred_orgs"):
        return s["cred_orgs"][-1], None, "credential_org"
    return None, None, None


def providers_of(s):
    """Non-Claude model families the session ran on, e.g. ['deepseek']."""
    return sorted({m.split("-")[0] for m, _ in s.get("models") or []} - {"claude"})


def account_key_of(s):
    """Stable key for filtering: 'token:<family>' for sessions wholly on another provider, else org uuid."""
    models = s.get("models") or []
    others = providers_of(s)
    if models and others and all(not m.startswith("claude") for m, _ in models):
        return "token:" + others[0]
    org, _, _ = account_of(s)
    return org or "unknown"


def title_of(s, desktop_title=None):
    for src, value in (
        ("custom", s.get("custom_title")),
        ("ai", s.get("ai_title")),
        ("desktop", desktop_title),
        ("summary", s.get("summary")),
    ):
        if value:
            return value, src
    if s.get("first"):
        return s["first"], "first"
    return "", "none"


def build_labels(sessions, cli=None):
    """org uuid -> human label (the e-mail seen in that org's sessions)."""
    emails = collections.defaultdict(collections.Counter)
    for s in sessions:
        org, _, _ = account_of(s)
        if org and s.get("email"):
            emails[org][s["email"]] += 1
    labels = {org: c.most_common(1)[0][0] for org, c in emails.items()}
    if cli and cli.get("org") and cli["org"] not in labels:
        labels[cli["org"]] = cli.get("email") or cli.get("org_name") or cli["org"][:8]
    return labels


def account_label(key, labels):
    if key == "unknown":
        return UNKNOWN
    if key.startswith("token:"):
        return f"{key[6:]} (token)"
    return labels.get(key) or key[:8]


def describe(s, records=(), desktop=None, labels=None):
    """Public row for the page: raw facts plus derived fields, without the search texts."""
    labels = labels or {}
    source = s.get("source") or "claude"
    if source in OTHER_SOURCES:
        title, title_src = title_of(s)
        email, name = s.get("email"), OTHER_SOURCES[source]
        whose = email or (s.get("codex_account") or "")[:8]  # a Codex session of an account not signed in now
        row = {k: v for k, v in s.items() if k != "texts"}
        row.update(
            source=source,
            app=app_of(s),
            apps=list(s.get("entrypoints") or []),
            org=None,
            account=s.get("codex_account"),
            account_src=s.get("account_src"),
            account_key=f"{source}:{whose.lower()}" if whose else source,
            account_label=email or f"{name} {whose}".strip(),
            providers=[source],
            title=title,
            title_src=title_src,
            last_ms=s.get("last_ms") or s.get("mtime_ms"),
            desktop=[],
            desktop_elsewhere=[],
            desktop_state="na",
        )
        if source == "antigravity":
            row["ag_surface"] = s.get("ag_surface") or "app"
        return row
    org, account, evidence = account_of(s)
    key = account_key_of(s)
    here = [r for r in records if desktop and (r["account"], r["org"]) == tuple(desktop)]
    if any(not r["archived"] for r in here):
        state = "here"
    elif here:
        state = "archived"
    else:
        state = "other" if records else "none"
    desktop_title = next((r["title"] for r in list(here) + list(records) if r.get("title")), None)
    title, title_src = title_of(s, desktop_title)
    desk = [dict(r, label=account_label(r["org"], labels)) for r in records]
    # a copy listed in an account other than the one the session ran under: the session was moved there
    elsewhere = [r["label"] for r in desk if org and r["org"] != org]
    row = {k: v for k, v in s.items() if k != "texts"}
    row.update(
        source="claude",
        app=app_of(s),
        apps=[APP_NAMES.get(e, e) for e in s.get("entrypoints") or []],
        org=org,
        account=account,
        account_src=evidence,
        account_key=key,
        account_label=account_label(key, labels),
        providers=providers_of(s),
        title=title,
        title_src=title_src,
        last_ms=s.get("last_ms") or s.get("mtime_ms"),
        desktop=desk,
        desktop_elsewhere=elsewhere,
        desktop_state=state,
    )
    return row


# ---------------------------------------------------------------- Claude Desktop list records


def _mtime(path):
    """0 for a file or folder that is gone by now: Desktop rewrites its records while we look at them."""
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def desktop_root(local_appdata=None):
    base = local_appdata or os.environ.get("LOCALAPPDATA", "")
    hits = glob.glob(os.path.join(base, "Claude-Data", "claude_*", "claude-code-sessions"))
    return max(hits, key=_mtime) if hits else None


def desktop_records(root):
    """cliSessionId -> list of Desktop list records (one per account folder that has it)."""
    by_sid = {}
    for path in glob.glob(os.path.join(root, "*", "*", "local_*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                r = json.load(f)
        except (OSError, ValueError):
            continue
        sid = r.get("cliSessionId")
        if not sid:
            continue
        org_dir = os.path.dirname(path)
        by_sid.setdefault(sid, []).append(
            {
                "path": path,
                "org": os.path.basename(org_dir),
                "account": os.path.basename(os.path.dirname(org_dir)),
                "title": r.get("title"),
                "archived": bool(r.get("isArchived")),
                "adopted": bool(r.get("adoptedFromOtherSurface")),
            }
        )
    return by_sid


def desktop_current(root):
    """(account, org) Claude Desktop is logged into, or None."""
    try:
        with open(os.path.join(os.path.dirname(root), "config.json"), encoding="utf-8") as f:
            account = json.load(f).get("lastKnownAccountUuid")
    except (OSError, ValueError):
        return None
    if not account:
        return None
    best = _own_org(root, account)
    return (account, best[1]) if best else None


def _own_org(root, account):
    """(newest record mtime, org folder) of the account's org folder with the newest record, or None."""
    best = None
    for org_dir in glob.glob(os.path.join(root, account, "*")):
        if not os.path.isdir(org_dir):
            continue
        newest = max((_mtime(p) for p in glob.glob(os.path.join(org_dir, "local_*.json"))), default=0)
        if best is None or newest > best[0]:
            best = (newest, os.path.basename(org_dir))
    return best


def desktop_accounts(root):
    """(account, org) of every account that has Desktop list records, each with its own org folder
    (the one with the newest record; empty cross folders are leftovers)."""
    out = []
    for acc_dir in sorted(glob.glob(os.path.join(root, "*"))):
        best = _own_org(root, os.path.basename(acc_dir)) if os.path.isdir(acc_dir) else None
        if best and best[0]:
            out.append((os.path.basename(acc_dir), best[1]))
    return out


def cli_current(claude_json=CLAUDE_JSON):
    """Account the console `claude` is logged into (only ids and e-mail are taken from the file)."""
    try:
        with open(claude_json, encoding="utf-8") as f:
            oa = json.load(f).get("oauthAccount") or {}
    except (OSError, ValueError):
        return None
    if not oa.get("organizationUuid"):
        return None
    return {
        "account": oa.get("accountUuid"),
        "org": oa["organizationUuid"],
        "email": oa.get("emailAddress"),
        "org_name": oa.get("organizationName"),
    }


def adopt_into_desktop(row, root, desktop, now_ms):
    """Make Desktop list the session: copy an existing record from another account, or write a new
    one shaped like the records Desktop itself creates for CLI transcripts. Never overwrites."""
    if row.get("source", "claude") != "claude":
        raise AdoptError("not a Claude Code session")
    if not root or not desktop:
        raise AdoptError("Claude Desktop records folder or the account not found")
    if not UUID_RX.match(row["id"]):
        raise AdoptError("invalid session id")
    target_dir = os.path.join(root, desktop[0], desktop[1])
    if not os.path.isdir(target_dir):
        raise AdoptError("no Desktop account folder: {0}", target_dir)
    records = row.get("desktop") or []
    if any((r["account"], r["org"]) == tuple(desktop) for r in records):
        raise AdoptError("this session already has a record in this Desktop account")

    if records:
        # prefer a record that is not archived; the copy is never archived either way, otherwise
        # Desktop files it in the archive and the person sees nothing new in the list
        src = min(records, key=lambda r: r["archived"])["path"]
        target = os.path.join(target_dir, os.path.basename(src))
        if os.path.exists(target):
            raise AdoptError("file already exists: {0}", target)
        with open(src, encoding="utf-8") as f:
            record = json.load(f)
        record["isArchived"] = False
        with open(target, "x", encoding="utf-8", newline="\n") as f:  # "x": fail rather than overwrite
            json.dump(record, f, ensure_ascii=False)
        return target, "copied"

    target = os.path.join(target_dir, f"local_{row['id']}.json")
    cwd = row.get("last_cwd") or row.get("cwd")
    if not cwd:
        raise AdoptError("the transcript has no working folder")
    record = {
        "sessionId": f"local_{row['id']}",
        "cliSessionId": row["id"],
        "cwd": cwd,
        "originCwd": row.get("cwd") or cwd,
        "createdAt": row.get("first_ms") or now_ms,
        "lastActivityAt": row.get("last_ms") or now_ms,
        "isArchived": False,
        "permissionMode": "default",
        "interruptedAwaitingPerson": None,
        "indexedAt": now_ms,
        "steeredByRemoteClient": None,
        "alwaysAllowedReasons": [],
        "sessionPermissionUpdates": [],
        "adoptedFromOtherSurface": True,
        "fromCliTranscript": True,
    }
    if row.get("models"):
        record["model"] = row["models"][0][0]
    if row.get("title"):
        record["title"] = row["title"][:120]
    with open(target, "x", encoding="utf-8", newline="\n") as f:  # "x": fail rather than overwrite
        json.dump(record, f, ensure_ascii=False)
    return target, "created"


# ---------------------------------------------------------------- full-text search (grep-like, no cache)


_TERM = re.compile(r'"([^"]+)"|([^\s"]+)')


def norm_text(s):
    """One spelling for matching: curly apostrophes straight, every run of whitespace (a line break too) one space."""
    return " ".join(s.replace("’", "'").replace("‘", "'").split())


def parse_query(q):
    """Search terms of a query, lowercased: a "quoted part" is one phrase, every other word is a term of its own.
    A session matches when each term occurs in it (a phrase only with its words together, in this order)."""
    return [t for t in (norm_text(a or b).lower() for a, b in _TERM.findall(q)) if t]


_APOS = ("'", "’", "‘")


def _pieces(term):
    """Bytes a file must contain for `term` to be in it: its words, split at spaces only (a word keeps its
    apostrophe: `user's` is rarer in a transcript than `user`, which is on every line). A word with many
    apostrophes is split at them, since each one multiplies the spellings to look for. Too short pieces are left out
    unless nothing else is left."""
    parts = []
    for p in term.split():
        parts += p.split("'") if p.count("'") > 2 else [p]
    parts = [p for p in parts if p]
    long = [p for p in parts if len(p) >= 3]
    return long or sorted(parts, key=len, reverse=True)[:1]


def _needles(word):
    """Byte variants of a lowercased word to look for in ASCII-lowercased file bytes.

    ASCII letters are matched case-insensitively (the bytes are lowercased); for other alphabets the
    variants cover lower, UPPER and Capitalized spellings. The word is JSON-escaped as in the file. An apostrophe
    is looked for in each of its spellings (straight, right and left curly)."""
    out = set()
    for variant in (word, word.upper(), word.capitalize()):
        spellings = [""]
        for k, part in enumerate(variant.split("'")):
            spellings = [x + (a if k else "") + part for x in spellings for a in (_APOS if k else ("",))]
        for sp in spellings:
            escaped = json.dumps(sp, ensure_ascii=False)[1:-1]
            out.add(escaped.encode("utf-8").lower())
    return out


def message_texts(d):
    """Text the person or Claude wrote in one transcript line: no tool output, no injected reminders."""
    kind = d.get("type")
    if kind not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
        return []
    out = []
    for txt in text_blocks(as_dict(d.get("message")).get("content")):
        txt = txt.strip()
        if kind == "user" and not d.get("isCompactSummary"):
            txt = clean_text(txt)
        if txt:
            out.append(txt)
    return out


def _snippet(kind, text, pos, length):
    start = max(0, pos - SNIPPET // 3)
    end = min(len(text), pos + length + SNIPPET * 2 // 3)
    body = " ".join(text[start:end].split())
    return ("You: " if kind == "user" else "Claude: ") + ("…" if start else "") + body + ("…" if end < len(text) else "")


def search_file(path, words):
    """Snippet of the first hit if every word occurs somewhere in the session's messages, else None.

    `words` are lowercased. Step 1 rejects the file on raw bytes; step 2 parses only lines that
    contain a word, so a word seen only in tool output or request logs does not count."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    low = data.lower()  # bytes.lower touches ASCII only
    if not all(any(n in low for n in _needles(p)) for w in words for p in _pieces(w)):
        return None
    # next occurrence of each needle; walk the lines that contain one, in file order. A term is walked by its
    # longest piece only (a phrase's other pieces may be common words that sit on every line).
    walk = [_needles(max(_pieces(w), key=len)) for w in words]
    nxt = {n: low.find(n) for n in set().union(*walk)}
    nxt = {n: pos for n, pos in nxt.items() if pos >= 0}
    missing, snippet = set(words), None
    while nxt:
        pos = min(nxt.values())
        start = low.rfind(b"\n", 0, pos) + 1
        end = low.find(b"\n", pos)
        end = len(low) if end < 0 else end
        for n in [n for n, p in nxt.items() if p < end]:
            p = low.find(n, end)
            if p < 0:
                del nxt[n]
            else:
                nxt[n] = p
        if low.startswith(SKIP_BYTES, start):
            continue
        try:
            d = json.loads(data[start:end])
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        for txt in message_texts(d):
            flat = " ".join(txt.split())  # same positions as the matching copy below: only whitespace is collapsed
            low_txt = flat.replace("’", "'").replace("‘", "'").lower()
            found = [w for w in words if w in low_txt]
            if found:
                missing.difference_update(found)
                if snippet is None:
                    snippet = _snippet(d["type"], flat, low_txt.find(found[0]), len(found[0]))
        if not missing:
            return snippet
    return None


def search_all(paths, query, pool=None):
    """{session id: snippet} for sessions whose messages contain every word of the query.

    `pool` is an optional concurrent.futures executor to spread the files over processes."""
    words = parse_query(query)
    if not words:
        return {}
    items = list(paths.items())
    results = None
    if pool is not None:
        try:
            results = list(pool.map(search_file, [p for _, p in items], [words] * len(items), chunksize=8))
        except Exception:  # a broken pool must not cost the user the search
            results = None
    if results is None:
        results = [search_file(p, words) for _, p in items]
    return {sid: snippet for (sid, _), snippet in zip(items, results) if snippet is not None}


def search_all_sessions(rows_by_id, query, pool=None):
    """Full-text search across Claude Code, Antigravity and Codex sessions."""
    words = parse_query(query)
    if not words:
        return {}
    claude_paths = {sid: r["path"] for sid, r in rows_by_id.items() if r.get("source", "claude") == "claude"}
    ag_rows = {sid: r for sid, r in rows_by_id.items() if r.get("source") == "antigravity"}
    out = search_all(claude_paths, query, pool) if claude_paths else {}
    if ag_rows:
        out.update(antigravity.search_all(ag_rows, words))
    out.update(codex.search_all({sid: r for sid, r in rows_by_id.items() if r.get("source") == "codex"}, words, pool))
    return out


def read_session_transcript(row, before=None, limit=150, max_chars=20000, terms=None):
    """Read a session's transcript using the adapter matching its source."""
    if row.get("source") == "antigravity":
        return antigravity.read_transcript(
            row["path"], session_id=row.get("id"), before=before, limit=limit, max_chars=max_chars, terms=terms
        )
    if row.get("source") == "codex":
        return codex.read_transcript(row["path"], before=before, limit=limit, max_chars=max_chars, terms=terms)
    return read_transcript(row["path"], before=before, limit=limit, max_chars=max_chars, terms=terms)


# ---------------------------------------------------------------- transcript for reading


def _tool_line(block):
    inp = block.get("input") or {}
    for k in ("description", "command", "file_path", "pattern", "query", "prompt", "url", "skill"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return f"{block.get('name')}: {' '.join(v.split())[:160]}"  # one line: a call is one list item in the export
    return str(block.get("name"))


def find_hit(items, terms):
    """Index of the message to show for a search: the one with the most of the `terms` (the earliest on a tie), or
    None. Only what a person or Claude wrote counts, like in the search itself (tool lines never do)."""
    best, best_n = None, 0
    for k, it in enumerate(items):
        if it["role"] == "tool":
            continue
        text = norm_text(it["text"]).lower()
        n = sum(1 for t in terms if t in text)
        if n > best_n:
            best, best_n = k, n
    return best


def read_transcript(path, before=None, limit=150, max_chars=20000, terms=None):
    """Messages of the main thread as [{role, ts, text}], the `limit` items ending at index `before`.

    With `terms` (the first page only) the answer also has `hit`, the index of the message a search found, and the
    page starts early enough to contain it."""
    items = []

    def push(role, ts, text):
        text = text.strip()
        if not text:
            return
        if role == "tool" and items and items[-1]["role"] == "tool":
            items[-1]["text"] += "\n" + text
        else:
            items.append({"role": role, "ts": _ts_ms(ts), "text": text[:max_chars]})

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith(SKIP_PREFIX):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict) or d.get("isSidechain"):
                continue
            t = d.get("type")
            if t not in ("user", "assistant") or d.get("isMeta"):
                continue
            content = as_dict(d.get("message")).get("content")
            ts = d.get("timestamp")
            if t == "user":
                role = "summary" if d.get("isCompactSummary") else "user"
                for txt in text_blocks(content):
                    txt = txt.strip()
                    if role == "user":
                        txt = clean_text(txt)
                    if txt:
                        push(role, ts, txt)
            else:
                for b in content if isinstance(content, list) else []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        push("assistant", ts, str(b.get("text") or ""))
                    elif b.get("type") == "tool_use":
                        push("tool", ts, _tool_line(b))
    end = len(items) if before is None else max(0, min(before, len(items)))
    start = max(0, end - limit)
    hit = None
    if terms and before is None:
        hit = find_hit(items, terms)
        if hit is not None:
            start = min(start, hit)
    out = {"total": len(items), "start": start, "items": items[start:end]}
    if terms and before is None:
        out["hit"] = hit
    if before is None:  # the table of contents covers the whole session, not only the loaded tail
        out["outline"] = [{"i": k, "text": it["text"][:400]} for k, it in enumerate(items) if it["role"] == "user"]
    return out


# ---------------------------------------------------------------- export to markdown

_ROLE_TITLE = {"user": i18n.Text("You"), "assistant": "Claude", "summary": i18n.Text("Compaction summary")}
_HEADER = ((i18n.Text("Session"), "id"), (i18n.Text("Folder"), "cwd"), (i18n.Text("Branch"), "branch"))
_PERIOD = i18n.Text("Period")


def _fmt_ms(ms):
    return datetime.datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M") if ms else ""


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")
_HEADING_LIKE = re.compile(r" {0,3}#")
_SETEXT_LINE = re.compile(r" {0,3}(-+|=+)\s*$")


def _escape_markup(text):
    """Make a message safe to paste under our own `## ` heading: its lines must not read as headings (ATX with up
    to 3 spaces of indent, or setext: text over `---`/`===`) and an unclosed code fence must not swallow the
    messages after it. Lines inside a fenced block stay untouched (a `# comment` in code is not a heading)."""
    out, fence, prev_text = [], None, False
    for ln in text.split("\n"):
        m = _FENCE.match(ln)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = None
            out.append(ln)
            continue
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = m.group(1)
            out.append(ln)
            continue
        if _HEADING_LIKE.match(ln) or (prev_text and _SETEXT_LINE.match(ln)):
            ln = "\\" + ln
        out.append(ln)
        prev_text = bool(ln.strip())
    if fence:
        out.append(fence)
    return "\n".join(out)


def _role_title(role, row):
    if role == "assistant" and row.get("source") in OTHER_SOURCES:
        return OTHER_SOURCES[row["source"]]
    return _ROLE_TITLE[role]


def _export_items(path, row):
    if row.get("source") == "antigravity":
        return antigravity.read_transcript(path, session_id=row.get("id"), limit=10**9, max_chars=None)["items"]
    if row.get("source") == "codex":
        return codex.read_transcript(path, limit=10**9, max_chars=None)["items"]
    return read_transcript(path, limit=10**9, max_chars=None)["items"]


def export_markdown(path, row, lang="en"):
    """The whole main thread of a session as one markdown text: a header, then one section per message.

    Nothing is cut (the page's reader limits a message to 20000 chars, an export must not); consecutive tool calls
    are one bullet list. `lang` (a code of i18n.LANGUAGES) picks the labels; message texts are never translated."""
    items = _export_items(path, row)
    out = [f"# {' '.join(str(row.get('title') or row['id']).split())}", ""]
    for label, key in _HEADER:
        if row.get(key):
            out.append(f"- {i18n.tr(label, lang)}: `{row[key]}`")
    if row.get("first_ms"):
        out.append(f"- {i18n.tr(_PERIOD, lang)}: {_fmt_ms(row['first_ms'])} — {_fmt_ms(row.get('last_ms'))}")
    for it in items:
        when = _fmt_ms(it["ts"])
        if it["role"] == "tool":
            out += ["", "".join(f"- {ln}\n" for ln in it["text"].split("\n")).rstrip("\n")]
            continue
        out += ["", f"## {i18n.tr(_role_title(it['role'], row), lang)}" + (f" · {when}" if when else ""), "", _escape_markup(it["text"])]
    return "\n".join(out) + "\n"


def _split_fences(text):
    """[(is_code, text)]: fenced blocks (same fence rules as `_escape_markup`) apart from the text around them.
    A block still open at the end of the message ends there."""
    parts, cur, fence = [], [], None
    for ln in text.split("\n"):
        m = _FENCE.match(ln)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                parts.append((True, "\n".join(cur)))
                cur, fence = [], None
            else:
                cur.append(ln)
        elif m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            if cur:
                parts.append((False, "\n".join(cur)))
            cur, fence = [], m.group(1)
        else:
            cur.append(ln)
    if cur:  # a block still open here ends with the message; an empty one is dropped
        parts.append((bool(fence), "\n".join(cur)))
    return [(code, t) for code, t in parts if code or t.strip()]


_PRINT_LABEL = i18n.Text("Print / Save as PDF")
_HTML_CSS = """
:root { color-scheme: light; }
body { margin: 0; background: #fff; color: #1a1a1a; font: 15px/1.5 system-ui, "Segoe UI", sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 1.5em; margin: 0 0 8px; overflow-wrap: anywhere; }
h2 { font-size: 1em; margin: 0 0 6px; color: #555; }
h2 time { font-weight: normal; margin-left: 8px; font-size: .9em; }
.meta { color: #555; padding-left: 20px; overflow-wrap: anywhere; }
.msg { margin: 18px 0; padding: 10px 14px; border-left: 4px solid #ccc; }
.msg.user { border-color: #3b7ddd; background: #f3f7fd; }
.msg.summary { border-color: #b58900; background: #fbf6e6; }
.t { white-space: pre-wrap; overflow-wrap: anywhere; }
.tools { margin: 8px 0; padding-left: 22px; color: #555; font: 13px/1.4 ui-monospace, Consolas, monospace; overflow-wrap: anywhere; }
pre { background: #f4f4f4; border: 1px solid #ddd; border-radius: 4px; padding: 8px 10px; margin: 8px 0; white-space: pre-wrap; overflow-wrap: anywhere; break-inside: avoid; }
code { font: 13px/1.4 ui-monospace, Consolas, monospace; }
button { font: inherit; padding: 6px 12px; margin-bottom: 12px; cursor: pointer; }
@media print {
  .noprint { display: none; }
  body { font-size: 11pt; }
  main { max-width: none; padding: 0; }
  .msg { break-inside: auto; }
  h2 { break-after: avoid; }
  pre { break-inside: avoid; }
}
"""


def export_html(path, row, lang="en"):
    """The same export as one self-contained HTML page for printing (Ctrl+P, "Save as PDF").

    No markdown is interpreted: message text is escaped and shown as written, only fenced blocks become `<pre>`.
    Nothing is loaded from outside; the only script is the print button's `onclick`."""
    esc = _html.escape
    items = _export_items(path, row)
    title = " ".join(str(row.get("title") or row["id"]).split())
    lang = lang if lang in i18n.CODES else "en"
    out = [f'<!doctype html>\n<html lang="{lang}" dir="{"rtl" if lang in i18n.RTL else "ltr"}"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           f"<title>{esc(title)}</title><style>{_HTML_CSS}</style></head><body><main>",
           f'<button class="noprint" onclick="window.print()">{i18n.tr(_PRINT_LABEL, lang)}</button>',
           f"<h1>{esc(title)}</h1><ul class=\"meta\">"]
    for label, key in _HEADER:
        if row.get(key):
            out.append(f"<li>{i18n.tr(label, lang)}: <code>{esc(str(row[key]))}</code></li>")
    if row.get("first_ms"):
        out.append(f"<li>{i18n.tr(_PERIOD, lang)}: {_fmt_ms(row['first_ms'])} — {_fmt_ms(row.get('last_ms'))}</li>")
    out.append("</ul>")
    for it in items:
        if it["role"] == "tool":
            out.append('<ul class="tools">' + "".join(f"<li>{esc(ln)}</li>" for ln in it["text"].split("\n")) + "</ul>")
            continue
        when = _fmt_ms(it["ts"])
        out.append(f'<section class="msg {it["role"]}"><h2>{i18n.tr(_role_title(it["role"], row), lang)}'
                   + (f"<time>{when}</time>" if when else "") + "</h2>")
        for code, text in _split_fences(it["text"]):
            out.append(f"<pre><code>{esc(text, quote=False)}</code></pre>" if code
                       else f'<div class="t">{esc(text, quote=False)}</div>')
        out.append("</section>")
    out.append("</main></body></html>\n")
    return "".join(out)


def export_filename(row, ext="md"):
    """`<title> (<id>).<ext>` with the characters Windows forbids in file names turned into spaces."""
    title = " ".join(re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(row.get("title") or "")).split())[:80].strip(" .")
    return f"{title} ({row['id']}).{ext}" if title else f"{row['id']}.{ext}"
