"""Local web page listing every Claude Code, Codex and Antigravity session on this machine.

  session-browser [--port 8766] [--no-open]

Shows where each session was started (Desktop, VS Code, console, JetBrains terminal), under which
account, when, in which folder, its title, id, models and size in tokens. Actions: copy the resume
command, open a terminal with the session resumed, make Claude Desktop list it, read the transcript.

Listens on 127.0.0.1 only. Every /api call needs the per-launch token embedded in the page, and the
Host header is checked, so another web page cannot call the actions or read transcripts.
"""
import argparse
import concurrent.futures
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

from . import codex, i18n
from . import session_index as si
from . import status, t3
from .goals import web as goals_web
from .goals.store import GoalError, _read_bytes, _write_bytes

HOST = "127.0.0.1"
SIGNATURE = "claude-session-browser"
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "favicon.svg")  # package data too
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")  # package data, shipped with the wheel
# Per-user state lives outside the code so it survives reinstalls: ~/.claude/session_browser/
STATE_DIR = os.path.join(os.path.expanduser("~"), ".claude", "session_browser")


def _state_file(name):
    os.makedirs(STATE_DIR, exist_ok=True)
    return os.path.join(STATE_DIR, name)


HIDDEN = _state_file("session_browser_hidden.json")  # id -> hidden at (ms)
COLORS_FILE = _state_file("session_browser_colors.json")  # id -> colour name
PALETTE = ("red", "orange", "yellow", "green", "blue", "purple")
STATE_LOCK = threading.Lock()  # one read-change-write of the hidden or colour file at a time: requests run in threads
TOKEN = secrets.token_urlsafe(16)
# variables the Claude host injects into its own child processes; a resumed session must not inherit them
HOST_ENV_PREFIXES = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_AGENT_SDK", "CLAUDE_PID", "CLAUDE_PREVIEW")


class ActionError(Exception):
    pass


LANG = threading.local()  # .code: the language of the request being served, from the X-Lang header


def lang():
    return getattr(LANG, "code", "en")


def T(text, *args):
    """A text for the page, in the language of the request being served."""
    return i18n.tr(text, lang(), *args)


def label(text):
    """An app's or account's name inside a message: see i18n.label."""
    return i18n.label(text, lang())


class State:
    lock = threading.Lock()
    rows = {}  # id -> public row
    hay = {}  # id -> lowercased text to search in
    meta = {}
    pool = None  # worker processes for the full-text search, created in main()


def hay_text(parts):
    """The quick-search text of a session: each part (title, id, folder, a message start...) normalised on its own and
    joined by a line break, so that a phrase never runs from one part into the next."""
    return "\n".join(si.norm_text(p).lower() for p in parts)


def rebuild():
    raw, scanned = si.load_all_sessions()
    root = si.desktop_root()
    records = si.desktop_records(root) if root else {}
    desktop = si.desktop_current(root) if root else None
    cli = si.cli_current()
    labels = si.build_labels(raw, cli)
    rows, hay = {}, {}
    hidden, colors = shown_marks(load_hidden), shown_marks(load_colors)
    t3_threads = t3.load_threads()
    now_ms = time.time() * 1000
    for s in raw:
        row = si.describe(s, records.get(s["id"], []), desktop, labels)
        t3_info = t3_threads.get(s["id"])
        row["t3_state"] = t3_info["state"] if t3_info else None
        row["t3_url"] = t3_info["t3_url"] if t3_info else None
        if t3_info:
            if row.get("source") == "codex":  # the rollout itself does not always name T3
                row["app"] = "T3 · Codex"
            if not row.get("branch") and t3_info.get("branch"):
                row["branch"] = t3_info["branch"]
            if not row.get("cwd") and t3_info.get("worktree_path"):
                row["cwd"] = t3_info["worktree_path"]
            if not row.get("last_cwd") and t3_info.get("worktree_path"):
                row["last_cwd"] = t3_info["worktree_path"]
        idle_s = (now_ms - s["mtime_ms"]) / 1000 if s.get("mtime_ms") else None
        row["status"], row["status_src"] = status.combine(row["t3_state"], idle_s)
        row["hidden"] = s["id"] in hidden
        row["color"] = colors.get(s["id"])
        rows[row["id"]] = row
        parts = [row["title"], row["id"], row.get("cwd") or "", row.get("branch") or ""]
        for name in (row["account_label"], row["app"]):  # found by the word the page shows, whatever its language
            parts += {i18n.label(name, code) for code in i18n.CODES}
        hay[row["id"]] = hay_text(parts + (s.get("texts") or []))
    meta = {
        "scanned": scanned,
        "desktop_root": root,
        "desktop": {"account": desktop[0], "org": desktop[1], "label": si.account_label(desktop[1], labels)} if desktop else None,
        "desktop_accounts": [
            {"account": a, "org": o, "label": si.account_label(o, labels), "current": (a, o) == desktop}
            for a, o in (si.desktop_accounts(root) if root else [])
        ],
        "cli": dict(cli, label=si.account_label(cli["org"], labels)) if cli else None,
        "generated_ms": int(time.time() * 1000),
    }
    with State.lock:
        State.rows, State.hay, State.meta = rows, hay, meta
    return rows, meta


def search(query, full=False):
    """Quick search over titles, ids, folders and the start of user messages; with `full`, also a
    grep-like pass over every transcript (messages of both sides), which returns snippets."""
    words = si.parse_query(query)  # a "quoted part" is one phrase
    with State.lock:
        hay, rows = State.hay, State.rows
    ids = {sid for sid, text in hay.items() if all(w in text for w in words)}
    snippets = {}
    if full and words:
        t0 = time.time()
        snippets = si.search_all_sessions(rows, query, State.pool)
        ids |= set(snippets)
        return {"ids": sorted(ids), "snippets": snippets, "seconds": round(time.time() - t0, 2)}
    return {"ids": sorted(ids), "snippets": snippets}


def goals_snapshot():
    with State.lock:
        rows = State.rows
    try:
        return goals_web.read_snapshot(rows)
    except GoalError as e:  # graph.json spoilt by hand
        raise ActionError(e.to(lang()))


def goals_action(body):
    """One editing action of the “Goals” tab; the answer carries the new snapshot so the page redraws at once."""
    if not isinstance(body, dict):
        raise ActionError(T("a JSON object is required"))
    with State.lock:
        rows = State.rows
    st = goals_web.current_store()
    try:
        msg, extra = goals_web.act(st, body, rows)
    except GoalError as e:
        raise ActionError(e.to(lang()))
    return dict(extra, message=msg.to(lang()), goals=goals_web.snapshot(st, rows))


def get_row(sid):
    with State.lock:
        row = State.rows.get(sid)
    if not row:
        raise ActionError(T("session not found, refresh the list"))
    return row


def mismatch(row, target, where):
    """Warning text when resuming `row` would continue it under a different account, else None."""
    if not target or row["account_key"] in ("unknown", target["org"]):
        return None
    return (T("The session ran under account “{0}”, but {1} is now under “{2}”.", label(row["account_label"]), where, label(target["label"]))
            + "\n" + T("The conversation will go to a different account. Don't open one session in two places at once.")
            + "\n\n" + T("Continue?"))


def adopt_warning(row, dest):
    """Confirmation text before listing the session in Desktop, or None. Three things deserve a look: the session may
    still be in use (its file is being written, or its T3 Code thread is not settled), its last folder is gone (a
    T3 worktree can go with its thread), or it ran under a different account. Several come as one question."""
    parts = []
    status = row.get("status")
    if status == "live":
        parts.append(
            T("The session is working right now: its file was written less than two minutes ago.") + "\n"
            + T("If you continue it in Desktop while it runs elsewhere, two programs will write to one file."))
    elif status == "active":
        parts.append(
            T("The T3 Code thread of this session is not settled.") + "\n"
            + T("If it is still open there, don't continue the session in Desktop: two programs would write to one file."))
    folder = row.get("last_cwd") or row.get("cwd")
    if folder and not os.path.isdir(folder):
        parts.append(
            T("The session's folder was not found: {0}", folder) + "\n"
            + T("The Desktop record will appear, but the session cannot be opened in that folder (a T3 worktree folder "
                "may have been deleted)."))
    if dest and row["account_key"] not in ("unknown", dest["org"]):
        parts.append(
            T("The session ran under “{0}”; the record will appear in Claude Desktop under “{1}”.",
              label(row["account_label"]), label(dest["label"])) + "\n"
            + T("If you continue it there, the conversation goes through that account. Don't open one session in two "
                "accounts at once."))
    if not parts:
        return None
    return "\n\n".join(parts) + "\n\n" + T("Continue?")


def child_env():
    if "CLAUDECODE" not in os.environ:
        return None
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(HOST_ENV_PREFIXES)}


def open_terminal(row):
    cwd = row.get("last_cwd") or row.get("cwd")
    if not cwd or cwd.startswith("/") or not os.path.isdir(cwd):
        raise ActionError(T("folder is not available on this machine: {0}", cwd))
    wt = shutil.which("wt")
    if row.get("source") in si.OTHER_SOURCES:
        if row["source"] == "codex" or row.get("ag_surface") == "cli":
            if not si.UUID_RX.match(str(row.get("id") or "")):
                raise ActionError(T("invalid session id"))
            name, resume = ("codex", "resume") if row["source"] == "codex" else ("agy", "--conversation")
            exe = shutil.which(name)
            if not exe:
                raise ActionError(T("{0} CLI ({1}) was not found in PATH", si.OTHER_SOURCES[row["source"]], name))
            if wt and ";" not in cwd and ";" not in exe:
                subprocess.Popen([wt, "-d", cwd, exe, resume, row["id"]])
            else:
                subprocess.Popen(
                    ["cmd", "/k", exe, resume, row["id"]],
                    cwd=cwd,
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
        elif wt and ";" not in cwd:
            subprocess.Popen([wt, "-d", cwd])
        else:
            subprocess.Popen(["cmd", "/k"], cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE)
        return T("Terminal opened in {0}", cwd)
    if wt and ";" not in cwd:  # wt treats ';' as a command separator
        subprocess.Popen([wt, "-d", cwd, "claude", "-r", row["id"]], env=child_env())
    else:
        subprocess.Popen(
            ["cmd", "/k", "claude", "-r", row["id"]], cwd=cwd, env=child_env(), creationflags=subprocess.CREATE_NEW_CONSOLE
        )
    return T("Terminal opened in {0}", cwd)


def _find_antigravity_exe():
    local = os.environ.get("LOCALAPPDATA", "")
    which_ag = shutil.which("antigravity") or ""
    if os.name == "nt" and which_ag and not which_ag.lower().endswith(".exe"):
        which_ag = ""
    candidates = [
        os.path.join(local, "Programs", "antigravity", "Antigravity.exe") if local else "",
        which_ag,
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def open_app(row, target):
    """Open a session's host desktop app: T3 Code via its t3code:// link, or the Antigravity app."""
    if target == "t3":
        url = row.get("t3_url")
        if not url or not url.startswith("t3code://") or re.search(r"[\s\x00-\x1f\x7f]", url):
            raise ActionError(T("This session has no T3 Code thread link"))
        return open_os_link(url)
    if target == "antigravity":
        exe = _find_antigravity_exe()
        if not exe:
            raise ActionError(T("Antigravity app was not found"))
        subprocess.Popen([exe])
        return T("Opened Antigravity")
    raise ActionError(T("unknown app: {0}", target))


# Types handed to their default program: a double click shows them, it does not run them (an Office or HTML file can
# still carry active content of its own). Everything else is only shown in Explorer, because a list of what runs is
# never complete (.url, .msc, .chm, .jsx with Adobe programs, .py with the Python launcher, .rb, .lua ...).
OPENED = frozenset(
    ".md .markdown .txt .log .rst .adoc .pdf .rtf .docx .xlsx .pptx .odt .ods .odp .csv .tsv "
    ".json .jsonl .yaml .yml .toml .ini .cfg .conf .xml .diff .patch .sql "
    ".ts .tsx .css .scss .go .rs .java .kt .c .h .cpp .hpp .cs .swift "
    ".html .htm .svg .png .jpg .jpeg .gif .webp .bmp .mp3 .mp4 .wav".split())


OS_LINK_SCHEMES = {"t3code"}  # schemes an installed program registers; the link goes to Windows whole


def thread_session(ref):
    """The Claude session id of a T3 Code thread link (t3-thread://v2/<workspace>/<thread id>). The page opens that
    session itself, in its own tab: no other window or browser is involved."""
    m = re.match(r"t3-thread://v2/[^/]+/(.+)$", str(ref or "").strip())
    sid = t3.session_of_thread(m.group(1)) if m else None
    if not sid:
        raise ActionError(T(
            "the session of this thread is not found in T3 Code or has not started yet, nothing to open: {0}", ref))
    return sid


def open_os_link(ref):
    """A link with a scheme of an installed program (t3code://...) opens through Windows, as written; a T3 Code
    thread link opens in the browser; None if it is neither."""
    m = re.match(r"([a-z][a-z0-9+.-]*)://", ref, re.IGNORECASE)
    if not m:
        return None
    scheme = m.group(1).lower()
    if scheme == "t3-thread":  # the page asks /api/thread-link for these; they never reach the OS
        raise ActionError(T("a T3 thread link opens on this page"))
    if scheme in OS_LINK_SCHEMES:
        os.startfile(ref)
        return T("Opened: {0}", ref)
    raise ActionError(T("unknown link scheme, not opening: {0}", ref))


def open_file(row, ref):
    """Open a file a message links to (path relative to the session's folder) in its default program."""
    ref = str(ref or "").strip()
    if "://" in ref and not ref.lower().startswith("file:///"):
        return open_os_link(ref)
    ref = ref.removeprefix("file:///").split("#")[0]
    while ref.rsplit(":", 1)[-1].isdigit() and ":" in ref:  # drop :line[:col]
        ref = ref.rsplit(":", 1)[0]
    base = row.get("last_cwd") or row.get("cwd") or ""

    own_share = os.path.splitdrive(os.path.normpath(base))[0].lower() if base else ""

    def resolve(r):
        path = os.path.normpath(r if os.path.isabs(r) else os.path.join(base, r))
        # before anything touches it: asking whether \\\\host\\share exists already connects there and signs in. A link may
        # lead to a network only where the session itself works («?» is in device paths only, never in a file name)
        drive = os.path.splitdrive(path)[0].lower()
        if "?" in path or drive.startswith("\\\\") and drive != own_share:
            raise ActionError(T("not opening such a path: {0}", path))
        return path

    path = resolve(ref)
    if not os.path.exists(path) and "%" in ref:  # markdown links percent-encode spaces etc.: "AB%20test.md"
        path = resolve(urllib.parse.unquote(ref))
    if not os.path.exists(path):
        raise ActionError(T("not found: {0}", path))
    if ":" in os.path.splitdrive(path)[1]:  # «a.exe::$DATA»: a stream of a file, its extension says nothing
        raise ActionError(T("not opening such a path: {0}", path))
    if not os.path.isdir(path) and os.path.splitext(path)[1].lower() not in OPENED:
        subprocess.Popen(f'explorer /select,"{path}"')  # a Windows name cannot hold a quote
        return T("Not opening this type, shown in Explorer: {0}", path)
    os.startfile(path)
    return T("Opened: {0}", path)


def adopt_target(meta, account):
    """The Desktop account to list the session in: the one asked for (must be a known account
    folder), or the account Desktop is logged into."""
    if not account:
        return meta.get("desktop")
    hit = next((a for a in meta.get("desktop_accounts") or [] if a["account"] == account), None)
    if not hit:
        raise ActionError(T("no such Desktop account: {0}", account))
    return hit


def adopt(row, dest):
    with State.lock:
        meta = State.meta
    try:
        target, how = si.adopt_into_desktop(
            row, meta.get("desktop_root"), (dest["account"], dest["org"]) if dest else None, int(time.time() * 1000)
        )
    except si.AdoptError as e:
        raise ActionError(e.to(lang()))
    except FileExistsError as e:
        raise ActionError(T("file already exists, not overwriting: {0}", e.filename))
    rebuild()
    text = T("Record copied from another account: {0}" if how == "copied" else "Record created: {0}", target)
    current = meta.get("desktop")
    if current and (current["account"], current["org"]) == (dest["account"], dest["org"]):
        hint = T("Restart Claude Desktop for the session to appear in its list.")
    else:
        hint = T("The session will appear in Claude Desktop under “{0}” once you log into it. Don't open it in two accounts at once.",
                 label(dest["label"]))
    return text + "\n" + hint


class NeedsConfirm(Exception):
    """A bulk action waits for the person's yes; the message is the question to show."""


def bulk_warning(rows, dest):
    """One question for a batch: each session's own warning (in use, folder gone), and a single note when the batch
    goes to another account, instead of the same sentence once per session. None when there is nothing to say."""
    lines = []
    for row in rows:
        own = adopt_warning(row, None)  # no account note here: it is said once below
        if own:
            lines.append(f"• {row.get('title') or row['id']}: " + own.rsplit("\n\n", 1)[0].replace("\n", " "))
    shown, more = lines[:10], len(lines) - 10
    if more > 0:
        shown.append(T("and {0} more", more))
    if any(row["account_key"] not in ("unknown", dest["org"]) for row in rows):
        shown.append(
            T("Some sessions ran under another account; all of them will appear in Claude Desktop under “{0}”.", label(dest["label"]))
            + "\n" + T("Don't open one session in two accounts at once."))
    if not shown:
        return None
    return "\n".join(shown) + "\n\n" + T("Continue?")


def adopt_many(ids, account, confirmed, now_ms=None):
    """“Show in Desktop” for several sessions into one Desktop account. Sessions already listed there are skipped;
    each copy is made as adopt() makes it. Asks once (NeedsConfirm) when the batch has a warning, and writes nothing
    until it is confirmed. One failed copy does not stop the others."""
    with State.lock:
        rows, meta = dict(State.rows), State.meta
    ids = [i for i in dict.fromkeys(str(i) for i in ids) if i in rows]
    if not ids:
        raise ActionError(T("sessions not found, refresh the list"))
    claude_ids = [i for i in ids if rows[i].get("source", "claude") == "claude"]
    skipped_other = len(ids) - len(claude_ids)
    if not claude_ids:
        raise ActionError(T("none of the selected sessions are Claude Code sessions"))
    dest = adopt_target(meta, account)
    if not dest:
        raise ActionError(T("no Desktop account to list the sessions in"))
    key = (dest["account"], dest["org"])
    todo = [rows[i] for i in claude_ids if not any((r["account"], r["org"]) == key for r in rows[i].get("desktop") or [])]
    skipped = len(claude_ids) - len(todo)
    if not todo:
        raise ActionError(T("all the selected sessions are already in this Desktop account"))
    if not confirmed:
        question = bulk_warning(todo, dest)
        if question:
            raise NeedsConfirm(question)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    done, failed = 0, []
    for row in todo:
        name = row.get("title") or row["id"]
        try:
            si.adopt_into_desktop(row, meta.get("desktop_root"), key, now)
            done += 1
        except si.AdoptError as e:
            failed.append(f"• {name}: {e.to(lang())}")
        except FileExistsError:
            failed.append(f"• {name}: " + T("file already exists, not overwriting"))
    rebuild()
    head = [T("Listed in Desktop: {0}", done)]
    if skipped:
        head.append(T("already there: {0}", skipped))
    if skipped_other:
        head.append(T("not Claude: {0}", skipped_other))
    text = ", ".join(head)
    if failed:
        text += "\n" + T("failed: {0}", len(failed)) + ":\n" + "\n".join(failed)
    current = meta.get("desktop")
    if current and (current["account"], current["org"]) == key:
        hint = T("Restart Claude Desktop for the sessions to appear in its list.")
    else:
        hint = T("The sessions will appear in Claude Desktop under “{0}” once you log into it. Don't open them in two accounts at once.",
                 label(dest["label"]))
    return text + "\n" + hint


def write_json(path, data):
    _write_bytes(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))


def write_archived(rec, archived):
    """Set a Desktop record's archived flag; True if that changed it."""
    data = json.loads(_read_bytes(rec["path"]).decode("utf-8"))
    if bool(data.get("isArchived")) == archived:
        return False
    data["isArchived"] = archived
    write_json(rec["path"], data)
    return True


def _load_state(path):
    """The dict a state file holds; a missing file is empty. A busy or damaged one raises: taken for empty, the next
    write would replace everything in it."""
    try:
        data = json.loads(_read_bytes(path).decode("utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def load_hidden():
    return _load_state(HIDDEN)


def load_colors():
    return _load_state(COLORS_FILE)


def shown_marks(load):
    """For the list only: a state file that cannot be read shows no marks instead of no list."""
    try:
        return load()
    except (OSError, ValueError):
        return {}


def marks_to_change(load, path):
    try:
        return load()
    except (OSError, ValueError) as e:
        raise ActionError(T("cannot read {0}, nothing was changed: {1}", path, e))


def set_color(ids, color):
    """Give sessions a colour mark (one of PALETTE) or remove it (color is None)."""
    if color is not None and color not in PALETTE:
        raise ActionError(T("unknown color"))
    with State.lock:
        rows = State.rows
        ids = [i for i in dict.fromkeys(str(i) for i in ids) if i in rows]
    if not ids:
        raise ActionError(T("sessions not found, refresh the list"))
    with STATE_LOCK:
        colors = marks_to_change(load_colors, COLORS_FILE)
        for sid in ids:
            if color:
                colors[sid] = color
            else:
                colors.pop(sid, None)
        write_json(COLORS_FILE, colors)
    rebuild()
    return T("Color set: {0}" if color else "Color removed: {0}", len(ids))


def set_hidden(ids, hide, with_desktop, undo=None):
    """Hide or restore sessions in this browser's own list (any session, transcripts untouched);
    with `with_desktop` also archive/restore their Desktop records in every account that has one (an account
    Desktop is not logged into picks the flag up at its next login).

    Returns (message, changed): what this call really flipped, {"hidden": [ids], "records": [[id, account, org]]}.
    Given back as `undo`, only that is touched: a record that was archived before stays archived."""
    with State.lock:
        rows = dict(State.rows)
    only = None
    if undo is not None:
        if not isinstance(undo, dict):
            undo = {}
        ids = undo.get("hidden") if isinstance(undo.get("hidden"), list) else []
        records = undo.get("records") if isinstance(undo.get("records"), list) else []
        only = {tuple(map(str, r)) for r in records if isinstance(r, list) and len(r) == 3}
        flip = {str(i) for i in ids}
        ids, with_desktop = list(ids) + [r[0] for r in only], bool(only)
    ids = [i for i in dict.fromkeys(str(i) for i in ids) if i in rows]
    if not ids:
        raise ActionError(T("sessions not found, refresh the list"))
    now, in_desktop, failed = int(time.time() * 1000), 0, 0
    changed = {"hidden": [], "records": []}
    with STATE_LOCK:
        hidden = marks_to_change(load_hidden, HIDDEN)  # before any Desktop record is touched
        for sid in ids:
            if only is None or sid in flip:
                if (sid in hidden) != hide:
                    changed["hidden"].append(sid)
                if hide:
                    hidden[sid] = now
                else:
                    hidden.pop(sid, None)
            recs = rows[sid].get("desktop") or [] if with_desktop else []
            if only is not None:
                recs = [r for r in recs if (sid, r["account"], r["org"]) in only]
            done = 0
            for rec in recs:
                try:
                    if write_archived(rec, hide):
                        changed["records"].append([sid, rec["account"], rec["org"]])
                    done = 1
                except (OSError, ValueError):  # busy or half written: the rest is still done and can be undone
                    failed += 1
            in_desktop += done
        write_json(HIDDEN, hidden)
    rebuild()
    text = T("Hidden: {0}" if hide else "Restored: {0}", len(ids))
    if in_desktop:
        text += T(
            ", in Desktop archived: {0}. If Claude Desktop is open, restart it, otherwise it may overwrite the records." if hide
            else ", in Desktop restored: {0}. If Claude Desktop is open, restart it, otherwise it may overwrite the records.",
            in_desktop)
    if failed:
        text += "\n" + T("Desktop records that could not be changed: {0}", failed)
    return text, changed


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "SessionBrowser"

    def log_message(self, *args):
        pass

    def send_download(self, text, filename, ctype="text/markdown"):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(filename, safe="-_."))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def token_ok(self):
        return secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def do_GET(self):
        LANG.code = i18n.code_of(self.headers.get("X-Lang"))
        if not self.host_ok():
            return self.send_json(403, {"error": "bad host"})
        url = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(url.query)
        if url.path == "/ping":
            return self.send_json(200, {"app": SIGNATURE})
        if url.path == "/":
            with open(PAGE, encoding="utf-8") as f:
                body = f.read().replace("__TOKEN__", TOKEN).replace("__LANGS__", json.dumps(i18n.LANGUAGES, ensure_ascii=False)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")  # no site may frame the page and borrow its buttons
            self.end_headers()
            return self.wfile.write(body)
        if url.path in ("/favicon.svg", "/favicon.ico"):
            with open(ICON, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            return self.wfile.write(body)
        if not url.path.startswith("/api/"):
            return self.send_json(404, {"error": "not found"})
        if not self.token_ok():
            return self.send_json(403, {"error": "bad token"})
        try:
            if url.path == "/api/sessions":
                rows, meta = rebuild()
                return self.send_json(200, {"sessions": list(rows.values()), "meta": meta})
            if url.path == "/api/goals":
                return self.send_json(200, goals_snapshot())
            if url.path == "/api/locale":
                code = query.get("lang", [""])[0]
                if code not in i18n.CATALOGUED:
                    return self.send_json(404, {"error": "no such language"})
                return self.send_json(200, i18n.load(code))
            if url.path == "/api/search":
                return self.send_json(200, search(query.get("q", [""])[0], full=query.get("full", ["0"])[0] == "1"))
            parts = url.path.split("/")  # ["", "api", "session", "<id>", "export"]
            if len(parts) == 5 and parts[:3] == ["", "api", "session"] and parts[4] == "export":
                row = get_row(parts[3])
                fmt = query.get("format", ["md"])[0]
                if fmt == "html":
                    return self.send_download(si.export_html(row["path"], row, LANG.code), si.export_filename(row, "html"),
                                              "text/html")
                if fmt != "md":
                    raise ActionError(T("unknown export format"))
                return self.send_download(si.export_markdown(row["path"], row, LANG.code), si.export_filename(row))
            if url.path.startswith("/api/session/"):
                row = get_row(url.path.rsplit("/", 1)[1])
                before = query.get("before", [None])[0]
                limit = max(1, min(int(query.get("limit", [150])[0]), 5000))
                terms = si.parse_query(query.get("find", [""])[0])  # the search that led here: load and report its hit
                data = si.read_session_transcript(row, before=int(before) if before else None, limit=limit, terms=terms)
                return self.send_json(200, data)
        except ActionError as e:
            return self.send_json(400, {"error": str(e)})
        except Exception as e:  # show the cause on the page instead of a dropped connection
            return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        LANG.code = i18n.code_of(self.headers.get("X-Lang"))
        if not self.host_ok() or not self.token_ok():
            return self.send_json(403, {"error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/goals":
                return self.send_json(200, goals_action(body))
            if self.path in ("/api/hide", "/api/unhide"):
                ids = body.get("ids")
                if not isinstance(ids, list):
                    raise ActionError(T("an ids list is required"))
                message, changed = set_hidden(ids, self.path == "/api/hide", bool(body.get("desktop")), body.get("undo"))
                return self.send_json(200, {"message": message, "changed": changed})
            if self.path == "/api/desktop-adopt-many":
                ids = body.get("ids")
                if not isinstance(ids, list):
                    raise ActionError(T("an ids list is required"))
                return self.send_json(200, {"message": adopt_many(ids, body.get("account"), bool(body.get("confirm")))})
            if self.path == "/api/color":
                ids = body.get("ids")
                if not isinstance(ids, list):
                    raise ActionError(T("an ids list is required"))
                return self.send_json(200, {"message": set_color(ids, body.get("color"))})
            if self.path == "/api/thread-link":
                return self.send_json(200, {"session": thread_session(body.get("path"))})
            row = get_row(str(body.get("id")))
            with State.lock:
                meta = State.meta
            if self.path == "/api/open-terminal":
                if row.get("source") == "codex":
                    now = codex.other_login(row)
                    warning = mismatch(row, {"org": None, "label": now}, "Codex") if now else None
                elif row.get("source") in si.OTHER_SOURCES:
                    warning = None
                else:
                    warning = mismatch(row, meta.get("cli"), T("console claude"))
                action = open_terminal
            elif self.path == "/api/open-app":
                return self.send_json(200, {"message": open_app(row, str(body.get("target") or ""))})
            elif self.path == "/api/open-file":
                return self.send_json(200, {"message": open_file(row, body.get("path"))})
            elif self.path == "/api/desktop-adopt":
                if row.get("source", "claude") != "claude":
                    raise ActionError(T("not a Claude Code session"))
                dest = adopt_target(meta, body.get("account"))
                warning = adopt_warning(row, dest)
                action = lambda r: adopt(r, dest)  # noqa: E731
            else:
                return self.send_json(404, {"error": "not found"})
            if warning and not body.get("confirm"):
                return self.send_json(409, {"warning": warning})
            self.send_json(200, {"message": action(row)})
        except NeedsConfirm as e:
            self.send_json(409, {"warning": str(e)})
        except ActionError as e:
            self.send_json(400, {"error": str(e)})
        except Exception as e:
            self.send_json(500, {"error": f"{type(e).__name__}: {e}"})


class Server(http.server.ThreadingHTTPServer):
    # on Windows SO_REUSEADDR lets a second process bind a port that is in use; we want the error
    allow_reuse_address = False
    daemon_threads = True


def already_running(port):
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/ping", timeout=2) as r:
            return json.load(r).get("app") == SIGNATURE
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    url = f"http://{HOST}:{args.port}/"
    try:
        server = Server((HOST, args.port), Handler)
    except OSError:
        if already_running(args.port):
            print(f"Already running: {url}")
            if not args.no_open:
                webbrowser.open(url)
            return 0
        print(f"Port {args.port} is taken by another program; choose another one with --port", file=sys.stderr)
        return 1
    rebuild()
    State.pool = concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 2))
    # start the workers now so the first full-text search does not pay for it
    threading.Thread(target=lambda: list(State.pool.map(abs, range(64))), daemon=True).start()
    print(f"Session Browser: {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    State.pool.shutdown(wait=False, cancel_futures=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
