"""The Stop hook: put the session in the worker's inbox and start the worker if none runs.

Registered in ~/.claude/settings.json under hooks.Stop (async) as the base uv pythonw running
~/.claude/hooks/goals_stop.py, a copy of hooks/goals_stop.py of this repo: it lives outside the repo so that a
checkout without this package costs a line in hook.log, not an error after every turn (`goals hook-stop` does the
same from the console). It runs after every turn of every Claude session in every app, so it must be quick and
quiet: no session index scan, no model, nothing printed, exit 0 whatever happens (errors go to hook.log).

Claude passes JSON on stdin: session_id, transcript_path, cwd, hook_event_name, stop_hook_active. A session
without a transcript file is skipped: that is the classifier's own `claude -p --no-session-persistence` (which
also runs with hooks off) and any other run that saves nothing.
"""
import json
import os
import re
import sys
import time

# subprocess and traceback are imported where used: every millisecond here is paid after every turn

CREATE_NO_WINDOW = 0x08000000  # a hidden console; `claude -p` children of the worker inherit it, no window pops up
CREATE_NEW_PROCESS_GROUP = 0x00000200  # Ctrl+C in the console that started Claude does not reach the worker
CREATE_BREAKAWAY_FROM_JOB = 0x01000000  # the worker outlives the hook even if the app kills the hook's job
DETACHED_PROCESS = 0x00000008  # not used: a console-less worker would make each `claude -p` open a console window
SID_RX = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,99}")
LOG_MAX = 256 * 1024
PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def parse(raw):
    """{"session_id", "path", "cwd"} from the hook's stdin, or None when there is nothing to queue."""
    try:
        d = json.loads(raw)
    except ValueError:  # also UnicodeDecodeError
        return None
    if not isinstance(d, dict):
        return None
    sid, path, cwd = d.get("session_id"), d.get("transcript_path"), d.get("cwd")
    if not isinstance(sid, str) or not SID_RX.fullmatch(sid):
        return None
    if not isinstance(path, str) or not path.endswith(".jsonl") or not os.path.isfile(path):
        return None
    return {"session_id": sid, "path": path, "cwd": cwd if isinstance(cwd, str) else None}


def handle(raw, store, spawn=None, now=time.time):
    """Put the session in the inbox (a new Stop replaces its entry: new turn, fresh tries) and start a worker if
    none runs. No lock is taken: a busy or abandoned queue cannot make this Stop wait or lose its entry."""
    from .worker import worker_running
    item = parse(raw)
    if item is None:
        return "skipped"
    sid = item.pop("session_id")
    item["at"] = int(now() * 1000)
    store.put_inbox(sid, item)
    # checked after the entry is written: a worker looks at the inbox again after letting go of its lock, so
    # either it takes this entry or this check finds the lock free and starts a new one
    if worker_running(store.worker_lock_path):
        return "queued"
    (spawn or spawn_worker)(store.root)
    return "queued, worker started"


WORKER_BOOT = """\
import sys
sys.path.append({parent!r})  # after the standard library: a file in the repo root never shadows a stdlib module
try:
    from sessionbrowser.goals.worker import main
except BaseException as e:  # a checkout without the package: its stderr goes nowhere, so say it in worker.log
    import os, time
    try:
        with open(os.path.join(sys.argv[-1], "worker.log"), "ab") as f:
            f.write(f"{{time.strftime('%Y-%m-%d %H:%M:%S')}} [{{os.getpid()}}] the worker did not load: "
                    f"{{type(e).__name__}}: {{e}}\\n".encode("utf-8", "replace"))
    except OSError:
        pass
    sys.exit(0)
sys.exit(main(sys.argv[1:]))
"""


def worker_command(root, exe=None):
    """An isolated python (-I: no current folder or PYTHON* variables on the path) that finds the package by its
    own location. pythonw.exe is swapped for python.exe: see CREATE_NO_WINDOW."""
    exe = exe or sys.executable
    folder, name = os.path.split(exe)
    if name.lower() == "pythonw.exe" and os.path.isfile(os.path.join(folder, "python.exe")):
        exe = os.path.join(folder, "python.exe")
    return [exe, "-I", "-c", WORKER_BOOT.format(parent=PACKAGE_PARENT), "--dir", root]


def spawn_worker(root):
    import subprocess
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
              cwd=root)
    cmd = worker_command(root)
    if os.name != "nt":
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(cmd, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **kw)
    except PermissionError:  # the job forbids breakaway; started inside it the worker may die with the app
        return subprocess.Popen(cmd, creationflags=flags, **kw)


def log(root, name, text):
    """Append a line to <root>/<name>; never raises (a hook must not fail because its log cannot be written)."""
    try:
        path = os.path.join(root, name)
        try:
            if os.path.getsize(path) > LOG_MAX:
                os.replace(path, path + ".1")
        except OSError:
            pass
        with open(path, "ab") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {text}\n".encode("utf-8", "replace"))
    except Exception:
        pass


def _read_stdin(stdin):
    if stdin is None:
        stdin = getattr(sys.stdin, "buffer", None)  # None under pythonw without a stdin handle
        if stdin is None or sys.stdin.isatty():
            return b""
    return stdin.read()


def main(stdin=None, root=None):
    root = root or os.environ.get("GOALS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "goals")
    try:
        from .store import Store
        handle(_read_stdin(stdin), Store(root))
    except BaseException:  # KeyboardInterrupt too: the turn must not end with an error from here
        log(root, "hook.log", _trace())
    return 0


def _trace():
    try:
        import traceback
        return traceback.format_exc().strip().replace("\n", "\n    ")
    except BaseException:
        return repr(sys.exc_info()[1])


if __name__ == "__main__":
    sys.exit(main())
