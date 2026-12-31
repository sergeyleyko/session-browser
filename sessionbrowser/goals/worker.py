"""The background worker: classify the sessions the Stop hook queued once they have been quiet for a while.

Started detached by the hook (hook.spawn_worker) or by hand as `goals worker`. At most one runs per goals folder:
it holds an OS lock on worker.lock for its whole life, and the OS drops that lock when the process dies, however
it dies, so a lock left by a killed worker is never stale. A session is classified when its transcript has not
changed for IDLE_S and it changed since its last classification; a failed call is tried again later (RETRY_S,
doubling) up to MAX_TRIES, then the entry is parked for PARK_S, MAX_ROUNDS times. The hook writes into inbox/; the
worker merges it into queue.json. The worker exits when nothing active is left; a watchdog ends it if it stops
making progress. Log: worker.log in the goals folder.
"""
import os
import sys
import time

# light on purpose: the Stop hook imports this module for WorkerLock (argparse and traceback load in main)

IDLE_S = 15 * 60  # a session silent this long is taken as finished for now
POLL_S = 60  # the longest sleep between two looks at the queue
RETRY_S = 10 * 60  # wait before the second try after an error; doubles after each next one
MAX_TRIES = 3
PARK_S = 6 * 3600  # after MAX_TRIES failures in a row the entry rests this long, then a later worker tries again
MAX_ROUNDS = 3  # rounds of MAX_TRIES before it is dropped (left for `goals backfill`)
WORKER_WAIT = 10  # seconds the worker waits for the queue lock
WATCHDOG_S = 30 * 60  # no progress this long (one session takes at most the runner's 180 s) -> the worker exits


class WorkerLock:
    """An exclusive OS lock on one byte of the file, non-blocking. Another handle, even in the same process, is
    refused while it is held; the OS releases it when the holder exits or is killed."""

    def __init__(self, path):
        self.path = path
        self.fd = None

    @property
    def held(self):
        return self.fd is not None

    def acquire(self):
        if self.fd is not None:
            return True
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self.fd = fd
        return True

    def write_pid(self):
        """The holder's pid, for a person looking at the file (nothing reads it). Only the worker writes it: a
        hook probing the lock would leave its own short-lived pid there."""
        try:
            os.lseek(self.fd, 0, os.SEEK_SET)
            os.write(self.fd, f"{os.getpid():<12}".encode())
        except OSError:
            pass

    def release(self):
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            os.close(fd)


def worker_running(path):
    lock = WorkerLock(path)
    if lock.acquire():
        lock.release()
        return False
    return True


def _log(store, text):
    from .hook import log
    log(store.root, "worker.log", text)


def _scan(path):
    from ..session_index import scan_session
    return scan_session(path)


def _cli_org():
    from ..session_index import cli_current
    return (cli_current() or {}).get("org")


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _one(store, sid, item, runner, org_of, t, scan):
    """('wait', seconds) | ('done', what happened) | ('error', what happened) for one queued session."""
    from . import classify
    try:
        st = os.stat(item["path"])
    except (OSError, KeyError, TypeError):
        return "done", "no transcript"
    due = max(st.st_mtime + IDLE_S, _num(item.get("retry_at")))
    if t < due:
        return "wait", due - t
    # read now, not at the worker's start: it lives for hours and the console may have logged into another org
    cli_org = org_of()
    if not cli_org:
        return "error", "error: the console's account cannot be read (~/.claude.json)"
    key = [st.st_size, st.st_mtime_ns // 1_000_000]
    last = store.state().get(sid) or {}
    if last.get("key") == key and last.get("cli_org") == cli_org:
        return "done", "unchanged"
    row, applied = None, {}
    try:
        row = scan(item["path"])
        if not row.get("n_user"):
            return "done", "empty session"
        row.update(path=item["path"], size=key[0], mtime_ms=key[1])  # the key as load_index would give it
        res = classify.classify_session(store, row, runner, cli_org, applied=applied)
    except Exception as e:  # one bad transcript must not stop the queue
        if applied.get("result"):
            # this attempt's links are in (classify_session says so itself); only the last write failed, e.g.
            # classified.json behind a busy lock: asking the model again would only repeat the same links
            try:
                store.set_state(row["id"], {"key": key, "cli_org": cli_org, "result": applied["result"]})
            except Exception:
                pass
            return "done", f"links written, then an error: {type(e).__name__}: {e}"
        return "error", f"error: {type(e).__name__}: {e}"
    return ("error" if classify.failed(res) else "done"), res


def _active(item, t):
    """A parked entry (it failed MAX_TRIES times) does not keep the worker alive until its time comes."""
    return not item.get("parked") or _num(item.get("retry_at")) <= t


def _settle(store, sid, item, outcome, t):
    gave_up = []

    def change(q):
        # only _take changes the queue besides this, and it runs between passes: a Stop during the classification
        # waits in the inbox and replaces this entry at the next merge
        cur = q.get(sid)
        if cur is None:
            return
        tries = cur.get("tries", 0) + 1
        if outcome == "done":
            del q[sid]
        elif tries < MAX_TRIES:
            cur.pop("parked", None)
            cur.update(tries=tries, retry_at=t + RETRY_S * 2 ** (tries - 1))
        elif cur.get("rounds", 0) + 1 < MAX_ROUNDS:
            # parked, not dropped: a rate limit or a logged-out console lasts longer than three tries; a worker
            # started by some later Stop takes it again when its time comes
            cur.update(tries=0, rounds=cur.get("rounds", 0) + 1, parked=True, retry_at=t + PARK_S)
        else:
            del q[sid]
            gave_up.append(sid)
    store.change_queue(change, wait=WORKER_WAIT)
    if gave_up:
        _log(store, f"{sid[:8]} failed after {MAX_ROUNDS} rounds of tries: left for goals backfill")


def _take(store, lock, now):
    """Merge the inbox into the queue and, if nothing is active, let go of the worker lock. Returns the active
    entries. A newer inbox entry replaces the queued one whole (a new turn starts its tries afresh); one that is not
    newer is a file a crashed take left aside, already merged, and must not reset the tries. The inbox files are
    removed only after queue.json is written."""
    entries, taken = store.take_inbox()
    active = {}

    def change(q):
        for sid, item in entries.items():
            if sid not in q or _num(item.get("at")) > _num(q[sid].get("at")):
                q[sid] = item
        t = now()
        active.update({k: v for k, v in q.items() if _active(v, t)})
    store.change_queue(change, wait=WORKER_WAIT)
    store.drop_taken(taken)
    if not active:
        lock.release()
    return active


def run(store, runner, org_of, lock, now=time.time, sleep=time.sleep, scan=_scan):
    """Work through the queue until nothing active is left, then release `lock`. org_of() gives the organisation
    the console `claude` is logged into, read again for every session."""
    while True:
        beat()
        q = _take(store, lock, now)
        if not q:
            # a Stop that wrote its entry after the merge above saw the lock still held and started nobody
            if store.inbox_waiting() and lock.acquire():
                continue
            _log(store, "the queue is empty, the worker exits")
            return
        waits, worked = [], False
        for sid, item in sorted(q.items(), key=lambda kv: _num(kv[1].get("at"))):
            beat()
            t = now()
            outcome, what = _one(store, sid, item, runner, org_of, t, scan)
            if outcome == "wait":
                waits.append(what)
                continue
            worked = True
            _settle(store, sid, item, outcome, t)
            _log(store, f"{sid[:8]} {what}")
        if not worked:
            sleep(min(POLL_S, max(1, min(waits))))


_beat = [time.monotonic()]


def beat():
    _beat[0] = time.monotonic()


def watchdog(store, limit=None, every=60, clock=time.monotonic, sleep=time.sleep, exit=os._exit):
    """A worker that stops making progress (a `claude -p` that never returns, a pipe nobody closes) would hold
    worker.lock for ever, and no Stop would start another. Exit hard instead; the OS drops the lock, and the
    `claude -p` tree being waited for is killed first (it would outlive the worker on Windows).
    The clock runs on while the machine sleeps: when the watchdog's own sleep took far longer than asked, the
    machine was asleep, and the count starts again instead of ending a healthy worker."""
    from .classify import kill_running
    limit = limit or WATCHDOG_S
    while True:
        before = clock()
        sleep(every)
        after = clock()
        if after - before > every * 3 + 30:
            _beat[0] = after
            continue
        if after - _beat[0] > limit:
            _log(store, f"the worker has not moved for {limit} s: exit, the next Stop starts a new one")
            kill_running()
            exit(3)
            return


def main(argv=None):
    import argparse
    import traceback
    ap = argparse.ArgumentParser(prog="goals worker", description=__doc__)
    ap.add_argument("--dir", help="goals folder (default ~/.claude/goals or $GOALS_DIR)")
    args = ap.parse_args(argv)
    from . import classify
    from .store import Store
    store = Store(args.dir)
    lock = WorkerLock(store.worker_lock_path)
    if not lock.acquire():
        if sys.stderr:  # None when started detached
            print(f"the worker is already running ({store.worker_lock_path})", file=sys.stderr)
        return 0
    try:
        import threading
        lock.write_pid()
        _log(store, "worker started")
        beat()
        threading.Thread(target=watchdog, args=(store,), daemon=True).start()
        run(store, classify.claude_runner, _cli_org, lock)
    except BaseException:
        _log(store, traceback.format_exc().strip().replace("\n", "\n    "))
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
