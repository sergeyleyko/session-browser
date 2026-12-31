"""Index, transcript reader, and search for Antigravity (App, CLI, IDE) and T3 Code Antigravity sessions.

Antigravity stores metadata and an FTS index in `<root>/conversation_summaries.db` and per-session logs in
`<root>/brain/<id>/.system_generated/logs/transcript_full.jsonl` (falling back to `transcript.jsonl`). T3 Code keeps
its own Antigravity root under `~/.t3/userdata/providers/antigravity/*/antigravity-acp`, whose summaries DB can mirror
App sessions whose real files live in `~/.gemini/antigravity`. Deduplication prefers the root holding the session's
actual transcript / conversation file, then non-T3 roots. Standard library only; SQLite is always opened read-only.
"""
import collections
import datetime
import glob
import json
import os
import re
import sqlite3
import urllib.parse
from pathlib import Path

from .goals.store import _write_bytes

HOME = os.path.expanduser("~")
CACHE = os.path.join(HOME, ".claude", "cache", "antigravity_index.json")
CACHE_VERSION = 1
MAX_TEXT = 400
MAX_TEXTS_TOTAL = 40000
SNIPPET = 160

UUID_RX = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
EMAIL_RX = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")
TS_RX = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$"
)
USER_REQ_RX = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.S)
META_BLOCK_RX = re.compile(
    r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|EPHEMERAL_MESSAGE|SYSTEM_MESSAGE)>.*?</\1>",
    re.S,
)


def _to_int(value):
    try:
        return int(value or 0)
    except (ValueError, TypeError):
        return 0
TOOL_ARG_KEYS = (
    "Path", "AbsolutePath", "CommandLine", "TargetFile", "Query", "SearchPath", "Url",
    "query", "url", "path", "command", "focus", "Prompt", "description", "toolSummary",
)


def uri_to_path(uri):
    """Convert a file:// URI (including percent-encoded Windows drive letters) to a local path, or None."""
    if not isinstance(uri, str) or not uri.lower().startswith("file://"):
        return None
    parsed = urllib.parse.urlparse(uri)
    raw = urllib.parse.unquote(parsed.path or "")
    if not raw:
        return None
    # file:///d%3A/dev/repo -> /D:/dev/repo -> D:\dev\repo
    if len(raw) >= 3 and raw[0] == "/" and raw[1].isalpha() and raw[2] == ":":
        rest = raw[3:] or "/"
        return (raw[1].upper() + ":" + rest).replace("/", "\\")
    if parsed.netloc:
        return ("\\\\" + parsed.netloc + raw).replace("/", "\\")
    return raw


def parse_ts_ms(value):
    """Parse ISO/Go timestamps (including 7-digit fractional seconds) to epoch ms; year 0001 -> None."""
    if not isinstance(value, str) or not value:
        return None
    m = TS_RX.match(value.strip())
    if not m:
        return None
    year = int(m.group(1))
    if year < 1970:
        return None
    frac = (m.group(7) or "")[:6].ljust(6, "0")
    tz_raw = m.group(8) or "+00:00"
    if tz_raw == "Z":
        tz_raw = "+00:00"
    elif ":" not in tz_raw:
        tz_raw = tz_raw[:3] + ":" + tz_raw[3:]
    iso = f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:{m.group(6)}.{frac}{tz_raw}"
    try:
        return int(datetime.datetime.fromisoformat(iso).timestamp() * 1000)
    except (ValueError, OSError):
        return None


def clean_user_text(text):
    """Extract the person's text from an Antigravity USER_INPUT content string."""
    if not isinstance(text, str):
        return ""
    req = USER_REQ_RX.findall(text)
    if req:
        return "\n\n".join(r.strip() for r in req if r.strip())
    cleaned = META_BLOCK_RX.sub("", text).strip()
    return cleaned


def _unwrap_arg(val):
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                decoded = json.loads(s)
                if isinstance(decoded, str):
                    return decoded
            except ValueError:
                pass
        return s
    return str(val) if val is not None else ""


def tool_line(call):
    """One-line description of an Antigravity tool call dict."""
    if not isinstance(call, dict):
        return str(call)
    name = str(call.get("name") or "tool")
    args = call.get("args") or {}
    if isinstance(args, dict):
        for k in TOOL_ARG_KEYS:
            if k in args and args[k] is not None:
                v = " ".join(_unwrap_arg(args[k]).split())[:160]
                if v:
                    return f"{name}: {v}"
    return name


def _open_ro(path):
    return sqlite3.connect(Path(os.path.abspath(path)).as_uri() + "?mode=ro", uri=True, timeout=2)


def _norm_text(s):
    return " ".join(str(s or "").replace("’", "'").replace("‘", "'").split())


def _find_hit(items, terms):
    best, best_n = None, 0
    for k, it in enumerate(items):
        if it["role"] == "tool":
            continue
        text = _norm_text(it["text"]).lower()
        n = sum(1 for t in terms if t in text)
        if n > best_n:
            best, best_n = k, n
    return best


def app_account_email(appdata=None):
    """Last logged-in email from Antigravity App's app_storage.json, or None when missing/unreadable."""
    candidates = []
    if appdata:
        candidates.append(os.path.join(appdata, "Antigravity", "app_storage.json"))
    elif os.name == "nt":
        base = os.environ.get("APPDATA", "")
        if base:
            candidates.append(os.path.join(base, "Antigravity", "app_storage.json"))
    else:
        home = os.path.expanduser("~")
        candidates.append(os.path.join(home, "Library", "Application Support", "Antigravity", "app_storage.json"))
        candidates.append(os.path.join(home, ".config", "Antigravity", "app_storage.json"))
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        raw = data.get("agy.onboarding.lastLoginUsername")
        if isinstance(raw, str):
            email = raw.strip()
            if EMAIL_RX.match(email):
                return email
    return None


def default_roots(home=None, t3_home=None):
    """Return [(app_label, surface, path), ...] for every existing Antigravity root on this machine.

    Follows ccusage's discovery map (USERPROFILE on Windows, ANTIGRAVITY_DATA_DIR override, T3CODE_HOME / T3_HOME)."""
    override = os.environ.get("ANTIGRAVITY_DATA_DIR", "").strip()
    if override:
        out, seen = [], set()
        for raw in override.split(","):
            p = raw.strip()
            if not p or not os.path.isdir(p):
                continue
            rp = os.path.realpath(p)
            key = os.path.normcase(rp)
            if key not in seen:
                seen.add(key)
                surf = "t3" if "antigravity-acp" in rp.lower() and ".t3" in rp.lower() else (
                    "cli" if rp.lower().endswith("antigravity-cli") else (
                        "ide" if rp.lower().endswith("antigravity-ide") else "app"
                    )
                )
                label = {"t3": "T3 · Antigravity", "cli": "Antigravity CLI", "ide": "Antigravity IDE"}.get(surf, "Antigravity App")
                out.append((label, surf, rp))
        return out

    # Node / T3 Code / Orca resolve `~` from USERPROFILE on Windows (ignoring MSYS HOME)
    base = home or (os.environ.get("USERPROFILE") if os.name == "nt" else None) or os.path.expanduser("~")
    t3h = t3_home or os.environ.get("T3CODE_HOME") or os.environ.get("T3_HOME") or os.path.join(base, ".t3")
    candidates = [
        ("Antigravity App", "app", os.path.join(base, ".gemini", "antigravity")),
        ("Antigravity CLI", "cli", os.path.join(base, ".gemini", "antigravity-cli")),
        ("Antigravity IDE", "ide", os.path.join(base, ".gemini", "antigravity-ide")),
        ("Antigravity App", "app", os.path.join(base, ".gemini", "antigravity-acp")),
        ("Antigravity App", "app", os.path.join(base, ".config", "antigravity")),
    ]
    for pattern in (
        os.path.join(t3h, "userdata", "providers", "antigravity", "*", "antigravity-acp"),
        os.path.join(t3h, "dev", "providers", "antigravity", "*", "antigravity-acp"),
    ):
        for sub in sorted(glob.glob(pattern)):
            candidates.append(("T3 · Antigravity", "t3", sub))
    out, seen = [], set()
    for label, surf, path in candidates:
        if not os.path.isdir(path):
            continue
        rp = os.path.realpath(path)
        key = os.path.normcase(rp)
        if key not in seen:
            seen.add(key)
            out.append((label, surf, rp))
    return out


def _transcript_path(root, cid):
    logs = os.path.join(root, "brain", cid, ".system_generated", "logs")
    for name in ("transcript_full.jsonl", "transcript.jsonl"):
        p = os.path.join(logs, name)
        if os.path.isfile(p):
            return p
    return None


def _conv_file(root, cid):
    for ext in (".db", ".pb"):
        p = os.path.join(root, "conversations", cid + ext)
        if os.path.isfile(p):
            return p
    return None


def _read_summaries_db(summary_db):
    """Return list of summary dicts from a conversation_summaries.db (empty list if unreadable)."""
    try:
        db = _open_ro(summary_db)
    except (sqlite3.Error, OSError, ValueError):
        return []
    try:
        rows = db.execute(
            """SELECT conversation_id, title, preview, step_count, last_modified_time,
                      workspace_uris, status, parent_conversation_id, last_user_input_time
               FROM conversation_summaries"""
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()
    out = []
    for cid, title, preview, steps, last_mod, uris_raw, status, parent, last_user in rows:
        if not isinstance(cid, str) or not UUID_RX.match(cid):
            continue
        uris = []
        try:
            parsed = json.loads(uris_raw) if isinstance(uris_raw, str) else []
            if isinstance(parsed, list):
                uris = [u for u in parsed if isinstance(u, str)]
        except ValueError:
            pass
        cwd = next((p for p in (uri_to_path(u) for u in uris) if p), None)
        out.append({
            "id": cid,
            "title": (title or "").strip() or None,
            "preview": (preview or "").strip() or None,
            "step_count": _to_int(steps),
            "last_modified_ms": parse_ts_ms(last_mod),
            "cwd": cwd,
            "status": status or "",
            "parent": (parent or "").strip() or None,
        })
    return out


def discover_sessions(roots=None):
    """Discover and deduplicate top-level Antigravity sessions across `roots`.

    Returns dict `cid -> candidate dict` with summary metadata, transcript path, summary_db path, surface, and
    `subagents` count. Excludes zero-step year-0001 setup probes and child subagent conversations."""
    if roots is None:
        roots = default_roots()
    candidates = {}
    subagent_parents = {}  # child_id -> parent_id

    def _merge_missing(winner, loser):
        for k in ("title", "preview", "cwd", "last_modified_ms", "summary_db"):
            if not winner.get(k) and loser.get(k):
                winner[k] = loser[k]
        if not winner.get("step_count") and loser.get("step_count"):
            winner["step_count"] = loser["step_count"]
        return winner

    def consider(cid, entry):
        rank = (
            1 if entry["transcript"] else 0,
            1 if entry["conv_file"] else 0,
            1 if entry["surface"] != "t3" else 0,
            entry["step_count"],
            entry["last_modified_ms"] or 0,
        )
        cur = candidates.get(cid)
        if cur is None:
            entry["_rank"] = rank
            candidates[cid] = entry
        elif rank > cur["_rank"]:
            entry["_rank"] = rank
            candidates[cid] = _merge_missing(entry, cur)
        else:
            _merge_missing(cur, entry)

    for label, surface, root in roots:
        if not os.path.isdir(root):
            continue
        summary_db = os.path.join(root, "conversation_summaries.db")
        seen_in_root = set()
        if os.path.isfile(summary_db):
            for s in _read_summaries_db(summary_db):
                cid = s["id"]
                seen_in_root.add(cid)
                if s["parent"]:
                    subagent_parents[cid] = s["parent"]
                    continue
                transcript = _transcript_path(root, cid)
                conv_file = _conv_file(root, cid)
                # Skip T3 internal setup probes (0 steps, sentinel date 0001-01-01, no transcript)
                if not transcript and s["step_count"] == 0 and s["last_modified_ms"] is None:
                    continue
                consider(cid, {
                    "id": cid,
                    "label": label,
                    "surface": surface,
                    "root": root,
                    "summary_db": summary_db,
                    "transcript": transcript,
                    "conv_file": conv_file,
                    "title": s["title"],
                    "preview": s["preview"],
                    "step_count": s["step_count"],
                    "last_modified_ms": s["last_modified_ms"],
                    "cwd": s["cwd"],
                })
        # Pick up unindexed sessions that exist only under brain/<uuid>/
        brain_dir = os.path.join(root, "brain")
        if os.path.isdir(brain_dir):
            try:
                names = os.listdir(brain_dir)
            except OSError:
                names = []
            for cid in names:
                if cid in seen_in_root or cid in subagent_parents or not UUID_RX.match(cid):
                    continue
                transcript = _transcript_path(root, cid)
                if not transcript:
                    continue
                consider(cid, {
                    "id": cid,
                    "label": label,
                    "surface": surface,
                    "root": root,
                    "summary_db": summary_db if os.path.isfile(summary_db) else None,
                    "transcript": transcript,
                    "conv_file": _conv_file(root, cid),
                    "title": None,
                    "preview": None,
                    "step_count": 0,
                    "last_modified_ms": None,
                    "cwd": None,
                })

    sub_counts = collections.Counter(subagent_parents.values())
    out = {}
    for cid, entry in candidates.items():
        if cid in subagent_parents:
            continue
        entry.pop("_rank", None)
        entry["subagents"] = sub_counts.get(cid, 0)
        out[cid] = entry
    return out


# ---------------------------------------------------------------- FTS fallback reader


def _split_fts_body(body, offsets_blob):
    """Split an FTS body string into [(step_index, text), ...] using its JSON [[step, byte_offset], ...] blob."""
    if not isinstance(body, str) or not body:
        return []
    raw = body.encode("utf-8")
    parsed = None
    if offsets_blob:
        try:
            text = offsets_blob.decode("utf-8") if isinstance(offsets_blob, (bytes, bytearray)) else str(offsets_blob)
            data = json.loads(text)
            if isinstance(data, list) and data:
                parsed = [
                    (int(pair[0]), int(pair[1]))
                    for pair in data
                    if isinstance(pair, list) and len(pair) == 2
                ]
                parsed.sort(key=lambda p: p[1])
        except (ValueError, TypeError):
            parsed = None
    if not parsed:
        t = body.strip()
        return [(0, t)] if t else []
    out = []
    for i, (step, start) in enumerate(parsed):
        end = parsed[i + 1][1] if i + 1 < len(parsed) else len(raw)
        if start < 0 or start >= len(raw) or end <= start:
            continue
        chunk = raw[start:end].decode("utf-8", errors="replace").strip()
        if chunk:
            out.append((step, chunk))
    return out


def _read_fts_items(summary_db, cid, default_ts=None):
    """Reconstruct ordered [{role, ts, text}, ...] from conversations_fts for legacy .pb-only sessions.

    A database that cannot be read (busy, damaged) raises sqlite3.Error or OSError: «no messages» would be cached."""
    if not summary_db or not os.path.isfile(summary_db):
        return []
    db = _open_ro(summary_db)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'conversations_fts'").fetchone():
            return []  # an older database without message texts
        rows = db.execute(
            """SELECT chunk_index, user_step_byte_offsets, agent_step_byte_offsets, user_body, agent_body
               FROM conversations_fts
               WHERE conversation_id = ? AND chunk_index >= 0
               ORDER BY chunk_index""",
            (cid,),
        ).fetchall()
    finally:
        db.close()
    events = []  # (chunk_index, step_index, order, role, text)
    for chunk_idx, u_off, a_off, u_body, a_body in rows:
        for step, txt in _split_fts_body(u_body, u_off):
            events.append((chunk_idx, step, 0, "user", txt))
        for step, txt in _split_fts_body(a_body, a_off):
            events.append((chunk_idx, step, 1, "assistant", txt))
    events.sort()
    return [{"role": role, "ts": default_ts, "text": txt} for _, _, _, role, txt in events]


# ---------------------------------------------------------------- scanner & cache


def _scan_transcript_file(path):
    """Parse an Antigravity transcript*.jsonl file into raw index stats."""
    first = None
    texts = []
    text_chars = 0
    first_ts = last_ts = None
    models = collections.Counter()
    tok = dict.fromkeys(("in", "cache_read", "cache_write", "out"), 0)
    tok_by_model = {}
    ctx_tokens = 0
    ctx_kinds = None
    n_user = n_assistant = 0

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            ts = parse_ts_ms(d.get("created_at"))
            if ts is not None:
                first_ts = ts if first_ts is None or ts < first_ts else first_ts
                last_ts = ts if last_ts is None or ts > last_ts else last_ts
            t = d.get("type")
            if t == "USER_INPUT":
                txt = clean_user_text(d.get("content") or "")
                if txt:
                    n_user += 1
                    first = first or txt[:MAX_TEXT]
                    if text_chars < MAX_TEXTS_TOTAL:
                        texts.append(txt[:MAX_TEXT])
                        text_chars += min(len(txt), MAX_TEXT)
            elif t == "PLANNER_RESPONSE":
                n_assistant += 1
                model = d.get("model") or None
                if model:
                    models[model] += 1
                inp = _to_int(d.get("input_tokens"))
                cr = _to_int(d.get("cache_read_tokens"))
                out = _to_int(d.get("output_tokens"))
                if inp or cr or out:
                    tok["in"] += inp
                    tok["cache_read"] += cr
                    tok["out"] += out
                    per = tok_by_model.setdefault(model or "?", dict.fromkeys(tok, 0))
                    per["in"] += inp
                    per["cache_read"] += cr
                    per["out"] += out
                    ctx_tokens = inp + cr + out
                    ctx_kinds = {"in": inp, "cache_read": cr, "cache_write": 0, "out": out}
    return {
        "first": first,
        "texts": texts,
        "first_ms": first_ts,
        "last_ms": last_ts,
        "models": models.most_common(),
        "tok": tok,
        "tok_by_model": tok_by_model,
        "ctx_tokens": ctx_tokens,
        "ctx_kinds": ctx_kinds,
        "out_tokens": tok["out"],
        "n_user": n_user,
        "n_assistant": n_assistant,
    }


def scan_candidate(entry):
    """Build a raw session dict (matching session_index.scan_session's contract) for one discovered candidate."""
    if entry["transcript"]:
        stats = _scan_transcript_file(entry["transcript"])
    else:
        fts = _read_fts_items(entry["summary_db"], entry["id"], default_ts=entry["last_modified_ms"])
        texts, text_chars, first = [], 0, None
        n_user = n_assistant = 0
        for it in fts:
            if it["role"] == "user":
                n_user += 1
                first = first or it["text"][:MAX_TEXT]
                if text_chars < MAX_TEXTS_TOTAL:
                    texts.append(it["text"][:MAX_TEXT])
                    text_chars += min(len(it["text"]), MAX_TEXT)
            elif it["role"] == "assistant":
                n_assistant += 1
        stats = {
            "first": first or entry["preview"],
            "texts": texts,
            "first_ms": entry["last_modified_ms"],
            "last_ms": entry["last_modified_ms"],
            "models": [],
            "tok": dict.fromkeys(("in", "cache_read", "cache_write", "out"), 0),
            "tok_by_model": {},
            "ctx_tokens": 0,
            "ctx_kinds": None,
            "out_tokens": 0,
            "n_user": n_user,
            "n_assistant": n_assistant,
        }
    return {
        "id": entry["id"],
        "source": "antigravity",
        "ag_surface": entry["surface"],
        "entrypoints": [entry["label"]],
        "owner": None,
        "bridge": None,
        "cred_orgs": [],
        "email": None,
        "ide": None,
        "has_ide": False,
        "custom_title": None,
        "ai_title": entry["title"],
        "summary": entry["preview"] if not entry["title"] else None,
        "first": stats["first"],
        "cwd": entry["cwd"],
        "last_cwd": entry["cwd"],
        "relocated": None,
        "branch": None,
        "first_ms": stats["first_ms"] or entry["last_modified_ms"],
        "last_ms": max(x for x in (stats["last_ms"], entry["last_modified_ms"]) if x is not None)
        if (stats["last_ms"] is not None or entry["last_modified_ms"] is not None) else None,
        "models": stats["models"],
        "n_user": stats["n_user"],
        "n_assistant": stats["n_assistant"],
        "ctx_tokens": stats["ctx_tokens"],
        "out_tokens": stats["out_tokens"],
        "ctx_kinds": stats["ctx_kinds"],
        "tok": stats["tok"],
        "tok_by_model": stats["tok_by_model"],
        "cost": None,
        "prs": [],
        "version": None,
        "permission": None,
        "continued_in": None,
        "texts": stats["texts"],
    }


def _cache_key(entry):
    if entry["transcript"]:
        try:
            st = os.stat(entry["transcript"])
            f_key = [entry["transcript"], st.st_size, st.st_mtime_ns]
        except OSError:
            f_key = [entry["transcript"], 0, 0]
    elif entry["conv_file"]:
        try:
            st = os.stat(entry["conv_file"])
            f_key = [entry["conv_file"], st.st_size, st.st_mtime_ns]
        except OSError:
            f_key = [entry["conv_file"], 0, 0]
    else:
        # Shared conversation_summaries.db changes on every active session; track only this session's summary fields
        f_key = [entry["summary_db"] or ""]
    return [
        f_key,
        entry["label"],
        entry["surface"],
        entry["title"],
        entry["preview"],
        entry["cwd"],
        entry["step_count"],
        entry["last_modified_ms"],
    ]


def _file_stat(entry):
    target = entry["transcript"] or entry["conv_file"] or entry["summary_db"]
    # Never use the shared conversation_summaries.db mtime as a session's own mtime (any active session touches it)
    is_shared_db = target == entry["summary_db"]
    if target:
        try:
            st = os.stat(target)
            mtime_ms = (entry["last_modified_ms"] or 0) if is_shared_db else (st.st_mtime_ns // 1_000_000)
            return target, st.st_size, mtime_ms
        except OSError:
            return target, 0, entry["last_modified_ms"] or 0
    return "", 0, entry["last_modified_ms"] or 0


def _read_cache(cache_path):
    try:
        with open(cache_path, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        return {}
    return cache.get("files", {}) if cache.get("version") == CACHE_VERSION else {}


def _write_cache(cache_path, files):
    """Save the scan cache; failing is not an error (see session_index._write_cache)."""
    try:
        parent = os.path.dirname(cache_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        data = json.dumps({"version": CACHE_VERSION, "files": files}, ensure_ascii=False)
        _write_bytes(cache_path, data.encode("utf-8"))
    except (OSError, ValueError):
        pass


def load_index(roots=None, cache_path=None, app_email=None):
    """Return (sessions, number of sessions re-scanned)."""
    if cache_path is None:
        cache_path = CACHE
    # Keep custom-roots calls isolated from the real user's %APPDATA%\Antigravity\app_storage.json
    resolved_email = app_email if app_email is not None else (app_account_email() if roots is None else None)
    candidates = discover_sessions(roots=roots)
    cached = _read_cache(cache_path) if cache_path else {}
    entries, scanned = {}, 0
    for cid, entry in candidates.items():
        key = _cache_key(entry)
        hit = cached.get(cid)
        if hit and hit.get("key") == key:
            data = hit["data"]
        else:
            try:
                data = scan_candidate(entry)
            except (OSError, sqlite3.Error):  # busy, no access or gone: nothing about this is cached
                if hit:  # show what was read before, under its old key, so that the next run reads again
                    entries[cid] = hit
                continue
            scanned += 1
        entries[cid] = {"key": key, "data": data}
    if cache_path and (scanned or set(entries) != set(cached)):
        _write_cache(cache_path, entries)

    sessions = []
    for cid, entry in candidates.items():
        if cid not in entries:
            continue
        s = dict(entries[cid]["data"])
        target, size, mtime_ms = _file_stat(entry)
        s["path"] = entry["transcript"] or entry["summary_db"] or target
        s["size"] = size
        s["mtime_ms"] = mtime_ms
        s["subagents"] = entry["subagents"]
        if resolved_email and entry["surface"] in ("app", "ide", "t3"):
            s["email"] = resolved_email
            s["account_src"] = "app_storage.json"
        sessions.append(s)
    return sessions, scanned


# ---------------------------------------------------------------- transcript reading


def read_transcript(path, session_id=None, before=None, limit=150, max_chars=20000, terms=None):
    """Read an Antigravity conversation (transcript*.jsonl or conversations_fts fallback).

    Returns the same dict shape as `session_index.read_transcript`."""
    items = []

    def push(role, ts, text):
        text = (text or "").strip()
        if not text:
            return
        if role == "tool" and items and items[-1]["role"] == "tool":
            items[-1]["text"] += "\n" + text
        else:
            items.append({"role": role, "ts": ts, "text": text if max_chars is None else text[:max_chars]})

    if path and path.lower().endswith(".db"):
        try:
            found = _read_fts_items(path, session_id or "")
        except (sqlite3.Error, OSError, ValueError):
            found = []
        for it in found:
            push(it["role"], it["ts"], it["text"])
    elif path and os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                ts = parse_ts_ms(d.get("created_at"))
                t = d.get("type")
                if t == "USER_INPUT":
                    push("user", ts, clean_user_text(d.get("content") or ""))
                elif t == "PLANNER_RESPONSE":
                    push("assistant", ts, d.get("content") or "")
                    for tc in d.get("tool_calls") or []:
                        push("tool", ts, tool_line(tc))

    return page_of(items, before, limit, terms)


def page_of(items, before, limit, terms):
    """The part of a conversation the page asked for, as `session_index.read_transcript` returns it."""
    end = len(items) if before is None else max(0, min(before, len(items)))
    start = max(0, end - limit)
    hit = None
    if terms and before is None:
        hit = _find_hit(items, terms)
        if hit is not None:
            start = min(start, hit)
    out = {"total": len(items), "start": start, "items": items[start:end]}
    if terms and before is None:
        out["hit"] = hit
    if before is None:
        out["outline"] = [{"i": k, "text": it["text"][:400]} for k, it in enumerate(items) if it["role"] == "user"]
    return out


# ---------------------------------------------------------------- search


def _snippet(role, text, pos, length, who):
    start = max(0, pos - SNIPPET // 3)
    end = min(len(text), pos + length + SNIPPET * 2 // 3)
    body = " ".join(text[start:end].split())
    return ("You: " if role == "user" else who + ": ") + ("…" if start else "") + body + ("…" if end < len(text) else "")


def search_session(row, words):
    """Return a hit snippet if every lowercased term in `words` appears in the session's messages, else None."""
    if not words:
        return None
    tr = read_transcript(row.get("path"), session_id=row.get("id"), limit=10**9, max_chars=None)
    return search_items(tr["items"], words, "Antigravity")


def search_items(items, words, who):
    """Snippet of the first hit if every word occurs in what the person or the model (`who`) wrote, else None."""
    missing = set(words)
    snippet = None
    for it in items:
        if it["role"] == "tool":
            continue
        flat = " ".join(it["text"].split())
        low_txt = flat.replace("’", "'").replace("‘", "'").lower()
        found = [w for w in words if w in low_txt]
        if found:
            missing.difference_update(found)
            if snippet is None:
                snippet = _snippet(it["role"], flat, low_txt.find(found[0]), len(found[0]), who)
        if not missing:
            return snippet
    return None


def search_all(rows_by_id, words):
    """{session id: snippet} for Antigravity rows whose messages contain every term in `words`."""
    if not words:
        return {}
    out = {}
    for sid, row in rows_by_id.items():
        snip = search_session(row, words)
        if snip is not None:
            out[sid] = snip
    return out
