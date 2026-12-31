"""One bad file never costs the whole list: the scan caches, a transcript or a Desktop record that is busy, unreadable
or gone by the time it is read.
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from sessionbrowser import antigravity, claude_sessions, t3, session_index as si
from sessionbrowser.goals import cli, store

SIDS = [f"eeeeeeee-0000-0000-0000-{i:012d}" for i in range(2)]


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects = os.path.join(self.tmp, "projects")
        self.cache = os.path.join(self.tmp, "cache", "index.json")
        os.makedirs(os.path.join(self.projects, "p"))
        patcher = mock.patch.object(store, "RETRY_PAUSE", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def transcript(self, sid, text="hello", project="p"):
        folder = os.path.join(self.projects, project)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, sid + ".jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
        return path

    def load(self):
        sessions, scanned = si.load_index(projects=self.projects, cache_path=self.cache, parallel=False)
        return {s["id"]: s for s in sessions}, scanned


class CacheWriteTest(Home):
    def write_cache(self, module):
        module._write_cache(self.cache, {})

    def test_two_writers_at_once_both_finish(self):
        for module in (si, antigravity):
            real, calls, errors = os.replace, [], []

            def other():
                try:
                    self.write_cache(module)
                except Exception as e:  # reported below: an exception in a thread does not fail a test
                    errors.append(e)

            def replace(a, b):
                calls.append(a)
                if len(calls) == 1:  # the second writer runs whole while the first holds its finished temp file
                    t = threading.Thread(target=other)
                    t.start()
                    t.join(10)
                return real(a, b)

            with self.subTest(module.__name__), mock.patch("os.replace", replace):
                self.write_cache(module)
            self.assertEqual(errors, [])
            self.assertEqual(len(set(calls)), 2, calls)

    def test_replace_refused_for_a_moment_is_retried(self):
        self.transcript(SIDS[0])
        real, left = os.replace, [2]

        def replace(a, b):
            if left[0]:
                left[0] -= 1
                raise PermissionError(13, "used by another process", b)
            return real(a, b)

        with mock.patch("os.replace", replace):
            self.load()
        self.assertEqual(self.load()[1], 0)  # the cache was written: nothing is read again

    def test_cache_that_cannot_be_written_does_not_cost_the_list(self):
        self.transcript(SIDS[0])
        with mock.patch("os.replace", side_effect=PermissionError(13, "used by another process")):
            sessions, _ = self.load()
        self.assertEqual(list(sessions), [SIDS[0]])
        self.assertEqual(os.listdir(os.path.dirname(self.cache)), [])  # no temp file is left behind

    def test_text_that_cannot_be_encoded_does_not_cost_the_list(self):
        self.transcript(SIDS[0], text="cut emoji \ud83d")
        sessions, _ = self.load()
        self.assertEqual(list(sessions), [SIDS[0]])


class OddLineTest(Home):
    """Lines that are JSON but not in the shape Claude Code writes (another writer, a later format)."""

    ODD = [{"type": "assistant", "message": "text"}, {"type": "user", "message": "text"},
           {"type": "attachment", "attachment": ["a"]}, {"type": "attachment", "attachment": {"type": "session_context", "context": "x"}},
           {"type": "assistant", "message": {"usage": ["x"], "content": 5, "id": "m"}},
           {"type": "user", "cwd": {"a": 1}, "gitBranch": 7, "message": {"content": 5}},
           {"type": "user", "message": {"content": [{"type": "text", "text": 5}]}},
           {"type": "relocated", "relocatedCwd": ["D:/x"]}]

    def setUp(self):
        super().setUp()
        self.path = self.transcript(SIDS[0], text="kept words")
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in self.ODD))

    def test_the_session_is_still_listed_and_opened(self):
        rows, _ = self.load()
        row = rows[SIDS[0]]
        self.assertEqual((row["first"], row["cwds"], row["cwd"]), ("kept words", [], None))
        self.assertEqual([i["text"] for i in si.read_transcript(self.path)["items"] if i["role"] == "user"],
                         ["kept words", "5"])
        self.assertIsNotNone(si.search_file(self.path, ["kept"]))
        listed = claude_sessions.scan(self.path)
        self.assertEqual((listed["first"], listed["cwd"]), ("kept words", None))

    def test_a_file_the_scanner_fails_on_costs_only_itself_and_is_not_cached(self):
        self.transcript(SIDS[1])
        real = si.scan_session

        def scan(path):
            if path == self.path:
                raise TypeError("a shape nobody thought of")
            return real(path)

        rows, _ = si.load_index(projects=self.projects, cache_path=self.cache, scan=scan, parallel=False)
        self.assertEqual([r["id"] for r in rows], [SIDS[1]])
        self.assertEqual(sorted(self.load()[0]), SIDS)


class SameIdTest(Home):
    def test_the_fresher_copy_of_a_session_wins_whatever_its_folder_is_called(self):
        for fresh, stale in (("a", "z"), ("z", "a")):
            with self.subTest(fresh=fresh):
                shutil.rmtree(self.projects)
                os.utime(self.transcript(SIDS[0], text="old copy", project=stale), (1_700_000_000, 1_700_000_000))
                os.utime(self.transcript(SIDS[0], text="new copy", project=fresh), (1_700_000_100, 1_700_000_100))
                sessions, _ = si.load_all_sessions(projects=self.projects, cache_path=self.cache, ag_roots=[],
                                                   ag_cache_path=os.path.join(self.tmp, "ag.json"), parallel=False,
                                                   codex_homes=[], codex_cache_path=os.path.join(self.tmp, "cx.json"))
                self.assertEqual([s["first"] for s in sessions], ["new copy"])
                rows, _ = self.load()  # what `goals backfill` and `goals classify` work from
                self.assertEqual(rows[SIDS[0]]["first"], "new copy")
                with mock.patch.object(cli, "PROJECTS", self.projects), \
                        mock.patch.object(cli, "_ag_roots_for_cli", return_value=[]):
                    self.assertEqual(cli.find_session(SIDS[0][:8])["first"], "new copy")


class BadInputTest(Home):
    def unreadable(self, sid):
        """Something named like a transcript that cannot be read (a folder: open() refuses it on every system)."""
        os.makedirs(os.path.join(self.projects, "p", sid + ".jsonl"))

    def test_unreadable_transcript_is_skipped_and_read_again_later(self):
        self.transcript(SIDS[0])
        path = self.transcript(SIDS[1])

        def scan(p):
            if p == path:
                raise PermissionError(13, "used by another process", p)
            return si.scan_session(p)

        sessions, _ = si.load_index(projects=self.projects, cache_path=self.cache, scan=scan, parallel=False)
        self.assertEqual([s["id"] for s in sessions], [SIDS[0]])
        sessions, scanned = self.load()
        self.assertEqual((sorted(sessions), scanned), (SIDS, 1))  # the failure was not cached

    def test_unreadable_transcript_does_not_break_the_parallel_scan(self):
        good = [f"eeeeeeee-0000-0000-0000-{i:012d}" for i in range(10)]
        for sid in good:
            self.transcript(sid)
        self.unreadable(SIDS[0].replace("e", "f"))
        sessions, _ = si.load_index(projects=self.projects, cache_path=self.cache)
        self.assertEqual(sorted(s["id"] for s in sessions), good)

    def test_antigravity_session_that_cannot_be_read_is_skipped_and_read_again_later(self):
        good, bad = os.path.join(self.tmp, "good.jsonl"), os.path.join(self.tmp, "bad.jsonl")
        with open(good, "w", encoding="utf-8") as f:
            f.write("{}\n")
        os.makedirs(bad)
        entry = lambda sid, path: {"id": sid, "transcript": path, "conv_file": None, "summary_db": None, "label": "l",
                                   "surface": "cli", "title": "t", "preview": "", "cwd": "", "step_count": 0,
                                   "last_modified_ms": 1, "subagents": 0}
        found = {SIDS[0]: entry(SIDS[0], good), SIDS[1]: entry(SIDS[1], bad)}
        with mock.patch.object(antigravity, "discover_sessions", lambda roots=None: found):
            sessions, _ = antigravity.load_index(roots=[], cache_path=self.cache)
            self.assertEqual([s["id"] for s in sessions], [SIDS[0]])
            os.rmdir(bad)
            with open(bad, "w", encoding="utf-8") as f:
                f.write("{}\n")
            sessions, scanned = antigravity.load_index(roots=[], cache_path=self.cache)
        self.assertEqual((sorted(s["id"] for s in sessions), scanned), (SIDS, 1))

    def test_desktop_record_that_vanishes_while_looked_at(self):
        root = os.path.join(self.tmp, "Claude-Data", "claude_x", "claude-code-sessions")
        org = os.path.join(root, "acc", "org")
        os.makedirs(org)
        with open(os.path.join(root, os.pardir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"lastKnownAccountUuid": "acc"}, f)
        for name in ("local_1.json", "local_gone.json"):
            with open(os.path.join(org, name), "w", encoding="utf-8") as f:
                f.write("{}")
        real = os.path.getmtime

        def getmtime(p):
            if p.endswith(("local_gone.json", "claude-code-sessions")):
                raise FileNotFoundError(2, "gone", p)
            return real(p)

        with mock.patch("os.path.getmtime", getmtime):
            self.assertEqual(si.desktop_current(root), ("acc", "org"))
            self.assertEqual(si.desktop_root(self.tmp), root)

    def test_command_line_listing_skips_what_it_cannot_read(self):
        self.transcript(SIDS[0], text="listed")
        self.unreadable(SIDS[1])
        out = io.StringIO()
        with mock.patch.object(claude_sessions, "PROJECTS", self.projects), \
                mock.patch.object(claude_sessions, "AG_ROOTS", []), mock.patch.object(t3, "load_threads", dict), \
                mock.patch("sys.argv", ["claude-sessions", "--full-id"]), contextlib.redirect_stdout(out):
            claude_sessions.main()
        self.assertIn(SIDS[0], out.getvalue())
        self.assertNotIn(SIDS[1], out.getvalue())


if __name__ == "__main__":
    unittest.main()
