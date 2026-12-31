"""State and thread links of Claude Code / Antigravity / Codex sessions in the T3 Code app.

T3 Code keeps its threads in its own SQLite database (`~/.t3/userdata/statev2.sqlite`, `$T3_HOME` for another
place). A thread that runs a Claude, Antigravity or Codex session names it in `orchestration_v2_projection_provider_threads`
(`...native-thread:<session id>`); the thread's `payload_json` carries `settledOverride`, `settledAt`,
`snoozedUntil`, `archivedAt`, `projectId`, `branch` and `worktreePath`. We only read, through a read-only
connection (T3 keeps writing while we look), and never raise: a missing, locked or changed database means
"no T3 information", not a broken page.
"""
import json
import os
import re
import sqlite3
import time
from pathlib import Path

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
NATIVE = re.compile(r"native-thread:(" + UUID.pattern + ")$")
PROVIDER_FILTER = "(provider LIKE 'claudeAgent%' OR provider LIKE 'antigravity%' OR provider LIKE 'codex%')"
THREADS = "SELECT thread_id, updated_at, payload_json FROM orchestration_v2_projection_threads WHERE deleted_at IS NULL"
# every Claude, Antigravity and Codex provider instance (claudeAgent, claudeAgent_<other>, antigravity, codex, ...)
PROVIDER_THREADS = f"SELECT thread_id, provider, provider_thread_id FROM orchestration_v2_projection_provider_threads WHERE {PROVIDER_FILTER}"
ATTEMPTS = f"SELECT thread_id, provider, payload_json FROM orchestration_v2_projection_run_attempts WHERE {PROVIDER_FILTER}"


def default_path():
    home = os.environ.get("T3_HOME") or os.path.join(os.path.expanduser("~"), ".t3")
    return os.path.abspath(os.path.join(home, "userdata", "statev2.sqlite"))


def session_of_thread(thread_id, path=None):
    """The native session id a T3 thread runs, or None: no such thread, not started yet (T3 names it `pending`
    until the first run), or T3 cannot be read."""
    try:
        db = sqlite3.connect(Path(os.path.abspath(path or default_path())).as_uri() + "?mode=ro", uri=True, timeout=2)
    except (sqlite3.Error, ValueError, OSError):
        return None
    try:
        for (provider_thread,) in db.execute(
            f"SELECT provider_thread_id FROM orchestration_v2_projection_provider_threads WHERE thread_id = ? AND {PROVIDER_FILTER}",
            (thread_id,),
        ):
            m = NATIVE.search(provider_thread or "")
            if m:
                return m.group(1)
        # after the first run T3 can leave the provider thread "pending"; its run attempts carry the real session id
        found = None
        for (raw,) in db.execute(
            f"SELECT payload_json FROM orchestration_v2_projection_run_attempts WHERE thread_id = ? AND {PROVIDER_FILTER}",
            (thread_id,),
        ):
            try:
                native = json.loads(raw).get("nativeThreadId")
            except (TypeError, ValueError, AttributeError):
                continue
            if isinstance(native, str) and UUID.fullmatch(native):
                found = native
        return found
    except sqlite3.Error:
        return None
    finally:
        db.close()


def _iso_now():
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())


def state_of(payload, now):
    """The state T3's sidebar shows for a thread: archived, snoozed, settled or active. Settled means the override
    says so (a settledAt left from an import does not count: T3 itself ignores it); a snooze that is not a
    timestamp string is ignored."""
    if payload.get("archivedAt"):
        return "archived"
    snoozed = payload.get("snoozedUntil")
    if isinstance(snoozed, str) and snoozed > now:  # ISO UTC strings of one format compare like times
        return "snoozed"
    if payload.get("settledOverride") == "settled":
        return "settled"
    return "active"


SAFE_LINK_PART = re.compile(r"^[^\s/?#\\\x00-\x1f\x7f]+$")


def _opt_str(value):
    return value if isinstance(value, str) and value else None


def _t3_url(project_id, thread_id):
    if project_id and thread_id and SAFE_LINK_PART.match(project_id) and SAFE_LINK_PART.match(thread_id):
        return f"t3code://v2/{project_id}/{thread_id}"
    return None


def load_threads(path=None, now=None):
    """{native session id: info} for every Claude, Antigravity or Codex session a live T3 thread runs; {} when unreadable.

    Each info dict has: state, thread_id, project_id, t3_url, branch, worktree_path, provider."""
    now = now or _iso_now()
    try:
        db = sqlite3.connect(Path(os.path.abspath(path or default_path())).as_uri() + "?mode=ro", uri=True, timeout=2)
    except (sqlite3.Error, ValueError, OSError):
        return {}
    try:
        threads = {}  # thread id -> (updated_at, state, project_id, branch, worktree_path)
        for tid, updated, raw in db.execute(THREADS):
            try:
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    continue
                threads[tid] = (
                    updated or "",
                    state_of(payload, now),
                    _opt_str(payload.get("projectId")),
                    _opt_str(payload.get("branch")),
                    _opt_str(payload.get("worktreePath")),
                )
            except (TypeError, ValueError, AttributeError):
                continue  # one unreadable thread costs only itself
        pairs = []  # (thread id, provider, native session id)
        for tid, provider, provider_thread in db.execute(PROVIDER_THREADS):
            m = NATIVE.search(provider_thread or "")
            if m:
                pairs.append((tid, provider, m.group(1)))
        # a thread T3 started itself names its session only in the run's attempt (its provider thread is "pending")
        for tid, provider, raw in db.execute(ATTEMPTS):
            try:
                sid = json.loads(raw).get("nativeThreadId")
            except (TypeError, ValueError, AttributeError):
                continue
            if isinstance(sid, str) and UUID.fullmatch(sid):
                pairs.append((tid, provider, sid))
    except sqlite3.Error:
        return {}
    finally:
        db.close()

    def rank(entry):  # a session in several threads: a not-archived thread first (a duplicate archived later must
        return (entry[1] != "archived", entry[0])  # not hide the live one), then the most recently updated

    newest = {}  # session id -> (updated_at, state, project_id, branch, worktree_path, tid, provider)
    for tid, provider, sid in pairs:
        if tid in threads and (sid not in newest or rank(threads[tid]) > rank(newest[sid])):
            newest[sid] = (*threads[tid], tid, provider)
    out = {}
    for sid, (_, state, project_id, branch, worktree_path, tid, provider) in newest.items():
        out[sid] = {
            "state": state,
            "thread_id": tid,
            "project_id": project_id,
            "t3_url": _t3_url(project_id, tid),
            "branch": branch,
            "worktree_path": worktree_path,
            "provider": provider,
        }
    return out


def load_states(path=None, now=None):
    """{native session id: state} for every Claude, Antigravity or Codex session a live T3 thread runs; {} when unreadable."""
    return {sid: info["state"] for sid, info in load_threads(path, now=now).items()}
