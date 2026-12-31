"""List Claude Code, Codex and Antigravity sessions across all projects as a markdown table.

Examples:
  claude-sessions                                  # last 2 days, all dirs
  claude-sessions --since 12h --root ~/work
  claude-sessions --since 2026-09-25 --grep PROJ-123
  claude-sessions --since 7d --grep heartbeat --full-id
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys
import time

PROJECTS = os.path.expanduser("~/.claude/projects")
_DEFAULT_PROJECTS = PROJECTS
AG_ROOTS = None  # tests can override with a list of (label, surface, path) tuples
AG_CACHE = None
CODEX_HOMES = None  # tests can override with a list of folders
CODEX_CACHE = None


def parse_since(value):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([mhdw])", value)
    if m:
        mult = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}[m.group(2)]
        return time.time() - float(m.group(1)) * mult
    return datetime.datetime.fromisoformat(value).timestamp()


def norm_path(p):
    return p.replace("\\", "/").rstrip("/").lower()


def fresher_copies(paths):
    """One path per file name: a session id in two project folders (a moved or copied transcript) is the newer file."""
    def mtime(p):
        try:
            return os.path.getmtime(p)
        except OSError:  # gone since it was found: it loses to the copy that is there
            return 0
    return list({os.path.basename(p): p for p in sorted(paths, key=mtime)}.values())


def under(cwd, root):
    """Is the folder `root` itself or inside it; `root` is already normalised. «d:/dev/session» is not in
    «d:/dev/session-browser»."""
    return (norm_path(cwd) + "/").startswith(root + "/")


REMINDER_RX = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
PASTE_RX = re.compile(r"</?pasted_content\b[^>]*>")


def clean_text(text):
    """One text block as the person typed it, or None for service text.

    The app puts <system-reminder> blocks in front of (or beside) what the person wrote, so they are
    cut out first; what still starts with a tag is a wrapper (slash-command output, task notification)."""
    text = REMINDER_RX.sub("", text or "")
    text = PASTE_RX.sub("", text).strip()  # pasted text is the person's own input: keep it, drop the tags
    if not text or text.startswith("<"):
        return None
    return text


def as_dict(v):
    """A transcript line can be valid JSON in a shape nobody expects: what should be an object and is not is empty."""
    return v if isinstance(v, dict) else {}


def text_blocks(content):
    """The texts of a message's content: a string, or the text blocks of a list (tool results are blocks of another
    type); nothing for any other shape."""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [str(x.get("text") or "") for x in content if isinstance(x, dict) and x.get("type") == "text"]


def user_text(d):
    if d.get("isMeta"):
        return None
    blocks = text_blocks(as_dict(d.get("message")).get("content"))
    return " ".join(t for t in map(clean_text, blocks) if t) or None


def scan(path):
    cwd = title = ai_title = summary = first = entrypoint = None
    branch = None
    texts = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            # cheap prefilter: only parse lines that can carry what we need
            if '"custom-title"' not in line and '"ai-title"' not in line and '"summary"' not in line and '"user"' not in line and '"entrypoint"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if not entrypoint and isinstance(d.get("entrypoint"), str) and d["entrypoint"]:
                entrypoint = d["entrypoint"]
            t = d.get("type")
            if t == "custom-title":
                title = d.get("customTitle") or title
            elif t == "ai-title":
                ai_title = d.get("aiTitle") or ai_title
            elif t == "summary":
                summary = d.get("summary") or summary
            elif t == "user":
                if isinstance(d.get("cwd"), str):
                    cwd = cwd or d["cwd"]
                branch = d.get("gitBranch") or branch
                txt = user_text(d)
                if txt:
                    texts.append(txt)
                    first = first or txt
    return {
        "cwd": cwd,
        "branch": branch,
        "title": title or ai_title or summary,  # the order of session_index.title_of
        "first": first,
        "texts": texts,
        "entrypoint": entrypoint,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default="2d", help="age like 30m/12h/2d/1w, or ISO date (default 2d)")
    ap.add_argument("--until", help="upper bound, same format as --since")
    ap.add_argument("--root", help="only sessions whose cwd is under this path (case-insensitive)")
    ap.add_argument("--grep", help="regex, case-insensitive, over title + all user messages")
    ap.add_argument("--limit", type=int, default=0, help="max rows (0 = all)")
    ap.add_argument("--full-id", action="store_true", help="print full session id instead of 8-char prefix")
    ap.add_argument("--empty", action="store_true", help="include sessions with no user messages")
    ap.add_argument("--exclude", action="append", default=[], help="session id prefix to skip (repeatable)")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    lo = parse_since(args.since)
    hi = parse_since(args.until) if args.until else float("inf")
    root = norm_path(args.root) if args.root else None
    rx = re.compile(args.grep, re.I) if args.grep else None

    from . import antigravity, codex, t3

    t3_threads = t3.load_threads()
    rows = []
    claude_ids = set()
    for path in fresher_copies(glob.glob(os.path.join(PROJECTS, "*", "*.jsonl"))):
        sid = os.path.basename(path)[:-6]
        if any(sid.startswith(x) for x in args.exclude):
            continue
        try:
            mtime = os.path.getmtime(path)
            if not lo <= mtime <= hi:
                continue
            s = scan(path)
        except OSError:  # one busy or vanished transcript must not cost the listing
            continue
        if not s["texts"] and not args.empty:
            continue
        cwd = s["cwd"] or os.path.basename(os.path.dirname(path))
        t3_info = t3_threads.get(sid)
        if not s["branch"] and t3_info and t3_info.get("branch"):
            s["branch"] = t3_info["branch"]
        if root and not under(cwd, root):
            continue
        if rx and not any(rx.search(t) for t in [s["title"] or ""] + s["texts"]):
            continue
        claude_ids.add(sid)
        app = "T3 · Claude" if s.get("entrypoint") == "t3-code" or t3_info else "Claude"
        rows.append((mtime, app, sid, cwd, s))

    ag_roots = AG_ROOTS if AG_ROOTS is not None else (None if PROJECTS == _DEFAULT_PROJECTS else [])
    ag_sessions, _ = antigravity.load_index(roots=ag_roots, cache_path=AG_CACHE) if ag_roots != [] else ([], 0)
    codex_homes = CODEX_HOMES if CODEX_HOMES is not None else (None if PROJECTS == _DEFAULT_PROJECTS else [])
    codex_sessions, _ = codex.load_index(homes=codex_homes, cache_path=CODEX_CACHE) if codex_homes != [] else ([], 0)
    for a in ag_sessions + codex_sessions:
        sid = a["id"]
        if sid in claude_ids:
            continue
        ts_ms = a.get("last_ms") or a.get("mtime_ms")
        mtime = ts_ms / 1000 if ts_ms else 0
        if not lo <= mtime <= hi:
            continue
        if any(sid.startswith(x) for x in args.exclude):
            continue
        texts = a.get("texts") or []
        if not texts and not a.get("n_user") and not args.empty:
            continue
        t3_info = t3_threads.get(sid)
        cwd = a.get("last_cwd") or a.get("cwd") or (t3_info.get("worktree_path") if t3_info else None) or ""
        branch = a.get("branch") or (t3_info.get("branch") if t3_info else None) or ""
        title = a.get("custom_title") or a.get("ai_title") or a.get("summary")
        if root and not under(cwd, root):
            continue
        if rx and not any(rx.search(t) for t in [title or ""] + texts):
            continue
        app = "T3 · Codex" if t3_info and a["source"] == "codex" else (a.get("entrypoints") or ["Antigravity"])[0]
        rows.append((mtime, app, sid, cwd, {"title": title, "first": a.get("first"), "branch": branch, "texts": texts}))

    rows.sort(key=lambda r: r[0], reverse=True)
    if args.limit:
        rows = rows[: args.limit]

    print("| Last active | App | Dir | Branch | ID | Msgs | Title / first message |")
    print("|---|---|---|---|---|---|---|")
    for mtime, app, sid, cwd, s in rows:
        ts = datetime.datetime.fromtimestamp(mtime).strftime("%m-%d %H:%M")
        label = s["title"] or "(untitled) " + (s["first"] or "")
        label = label.replace("\n", " ").replace("|", "\\|")[:110]
        print(f"| {ts} | {app} | `{cwd}` | {s['branch'] or ''} | {sid if args.full_id else sid[:8]} | {len(s['texts'])} | {label} |")
    print(f"\n{len(rows)} session(s)")


if __name__ == "__main__":
    main()
