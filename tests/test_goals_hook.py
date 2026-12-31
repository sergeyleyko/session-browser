"""Tests for automatic attachment: the Stop hook (goals/hook.py) and the background worker (goals/worker.py).

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_goals_hook.py
Nothing here calls the real model or touches ~/.claude/goals: every store is a temp folder, every runner a fake.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from sessionbrowser.goals import classify as cl
from sessionbrowser.goals import hook
from sessionbrowser.goals import store as gs
from goals_testutil import write_rules
from sessionbrowser.goals import worker as wk

ORG = "aaaaaaaa-0000-0000-0000-000000000001"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SID1 = "11111111-1111-1111-1111-111111111111"
SID2 = "22222222-2222-2222-2222-222222222222"


def answer(node="search", conf=0.9):
    return {"skip": False, "new_node": None, "links": [
        {"node_id": node, "role": "main", "summary": "s", "criteria_done": [], "progress_estimate": None,
         "confidence": conf}]}


class _Done(Exception):
    pass


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class FakeModel:
    def __init__(self, *answers):
        self.answers = list(answers) or [answer()]
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a, 0.001


class Clock:
    """now() and sleep() for the worker: sleeping moves the clock, nothing waits for real."""
    def __init__(self, t):
        self.t = t
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s
        if len(self.slept) > 10_000:  # a worker that never stops would hang the test (and the mutation run)
            raise RuntimeError("the worker does not stop")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = write_rules(gs.Store(os.path.join(self.tmp, "goals")))
        with self.store.edit() as g:
            g.add_node("Income", side="shared", kind="area", node_id="income")
            g.add_node("Shop search", side="work", node_id="search", parents=["income"])

    def transcript(self, sid=SID1, org=ORG, texts=("do the task",), cwd="D:\\work\\app", age_s=3600):
        path = os.path.join(self.tmp, "projects", "slug", sid + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lines = [{"type": "session-owner", "accountUuid": "acc", "organizationUuid": org}] if org else []
        lines.append({"type": "system", "subtype": "init", "cwd": cwd})  # a folder even with no messages
        for i, text in enumerate(texts):
            lines.append({"type": "user", "message": {"role": "user", "content": text}, "cwd": cwd,
                          "entrypoint": "cli", "timestamp": "2026-11-20T10:00:00.000Z"})
            lines.append({"type": "assistant", "timestamp": "2026-11-20T10:01:00.000Z", "message": {
                "id": f"m{i}", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "done"}],
                "usage": {"output_tokens": 10}}})
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            for d in lines:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
        self.age(path, age_s)
        return path

    @staticmethod
    def age(path, age_s):
        t = int(time.time()) - age_s  # whole seconds: the threshold arithmetic in the tests stays exact
        os.utime(path, (t, t))
        return t

    def payload(self, path, sid=SID1, **extra):
        return json.dumps({"session_id": sid, "transcript_path": path, "cwd": "D:\\work\\app",
                           "hook_event_name": "Stop", "stop_hook_active": False, **extra}).encode("utf-8")

    def links(self):
        return {(l["session_id"], l["node_id"]): l for l in self.store.links()}

    def hold_worker_lock(self):
        lock = wk.WorkerLock(self.store.worker_lock_path)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        return lock


# ---------------------------------------------------------------- hook


class HookParseTest(Base):
    def test_good_payload(self):
        path = self.transcript()
        self.assertEqual(hook.parse(self.payload(path)), {"session_id": SID1, "path": path, "cwd": "D:\\work\\app"})

    def test_bad_or_empty_input_is_ignored(self):
        path = self.transcript()
        for raw in (b"", b"   ", b"{", b"null", b"[]", b'"x"', b"\xff\xfe\x00", json.dumps({"session_id": SID1}).encode(),
                    json.dumps({"transcript_path": path}).encode(),
                    json.dumps({"session_id": 5, "transcript_path": path}).encode(),
                    json.dumps({"session_id": SID1, "transcript_path": 5}).encode()):
            self.assertIsNone(hook.parse(raw), raw)

    def test_odd_session_id_is_ignored(self):
        path = self.transcript()
        for sid in ("../x", "a/b", "", "a" * 200, "x y"):
            self.assertIsNone(hook.parse(self.payload(path, sid=sid)), sid)

    def test_session_without_transcript_is_ignored(self):
        """`claude -p --no-session-persistence` (the classifier's own call) has no transcript file."""
        missing = os.path.join(self.tmp, "projects", "slug", SID1 + ".jsonl")
        self.assertIsNone(hook.parse(self.payload(missing)))
        folder = os.path.join(self.tmp, "dir.jsonl")
        os.makedirs(folder)
        self.assertIsNone(hook.parse(self.payload(folder)))
        other = os.path.join(self.tmp, "notes.txt")
        open(other, "w").close()
        self.assertIsNone(hook.parse(self.payload(other)))


class HookQueueTest(Base):
    def test_enqueue_and_start_worker(self):
        path = self.transcript()
        spawned = []
        res = hook.handle(self.payload(path), self.store, spawn=spawned.append, now=lambda: 1000.5)
        self.assertEqual(spawned, [self.store.root])
        self.assertIn("worker started", res)
        self.assertEqual(self.store.inbox(), {SID1: {"path": path, "cwd": "D:\\work\\app", "at": 1000500}})
        self.assertFalse(os.path.exists(self.store.queue_path))  # the queue is the worker's

    def test_second_stop_replaces_entry_and_keeps_others(self):
        p1, p2 = self.transcript(SID1), self.transcript(SID2)
        hook.handle(self.payload(p1, SID1), self.store, spawn=lambda r: None, now=lambda: 1.0)
        hook.handle(self.payload(p2, SID2), self.store, spawn=lambda r: None, now=lambda: 2.0)
        hook.handle(self.payload(p1, SID1), self.store, spawn=lambda r: None, now=lambda: 3.0)
        q = self.store.inbox()
        self.assertEqual(q[SID1], {"path": p1, "cwd": "D:\\work\\app", "at": 3000})
        self.assertEqual(q[SID2]["at"], 2000)

    def test_ignored_payload_changes_nothing(self):
        spawned = []
        self.assertEqual(hook.handle(b"garbage", self.store, spawn=spawned.append), "skipped")
        self.assertEqual(spawned, [])
        self.assertEqual(self.store.inbox(), {})

    def test_worker_already_running_is_not_started_again(self):
        self.hold_worker_lock()
        spawned = []
        res = hook.handle(self.payload(self.transcript()), self.store, spawn=spawned.append)
        self.assertEqual(spawned, [])
        self.assertEqual(res, "queued")
        self.assertIn(SID1, self.store.inbox())

    def test_lock_file_left_by_a_finished_worker_does_not_count(self):
        lock = wk.WorkerLock(self.store.worker_lock_path)
        self.assertTrue(lock.acquire())
        lock.release()
        with open(self.store.worker_lock_path, "w") as f:
            f.write("99999999")  # a pid nobody has
        spawned = []
        hook.handle(self.payload(self.transcript()), self.store, spawn=spawned.append)
        self.assertEqual(spawned, [self.store.root])

    def test_lock_of_a_killed_worker_is_free(self):
        """A worker killed hard (no finally ran) leaves its lock file; the OS drops the lock with the process."""
        code = textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {REPO!r})
            from sessionbrowser.goals import worker
            lock = worker.WorkerLock({self.store.worker_lock_path!r})
            assert lock.acquire()
            print("held", flush=True)
            time.sleep(60)
        """)
        p = subprocess.Popen([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             encoding="utf-8")
        try:
            self.assertEqual(p.stdout.readline().strip(), "held")
            self.assertTrue(wk.worker_running(self.store.worker_lock_path))
            p.kill()
            p.wait(10)
        finally:
            p.stdout.close()
        deadline = time.time() + 5
        while wk.worker_running(self.store.worker_lock_path) and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(wk.worker_running(self.store.worker_lock_path))
        self.assertTrue(os.path.exists(self.store.worker_lock_path))
        lock = wk.WorkerLock(self.store.worker_lock_path)
        self.assertTrue(lock.acquire())
        lock.release()

    def test_busy_locks_do_not_hold_the_hook(self):
        """A hook that waited for a busy (or abandoned) queue.lock and gave up lost the last turn."""
        with self.store._lock(1), self.store.queue_lock(1):  # graph and queue both busy
            t = time.time()
            res = hook.handle(self.payload(self.transcript()), self.store, spawn=lambda r: None)
            self.assertLess(time.time() - t, 0.5)
        self.assertIn("queued", res)
        self.assertIn(SID1, self.store.inbox())

    def test_queue_lock_left_by_a_killed_worker_is_broken_soon(self):
        with open(self.store.queue_lock_path, "w") as f:
            f.write("dead")
        t = time.time() - gs.QUEUE_STALE - 1
        os.utime(self.store.queue_lock_path, (t, t))
        self.store.change_queue(lambda q: q.update(x={"at": 1}), wait=0.2)
        self.assertIn("x", self.store.queue())

    def test_queue_lock_held_briefly_is_not_broken(self):
        with self.store.queue_lock(1):
            t = time.time() - 5  # a slow but live writer
            os.utime(self.store.queue_lock_path, (t, t))
            with self.assertRaises(gs.GoalError):
                self.store.change_queue(lambda q: None, wait=0.2)

    def test_inbox_take(self):
        p1 = self.transcript(SID1)
        self.store.put_inbox(SID1, {"path": p1, "at": 5})
        self.store.put_inbox(SID2, {"path": "x", "at": 1})
        os.makedirs(self.store.inbox_dir, exist_ok=True)
        aside = os.path.join(self.store.inbox_dir, SID1 + ".json.dead.taking")  # left by a killed worker
        with open(aside, "w") as f:
            json.dump({"path": p1, "at": 3}, f)
        for name, age in (("x.json.1.2.tmp", 7200), ("y.json.1.2.tmp", 60)):  # a hook killed mid-write
            open(os.path.join(self.store.inbox_dir, name), "w").close()
            t = time.time() - age
            os.utime(os.path.join(self.store.inbox_dir, name), (t, t))
        with open(os.path.join(self.store.inbox_dir, "bad.json"), "w") as f:
            f.write("{")
        self.assertTrue(self.store.inbox_waiting())
        got, taken = self.store.take_inbox()
        self.assertEqual(got, {SID1: {"path": p1, "at": 5}, SID2: {"path": "x", "at": 1}})  # the newer one wins
        self.assertTrue(self.store.inbox_waiting())  # set aside, not gone: removed only after the queue is written
        self.store.drop_taken(taken)
        self.assertEqual(sorted(os.listdir(self.store.inbox_dir)), ["y.json.1.2.tmp"])
        self.assertFalse(self.store.inbox_waiting())

    def test_failed_queue_write_keeps_the_inbox(self):
        """The inbox files were deleted before queue.json was written; a failed write lost the turn."""
        self.store.put_inbox(SID1, {"path": "x", "at": 1})
        lock = self.hold_worker_lock()
        real = gs._write_bytes

        def write(path, data):
            if path == self.store.queue_path:
                raise PermissionError("busy")
            return real(path, data)
        with mock.patch.object(gs, "_write_bytes", write), self.assertRaises(PermissionError):
            wk._take(self.store, lock, time.time)
        self.assertEqual(self.store.queue(), {})
        got, _ = self.store.take_inbox()
        self.assertEqual(got, {SID1: {"path": "x", "at": 1}})

    def test_unreadable_inbox_file_stays(self):
        self.store.put_inbox(SID1, {"path": "x", "at": 1})
        real = gs._read_bytes

        def read(path):
            if ".taking" in path:
                raise PermissionError("busy")
            return real(path)
        with mock.patch.object(gs, "_read_bytes", read):
            got, taken = self.store.take_inbox()
        self.assertEqual((got, taken), ({}, []))
        self.assertEqual(self.store.take_inbox()[0], {SID1: {"path": "x", "at": 1}})

    def test_leftover_of_a_crashed_take_does_not_reset_tries(self):
        lock = self.hold_worker_lock()
        self.store.change_queue(lambda q: q.__setitem__(SID1, {"path": "x", "at": 5, "tries": 2, "retry_at": 1}))
        os.makedirs(self.store.inbox_dir, exist_ok=True)
        with open(os.path.join(self.store.inbox_dir, SID1 + ".json.dead.taking"), "w") as f:
            json.dump({"path": "x", "at": 5}, f)  # merged once already, its removal did not happen
        wk._take(self.store, lock, time.time)
        self.assertEqual(self.store.queue()[SID1]["tries"], 2)
        self.assertFalse(self.store.inbox_waiting())

    def test_stop_while_taking_is_not_lost(self):
        """The inbox file is renamed aside before it is read: a Stop writing the same session meanwhile makes a
        new file instead of being deleted unread."""
        self.store.put_inbox(SID1, {"path": "x", "at": 1})
        real = gs._read_bytes

        def read(path):
            if ".taking" in path:
                self.store.put_inbox(SID1, {"path": "x", "at": 2})  # the hook, right now
            return real(path)
        with mock.patch.object(gs, "_read_bytes", read):
            self.assertEqual(self.store.take_inbox()[0][SID1]["at"], 1)
        self.assertEqual(self.store.inbox(), {SID1: {"path": "x", "at": 2}})

    def test_queue_without_change_is_not_written(self):
        self.store.change_queue(lambda q: None)
        self.assertFalse(os.path.exists(self.store.queue_path))

    def test_broken_queue_file_reads_as_empty_and_bad_entries_are_dropped(self):
        for raw in (b"{", b"[1, 2]", b"\xff"):
            with open(self.store.queue_path, "wb") as f:
                f.write(raw)
            self.assertEqual(self.store.queue(), {}, raw)
        with open(self.store.queue_path, "w", encoding="utf-8") as f:
            json.dump({"a": {"path": "x", "at": 1}, "b": 5, "c": None}, f)
        self.assertEqual(self.store.queue(), {"a": {"path": "x", "at": 1}})

    def test_probe_does_not_overwrite_the_workers_pid(self):
        """The hook's probe wrote its own (short-lived) pid into worker.lock."""
        lock = wk.WorkerLock(self.store.worker_lock_path)
        self.assertTrue(lock.acquire())
        lock.write_pid()
        lock.release()
        self.assertEqual(read_text(self.store.worker_lock_path).strip(), str(os.getpid()))
        with open(self.store.worker_lock_path, "w") as f:
            f.write("424242")  # the worker's pid, not this process's: a probe writing its own would change it
        self.assertFalse(wk.worker_running(self.store.worker_lock_path))
        self.assertEqual(read_text(self.store.worker_lock_path), "424242")


class HookNeverRaisesTest(Base):
    def run_main(self, raw, **patches):
        log = os.path.join(self.store.root, "hook.log")
        with mock.patch.dict(os.environ, {"GOALS_DIR": self.store.root}):
            with contextlib_patches(patches):
                rc = hook.main(stdin=io.BytesIO(raw))
        return rc, (read_text(log) if os.path.isfile(log) else "")

    def test_garbage_is_exit_0_and_silent(self):
        rc, log = self.run_main(b"\xff not json")
        self.assertEqual(rc, 0)
        self.assertEqual(log, "")

    def test_exception_inside_is_logged_not_raised(self):
        rc, log = self.run_main(self.payload(self.transcript()),
                                handle=mock.patch.object(hook, "handle", side_effect=RuntimeError("kaboom")))
        self.assertEqual(rc, 0)
        self.assertIn("RuntimeError", log)
        self.assertIn("kaboom", log)

    def test_the_log_keeps_letters_of_any_alphabet(self):
        # Cyrillic on purpose: an error may quote a path or a title in it
        _, log = self.run_main(self.payload(self.transcript()),
                               handle=mock.patch.object(hook, "handle", side_effect=RuntimeError("нет папки")))
        self.assertIn("нет папки", log)

    def test_spawn_failure_is_logged_and_entry_kept(self):
        rc, log = self.run_main(self.payload(self.transcript()),
                                spawn=mock.patch.object(hook, "spawn_worker", side_effect=OSError("no python here")))
        self.assertEqual(rc, 0)
        self.assertIn("no python here", log)
        self.assertIn(SID1, self.store.inbox())

    def test_log_that_cannot_be_written_is_not_an_error(self):
        os.makedirs(os.path.join(self.store.root, "hook.log"))  # a folder where the log should be
        rc, _ = self.run_main(b"{}", handle=mock.patch.object(hook, "handle", side_effect=RuntimeError("x")))
        self.assertEqual(rc, 0)

    def test_base_exceptions_too(self):
        try:
            rc, log = self.run_main(b"{}", handle=mock.patch.object(hook, "handle", side_effect=KeyboardInterrupt()))
        except KeyboardInterrupt:
            self.fail("KeyboardInterrupt escaped the hook")
        self.assertEqual(rc, 0)
        self.assertIn("KeyboardInterrupt", log)

    def test_log_is_rotated(self):
        with mock.patch.object(hook, "LOG_MAX", 50):
            for i in range(3):
                hook.log(self.store.root, "hook.log", f"entry {i} " + "x" * 40)
        self.assertIn("entry 2", read_text(os.path.join(self.store.root, "hook.log")))
        self.assertNotIn("entry 1", read_text(os.path.join(self.store.root, "hook.log")))
        self.assertIn("entry 1", read_text(os.path.join(self.store.root, "hook.log.1")))

    def test_terminal_stdin_is_not_read(self):
        stdin = mock.Mock(isatty=lambda: True)
        stdin.buffer.read.side_effect = AssertionError("would wait for a person to type")
        with mock.patch.dict(os.environ, {"GOALS_DIR": self.store.root}), mock.patch.object(sys, "stdin", stdin):
            self.assertEqual(hook.main(), 0)
        self.assertFalse(os.path.exists(os.path.join(self.store.root, "hook.log")))

    def test_no_stdin(self):
        with mock.patch.dict(os.environ, {"GOALS_DIR": self.store.root}), mock.patch.object(sys, "stdin", None):
            self.assertEqual(hook.main(), 0)


class contextlib_patches:
    def __init__(self, patches):
        self.patches = list(patches.values())

    def __enter__(self):
        for p in self.patches:
            p.start()

    def __exit__(self, *a):
        for p in reversed(self.patches):
            p.stop()


class SpawnTest(unittest.TestCase):
    def test_detached_hidden_and_without_job(self):
        with mock.patch.object(subprocess, "Popen") as popen:
            hook.spawn_worker("X:/goals")
        kw = popen.call_args.kwargs
        self.assertEqual(popen.call_args.args[0], hook.worker_command("X:/goals"))
        for k in ("stdin", "stdout", "stderr"):
            self.assertIs(kw[k], subprocess.DEVNULL)
        self.assertTrue(kw["close_fds"])
        self.assertEqual(kw["cwd"], "X:/goals")  # not the session's folder: a worker lives for hours
        if os.name == "nt":
            flags = kw["creationflags"]
            for f in (hook.CREATE_NO_WINDOW, hook.CREATE_NEW_PROCESS_GROUP, hook.CREATE_BREAKAWAY_FROM_JOB):
                self.assertTrue(flags & f, hex(f))
            self.assertFalse(flags & hook.DETACHED_PROCESS)  # a console-less worker would pop a window per claude -p

    def test_job_without_breakaway_falls_back(self):
        if os.name != "nt":
            self.skipTest("Windows job objects")
        with mock.patch.object(subprocess, "Popen", side_effect=[PermissionError("access denied"), mock.Mock()]) as popen:
            hook.spawn_worker("X:/goals")
        self.assertEqual(popen.call_count, 2)
        self.assertFalse(popen.call_args.kwargs["creationflags"] & hook.CREATE_BREAKAWAY_FROM_JOB)
        self.assertTrue(popen.call_args.kwargs["creationflags"] & hook.CREATE_NO_WINDOW)

    def test_worker_runs_with_a_console_python(self):
        cmd = hook.worker_command("X:/goals", exe="C:/venv/Scripts/pythonw.exe")
        self.assertEqual(os.path.basename(cmd[0]).lower(), "pythonw.exe")  # no sibling python.exe here
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        for name in ("python.exe", "pythonw.exe"):
            open(os.path.join(d, name), "w").close()
        cmd = hook.worker_command("X:/goals", exe=os.path.join(d, "pythonw.exe"))
        self.assertEqual(cmd[0], os.path.join(d, "python.exe"))
        self.assertIn("-I", cmd)
        self.assertEqual(cmd[-2:], ["--dir", "X:/goals"])

    def test_worker_that_cannot_load_logs_it(self):
        """On a branch without the package the worker died silently (its stderr is DEVNULL)."""
        d, empty = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        with mock.patch.object(hook, "PACKAGE_PARENT", empty):
            cmd = hook.worker_command(d, exe=sys.executable)
        r = subprocess.run(cmd, cwd=d, capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, "the boot let the import error out")  # not r.stderr: see below
        # assertTrue, not assertIn: assertIn prints the whole log on failure, the log names the error class, and the
        # mutation runner reads that name in its output as "the code does not load"
        logged = "] the worker did not load: " in read_text(os.path.join(d, "worker.log"))
        self.assertTrue(logged, "worker.log has no line saying that the worker did not load")

    def test_loader_without_goals_repo_logs_and_exits_quietly(self):
        loader = os.path.join(REPO, "hooks", "goals_stop.py")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != "GOALS_REPO"}
        env["GOALS_DIR"] = os.path.join(d, "goals")
        r = subprocess.run([sys.executable, "-I", loader], input=b"{}", capture_output=True, env=env, timeout=60)
        self.assertEqual((r.returncode, len(r.stderr)), (0, 0))
        self.assertIn("GOALS_REPO", read_text(os.path.join(d, "goals", "hook.log")))

    def test_loader_that_cannot_write_its_log_still_exits_quietly(self):
        """It runs after every turn of every session: with nowhere to log to it must stay silent, not fail."""
        loader = os.path.join(REPO, "hooks", "goals_stop.py")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        blocker = os.path.join(d, "a-file")
        open(blocker, "w").close()
        env = {k: v for k, v in os.environ.items() if k != "GOALS_REPO"}
        env["GOALS_DIR"] = os.path.join(blocker, "goals")  # a folder inside a file cannot be made
        r = subprocess.run([sys.executable, "-I", loader], input=b"{}", capture_output=True, env=env, timeout=60)
        self.assertEqual((r.returncode, r.stderr, r.stdout), (0, b"", b""))

    def test_loader_outside_the_repo(self):
        """hooks/goals_stop.py is what settings.json runs: a missing package is a line in hook.log and exit 0;
        the real package queues the session."""
        loader = os.path.join(REPO, "hooks", "goals_stop.py")
        d, empty = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        goals = os.path.join(d, "goals")
        env = dict(os.environ, GOALS_DIR=goals, GOALS_REPO=empty)
        r = subprocess.run([sys.executable, "-I", loader], input=b"{}", capture_output=True, env=env, timeout=60)
        self.assertEqual((r.returncode, len(r.stderr)), (0, 0))
        logged = "] loader: " in read_text(os.path.join(goals, "hook.log"))  # assertTrue: see the worker's test above
        self.assertTrue(logged, "hook.log has no line from the loader")
        store = gs.Store(goals)
        lock = wk.WorkerLock(store.worker_lock_path)  # held: the loader must not start a real worker here
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        path = os.path.join(d, SID1 + ".jsonl")
        open(path, "w").close()
        env["GOALS_REPO"] = REPO
        payload = json.dumps({"session_id": SID1, "transcript_path": path}).encode()
        r = subprocess.run([sys.executable, "-I", loader], input=payload, capture_output=True, env=env, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertIn(SID1, store.inbox())

    def fake_repo(self, entry):
        """A repo folder whose package only reports which json module it got, next to a json.py that shadows the
        standard one: the hook and the worker must put the repo after the standard library."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        os.makedirs(os.path.join(d, "sessionbrowser", "goals"))
        for p in ("sessionbrowser/__init__.py", "sessionbrowser/goals/__init__.py"):
            open(os.path.join(d, p), "w").close()
        with open(os.path.join(d, "json.py"), "w") as f:
            f.write("SHADOW = True\n")
        with open(os.path.join(d, "sessionbrowser", "goals", entry), "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(f"""
                import json, os
                def main(argv=None):
                    with open(os.path.join({d!r}, "out.txt"), "w") as f:
                        f.write("shadow" if hasattr(json, "SHADOW") else "stdlib")
                    return 0
            """))
        return d

    def test_repo_never_shadows_the_standard_library(self):
        d = self.fake_repo("worker.py")
        with mock.patch.object(hook, "PACKAGE_PARENT", d):
            cmd = hook.worker_command(d, exe=sys.executable)
        subprocess.run(cmd, cwd=d, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(read_text(os.path.join(d, "out.txt")), "stdlib")
        d = self.fake_repo("hook.py")
        loader = os.path.join(REPO, "hooks", "goals_stop.py")
        subprocess.run([sys.executable, "-I", loader], input=b"", capture_output=True, timeout=60,
                       env=dict(os.environ, GOALS_REPO=d, GOALS_DIR=os.path.join(d, "goals")))
        self.assertEqual(read_text(os.path.join(d, "out.txt")), "stdlib")

    def test_worker_command_starts_from_any_folder(self):
        """The real command: isolated python (-I), the package found by its own path, an empty queue -> exit 0."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        r = subprocess.run(hook.worker_command(d, exe=sys.executable), cwd=tempfile.gettempdir(),
                           capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the queue is empty, the worker exits", read_text(os.path.join(d, "worker.log")))


# ---------------------------------------------------------------- worker


class WorkerTest(Base):
    def setUp(self):
        super().setUp()
        self.lock = wk.WorkerLock(self.store.worker_lock_path)
        self.assertTrue(self.lock.acquire())
        self.addCleanup(self.lock.release)

    def queue(self, sid, path, at=1, **extra):
        self.store.change_queue(lambda q: q.__setitem__(sid, {"path": path, "cwd": None, "at": at, **extra}))

    def run_worker(self, model, clock, scan=None, cli_org=ORG):
        kw = {"scan": scan} if scan else {}
        org = cli_org if callable(cli_org) else (lambda: cli_org)
        wk.run(self.store, model, org, self.lock, now=clock.now, sleep=clock.sleep, **kw)

    def test_console_account_is_read_before_each_session(self):
        """A worker lives for hours; after /login into another organisation it must not send a session
        of the old one through the new account."""
        self.queue(SID1, self.transcript(SID1), at=1)
        self.queue(SID2, self.transcript(SID2), at=2)
        orgs = iter([ORG, "bbbbbbbb-0000-0000-0000-000000000002"])
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())), cli_org=lambda: next(orgs))
        self.assertEqual(len(model.prompts), 1)
        self.assertIn((SID1, "search"), self.links())
        self.assertNotIn((SID2, "search"), self.links())

    def test_unreadable_console_account_is_an_error_not_other_account(self):
        self.queue(SID1, self.transcript())
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())), cli_org=lambda: None)
        self.assertEqual(model.prompts, [])
        self.assertNotIn(SID1, self.store.state())  # nothing cached: the next Stop tries again
        self.assertIn("the console's account cannot be read", read_text(os.path.join(self.store.root, "worker.log")))

    def test_broken_queue_entries_do_not_block_the_rest(self):
        """One hand-edited entry crashed every worker."""
        self.queue(SID1, self.transcript(SID1), at="soon", retry_at="later")
        self.queue(SID2, self.transcript(SID2), at=1)
        self.store.change_queue(lambda q: q.update(junk=5, other=[1]))
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 2)
        self.assertEqual(self.store.queue(), {})

    def test_idle_sessions_classified_queue_emptied_worker_exits(self):
        p1, p2 = self.transcript(SID1), self.transcript(SID2)
        self.queue(SID1, p1)
        self.queue(SID2, p2)
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 2)
        self.assertEqual(self.links()[(SID1, "search")]["status"], "accepted")
        self.assertIn((SID2, "search"), self.links())
        self.assertEqual(self.store.queue(), {})
        self.assertFalse(self.lock.held)
        self.assertFalse(wk.worker_running(self.store.worker_lock_path))

    def test_idle_threshold(self):
        path = self.transcript()
        mtime = os.stat(path).st_mtime
        self.queue(SID1, path)
        model = FakeModel()
        clock = Clock(mtime + wk.IDLE_S - 1)
        self.run_worker(model, clock)
        self.assertEqual(clock.slept[0], 1)  # waited exactly until 15 minutes of silence
        self.assertEqual(len(model.prompts), 1)
        self.assertEqual(clock.t, mtime + wk.IDLE_S)

    def test_idle_exactly_threshold_is_processed(self):
        path = self.transcript()
        self.queue(SID1, path)
        clock = Clock(os.stat(path).st_mtime + wk.IDLE_S)
        model = FakeModel()
        self.run_worker(model, clock)
        self.assertEqual(clock.slept, [])
        self.assertEqual(len(model.prompts), 1)

    def test_active_session_waits_for_poll_not_longer(self):
        path = self.transcript()
        self.queue(SID1, path)
        clock = Clock(os.stat(path).st_mtime + 1)
        self.run_worker(FakeModel(), clock)
        self.assertEqual(clock.slept[0], wk.POLL_S)
        self.assertEqual(sum(clock.slept), wk.IDLE_S - 1)

    def test_unchanged_since_last_classification_is_not_read_again(self):
        path = self.transcript()
        self.queue(SID1, path)
        self.run_worker(FakeModel(), Clock(int(time.time())))
        self.queue(SID1, path, at=2)
        scans = []
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())), scan=lambda p: scans.append(p) or {})
        self.assertEqual((scans, model.prompts), ([], []))
        self.assertEqual(self.store.queue(), {})

    def test_other_console_account_classifies_again(self):
        path = self.transcript()
        self.queue(SID1, path)
        self.run_worker(FakeModel(), Clock(int(time.time())), cli_org="cccccccc-0000-0000-0000-000000000003")
        self.queue(SID1, path, at=2)
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 1)

    def test_changed_session_is_classified_again(self):
        path = self.transcript()
        self.queue(SID1, path)
        self.run_worker(FakeModel(), Clock(int(time.time())))
        path = self.transcript(texts=("do the task", "one more thing"))
        self.queue(SID1, path, at=2)
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 1)

    def test_error_is_retried_then_parked_then_given_up(self):
        """Three errors in a row (a rate limit, a logged-out console) dropped the session for good."""
        path = self.transcript()
        self.queue(SID1, path)
        model = FakeModel(cl.ClassifyError("rate limit"))
        clock = Clock(int(time.time()))
        self.run_worker(model, clock)
        self.assertEqual(len(model.prompts), wk.MAX_TRIES)
        self.assertEqual(round(sum(clock.slept)), wk.RETRY_S + 2 * wk.RETRY_S)
        parked = self.store.queue()[SID1]  # the worker exited: a parked entry keeps nobody waiting
        self.assertTrue(parked["parked"])
        self.assertEqual(parked["retry_at"], clock.t + wk.PARK_S)
        self.assertFalse(self.lock.held)
        self.assertIsNone(self.store.state()[SID1]["key"])  # the cache stays open
        for rounds in range(2, wk.MAX_ROUNDS + 1):
            self.run_worker(model, clock)  # a worker some Stop started before the time: nothing to do
            self.assertEqual(len(model.prompts), wk.MAX_TRIES * (rounds - 1))
            clock.t = self.store.queue()[SID1]["retry_at"]
            self.assertTrue(self.lock.acquire())
            self.run_worker(model, clock)
            self.assertEqual(len(model.prompts), wk.MAX_TRIES * rounds)
            self.assertTrue(self.lock.acquire())
        self.assertEqual(self.store.queue(), {})
        self.assertIn("goals backfill", read_text(os.path.join(self.store.root, "worker.log")))

    def test_new_stop_wakes_a_parked_entry(self):
        path = self.transcript()
        self.queue(SID1, path, parked=True, tries=0, rounds=1, retry_at=time.time() + 3600)
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(model.prompts, [])  # positive control: parked, not due
        self.store.put_inbox(SID1, {"path": path, "cwd": None, "at": 2})
        self.assertTrue(self.lock.acquire())
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 1)
        self.assertEqual(self.store.queue(), {})

    def test_links_written_then_a_failed_state_write_is_not_asked_again(self):
        """The model answered and the links were appended, then classified.json could not be written
        (graph lock busy); the worker took it for an error and asked the model again."""
        self.queue(SID1, self.transcript())
        model = FakeModel()
        real = self.store.set_state
        calls = []

        def set_state(sid, rec):
            calls.append(rec)
            if len(calls) == 1:
                raise gs.GoalError("the graph is busy in another process")
            return real(sid, rec)
        self.store.set_state = set_state
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 1)
        self.assertIn((SID1, "search"), self.links())
        self.assertEqual(self.store.queue(), {})
        self.assertIsNotNone(self.store.state()[SID1]["key"])

    def test_error_before_the_links_is_still_an_error(self):
        """Links someone else wrote during the attempt (the page, a backfill) made a failed attempt
        look done. Only classify_session itself says its links are in."""
        self.queue(SID1, self.transcript())
        test = self

        class Fails(FakeModel):
            def __call__(self, prompt):
                if not self.prompts:
                    test.store.append_link({"session_id": SID1, "node_id": "search", "source": "classifier"})
                    self.prompts.append(prompt)
                    raise RuntimeError("odd answer")  # not a ClassifyError: it escapes classify_session
                return super().__call__(prompt)
        model = Fails()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 2)

    def test_error_then_success(self):
        path = self.transcript()
        self.queue(SID1, path)
        model = FakeModel(cl.ClassifyError("rate limit"), answer())
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 2)
        self.assertIn((SID1, "search"), self.links())

    def test_crash_on_one_transcript_does_not_stop_the_others(self):
        p1, p2 = self.transcript(SID1), self.transcript(SID2)
        self.queue(SID1, p1, at=1)
        self.queue(SID2, p2, at=2)

        def scan(p):
            if p == p1:
                raise ValueError("torn transcript")
            from sessionbrowser import session_index
            return session_index.scan_session(p)
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())), scan=scan)
        self.assertIn((SID2, "search"), self.links())
        self.assertEqual({k: v.get("parked") for k, v in self.store.queue().items()}, {SID1: True})
        self.assertIn("torn transcript", read_text(os.path.join(self.store.root, "worker.log")))

    def test_new_turn_during_classification_keeps_the_entry(self):
        path = self.transcript()
        self.queue(SID1, path, at=1)
        test = self

        class NewTurn(FakeModel):
            def __call__(self, prompt):
                if not self.prompts:  # a new turn and its Stop hook while the model was thinking
                    test.transcript(texts=("do the task", "and now more"))
                    test.store.put_inbox(SID1, {"path": path, "cwd": None, "at": 2})
                return super().__call__(prompt)
        model = NewTurn()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 2)
        self.assertIn("and now more", model.prompts[1])
        self.assertEqual(self.store.queue(), {})

    def test_missing_or_empty_transcript_dropped_without_model(self):
        path = self.transcript(SID1)
        os.remove(path)
        self.queue(SID1, path)
        empty = self.transcript(SID2, texts=())
        self.queue(SID2, empty)
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual((model.prompts, self.store.queue()), ([], {}))

    def test_other_account_is_dropped_without_model(self):
        self.queue(SID1, self.transcript(org="bbbbbbbb-0000-0000-0000-000000000002"))
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual((model.prompts, self.store.queue()), ([], {}))

    def test_second_worker_does_nothing(self):
        self.queue(SID1, self.transcript())
        err = io.StringIO()
        with mock.patch.object(wk, "run") as run, mock.patch.object(sys, "stderr", err):
            self.assertEqual(wk.main(["--dir", self.store.root]), 0)
        run.assert_not_called()
        self.assertIn("already running", err.getvalue())
        self.assertIn(SID1, self.store.queue())
        self.assertTrue(self.lock.held)

    def test_stop_between_the_last_merge_and_exit_is_taken(self):
        """A Stop that writes its entry after the worker's last merge sees the lock still held and starts nobody:
        the worker must look at the inbox again after letting go."""
        path = self.transcript()
        real = self.lock.release
        done = []

        def release():
            real()
            if not done:
                done.append(1)
                self.store.put_inbox(SID1, {"path": path, "cwd": None, "at": 7})  # the hook, at that instant
        self.lock.release = release
        model = FakeModel()
        self.run_worker(model, Clock(int(time.time())))
        self.assertEqual(len(model.prompts), 1)
        self.assertEqual((self.store.queue(), self.store.inbox()), ({}, {}))

    def watch(self, times, every=60):
        """Run the watchdog over a list of clock readings (two per look: before and after its sleep)."""
        readings, exits, kills = iter(times), [], []

        def clock():
            try:
                return next(readings)
            except StopIteration:
                raise _Done() from None
        with mock.patch.object(cl, "kill_running", lambda: kills.append(1)), mock.patch.object(wk, "_beat", [0.0]):
            try:
                wk.watchdog(self.store, every=every, clock=clock, sleep=lambda s: None,
                            exit=lambda code: exits.append((code, len(kills))))
            except _Done:
                pass
        return exits

    def test_watchdog_waits_while_the_worker_beats_then_ends_it(self):
        L = wk.WATCHDOG_S
        self.assertEqual(self.watch([0, 60, 60, 120, L - 60, L]), [])  # fresh beat: three looks, no exit
        self.assertEqual(self.watch([L - 60, L + 1]), [(3, 1)])  # stale: the claude -p tree first, then exit
        self.assertIn("the worker has not moved for", read_text(os.path.join(self.store.root, "worker.log")))

    def test_watchdog_after_the_machine_slept(self):
        """The monotonic clock runs on in sleep; waking after an hour ended a healthy worker."""
        L = wk.WATCHDOG_S
        self.assertEqual(self.watch([0, L + 3600, L + 3600, L + 3660]), [])
        self.assertEqual(self.watch([0, 60, L, L + 60]), [(3, 1)])  # positive control: no jump, stale

    def test_beat_marks_now(self):
        with mock.patch.object(wk, "_beat", [0.0]):
            wk.beat()
            self.assertAlmostEqual(wk._beat[0], time.monotonic(), delta=5)

    def test_worker_beats_between_sessions(self):
        """A pass over many slow sessions must not look stuck."""
        self.queue(SID1, self.transcript(SID1), at=1)
        self.queue(SID2, self.transcript(SID2), at=2)
        events = []

        class Logged(FakeModel):
            def __call__(self, prompt):
                events.append("model")
                return super().__call__(prompt)
        with mock.patch.object(wk, "beat", lambda: events.append("beat")):
            self.run_worker(Logged(), Clock(int(time.time())))
        first, second = [i for i, e in enumerate(events) if e == "model"]
        self.assertIn("beat", events[first + 1:second])

    def test_main_starts_the_watchdog(self):
        self.lock.release()
        with mock.patch.object(wk, "run"), mock.patch.object(wk, "watchdog") as dog:
            wk.main(["--dir", self.store.root])
        for _ in range(50):
            if dog.called:
                break
            time.sleep(0.02)
        self.assertTrue(dog.called)

    def test_main_releases_lock_on_crash(self):
        self.lock.release()
        with mock.patch.object(wk, "run", side_effect=RuntimeError("crash-marker")), \
                mock.patch.object(wk, "_cli_org", return_value=ORG), mock.patch.object(wk, "watchdog"):
            self.assertEqual(wk.main(["--dir", self.store.root]), 0)
        self.assertFalse(wk.worker_running(self.store.worker_lock_path))
        self.assertIn("crash-marker", read_text(os.path.join(self.store.root, "worker.log")))


class CliTest(Base):
    def test_goals_hook_stop_and_worker(self):
        from sessionbrowser.goals import cli
        stdin = mock.Mock(buffer=io.BytesIO(self.payload(self.transcript())), isatty=lambda: False)
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(hook, "spawn_worker") as spawn:
            self.assertEqual(cli.main(["--dir", self.store.root, "hook-stop"]), 0)
        spawn.assert_called_once_with(self.store.root)
        self.assertIn(SID1, self.store.inbox())
        model = FakeModel()
        with mock.patch.object(cl, "claude_runner", model), mock.patch.object(wk, "_cli_org", return_value=ORG), \
                mock.patch.object(wk, "watchdog"):  # never a real one with os._exit inside the test run
            self.assertEqual(cli.main(["--dir", self.store.root, "worker"]), 0)
        self.assertEqual((len(model.prompts), self.store.queue()), (1, {}))


class SessionCommandTest(Base):
    """`goals session ID`: what /goal shows inside a session. Only its own side and the shared nodes."""

    def setUp(self):
        super().setUp()
        with self.store.edit() as g:
            g.add_node("Hobby project", side="personal", node_id="hobby", parents=["income"])
        from sessionbrowser.goals import cli
        self.cli = cli
        p = mock.patch.object(cli, "PROJECTS", os.path.join(self.tmp, "projects"))
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out):
            code = self.cli.main(["--dir", self.store.root, *argv])
        return code, out.getvalue()

    def test_work_session_sees_work_and_shared_only(self):
        self.transcript(SID1, cwd="D:\\work\\app")
        self.store.append_link({"session_id": SID1, "node_id": "search", "status": "proposed", "source": "classifier",
                                "summary": "collected the data"})
        self.store.append_link({"session_id": SID2, "node_id": "search", "status": "accepted", "source": "manual"})
        code, out = self.run_cli("session", SID1[:8])
        self.assertEqual(code, 0)
        self.assertIn("side: work", out)
        self.assertIn("Shop search", out)
        self.assertIn("Income", out)
        self.assertNotIn("Hobby project", out)
        links = out.split("links:")[1].split("graph (")[0]
        self.assertIn("search", links)
        self.assertIn("proposed", links)
        self.assertIn("classifier", links)
        self.assertIn("collected the data", links)
        self.assertNotIn("manual", links)  # another session's link

    def test_personal_session_sees_no_work_nodes(self):
        self.transcript(SID1, cwd="D:\\personal\\sideproj")
        _, out = self.run_cli("session", SID1)
        self.assertIn("side: personal", out)
        self.assertIn("Hobby project", out)
        self.assertNotIn("Shop search", out)

    def test_session_without_side_sees_shared_only(self):
        self.transcript(SID1, cwd="C:\\Users\\someone")
        _, out = self.run_cli("session", SID1)
        self.assertIn("side: unknown", out)
        self.assertIn("Income", out)
        self.assertNotIn("Shop search", out)
        self.assertNotIn("Hobby project", out)

    def test_link_to_other_side_shows_neither_title_nor_id(self):
        """The id is the transliterated title."""
        self.transcript(SID1, cwd="D:\\work\\app")
        self.store.append_link({"session_id": SID1, "node_id": "hobby", "source": "manual"})  # --force by hand
        _, out = self.run_cli("session", SID1)
        self.assertIn("hidden", out.split("links:")[1].split("graph (")[0])
        self.assertNotIn("Hobby project", out)
        self.assertNotIn("hobby", out)

    def test_shared_nodes_count_only_this_side(self):
        """The shared “Income” summed the work sessions into a personal session's view."""
        self.transcript(SID1, cwd="D:\\personal\\sideproj")
        for i in range(3):
            self.store.append_link({"session_id": f"w{i}", "node_id": "search", "active_ms": 3_600_000,
                                    "out_tokens": 100_000})
        self.store.append_link({"session_id": "p1", "node_id": "hobby", "active_ms": 1_800_000})
        _, out = self.run_cli("session", SID1)
        income = next(l for l in out.splitlines() if "Income" in l)
        self.assertIn("· 1 session,", income)  # positive control: its own side still rolls up
        self.assertNotIn("4 sessions", income)
        self.assertNotIn("3 sessions", income)

    def test_show_side_counts_only_that_side(self):
        self.store.append_link({"session_id": "w1", "node_id": "search"})
        self.store.append_link({"session_id": "p1", "node_id": "hobby"})
        _, out = self.run_cli("show", "--side", "personal")
        self.assertIn("· 1 session", next(l for l in out.splitlines() if "Income" in l))
        _, out = self.run_cli("show")
        self.assertIn("· 2 sessions", next(l for l in out.splitlines() if "Income" in l))

    def test_unknown_session(self):
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            code, _ = self.run_cli("session", "nope")
        self.assertEqual(code, 2)
        self.assertIn("nope", err.getvalue())


# ---------------------------------------------------------------- end to end


class EndToEndTest(Base):
    def test_hook_starts_a_detached_worker_that_writes_the_link(self):
        """hook.main (real stdin, real Popen with the real flags) -> a separate worker process -> link written.
        The worker process differs from the real one only in the fake model, ORG as the console account and
        IDLE_S = 0; it runs in a temp GOALS_DIR."""
        path = self.transcript()
        driver = os.path.join(self.tmp, "fake_worker.py")
        with open(driver, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(f"""
                import sys
                sys.path.insert(0, {REPO!r})
                from sessionbrowser.goals import classify, worker
                worker.IDLE_S = 0
                worker._cli_org = lambda: {ORG!r}
                classify.claude_runner = lambda prompt: ({answer()!r}, 0.0)
                sys.exit(worker.main(sys.argv[1:]))
            """))
        cmd = lambda root, exe=None: [sys.executable, "-I", driver, "--dir", root]
        procs, real_spawn = [], hook.spawn_worker
        t = time.perf_counter()
        with mock.patch.dict(os.environ, {"GOALS_DIR": self.store.root}), \
                mock.patch.object(hook, "worker_command", cmd), \
                mock.patch.object(hook, "spawn_worker", lambda root: procs.append(real_spawn(root))):
            self.assertEqual(hook.main(stdin=io.BytesIO(self.payload(path))), 0)
        took = time.perf_counter() - t
        self.assertEqual(len(procs), 1)
        self.assertEqual(procs[0].wait(60), 0)
        self.assertEqual(self.store.queue(), {})
        self.assertEqual(self.links()[(SID1, "search")]["source"], "classifier")
        self.assertLess(took, 10)  # a sanity bound only: the mutation run loads the machine
        log = read_text(os.path.join(self.store.root, "worker.log"))
        self.assertIn(SID1[:8], log)


if __name__ == "__main__":
    unittest.main()
