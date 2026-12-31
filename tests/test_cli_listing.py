"""The `claude-sessions` command line listing: which sessions --root takes and which title a row shows."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from sessionbrowser import claude_sessions, t3


class ListingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, "p"))
        self.count = 0

    def session(self, cwd, *extra):
        self.count += 1
        sid = f"aaaa{self.count:04d}-0000-0000-0000-000000000000"
        lines = [{"type": "user", "cwd": cwd, "message": {"role": "user", "content": "first words"}}, *extra]
        with open(os.path.join(self.tmp, "p", sid + ".jsonl"), "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines))
        return sid

    def listing(self, *argv):
        out = io.StringIO()
        with mock.patch.object(claude_sessions, "PROJECTS", self.tmp), \
                mock.patch.object(claude_sessions, "AG_ROOTS", []), mock.patch.object(t3, "load_threads", dict), \
                mock.patch("sys.argv", ["claude-sessions", "--full-id", *argv]), contextlib.redirect_stdout(out):
            claude_sessions.main()
        return out.getvalue()

    def test_root_takes_the_folder_and_what_is_under_it_only(self):
        inside = [self.session("D:\\dev\\session"), self.session("D:\\Dev\\Session\\sub")]
        outside = [self.session("D:\\dev\\session-browser"), self.session("D:\\dev")]
        out = self.listing("--root", "D:/dev/session/")
        self.assertEqual([sid for sid in inside + outside if sid in out], inside)

    def test_root_of_a_drive_takes_everything_on_it(self):
        sid, other = self.session("D:\\x"), self.session("E:\\x")
        out = self.listing("--root", "D:\\")
        self.assertIn(sid, out)
        self.assertNotIn(other, out)

    def test_two_copies_of_one_session_are_one_row_from_the_fresher(self):
        sid = self.session("D:\\t", {"type": "custom-title", "customTitle": "Old copy"})
        old = os.path.join(self.tmp, "p", sid + ".jsonl")
        os.utime(old, (time.time() - 100,) * 2)
        for folder in ("a", "z"):  # the fresher copy wins wherever its folder sorts
            with self.subTest(folder):
                os.makedirs(os.path.join(self.tmp, folder))
                new = os.path.join(self.tmp, folder, sid + ".jsonl")
                shutil.copyfile(old, new)
                with open(new, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"type": "custom-title", "customTitle": "New copy"}) + "\n")
                rows = [line for line in self.listing().splitlines() if sid in line]
                self.assertEqual(len(rows), 1, rows)
                self.assertIn("New copy", rows[0])
                shutil.rmtree(os.path.dirname(new))

    def test_title_is_the_given_one_then_the_generated_one_then_the_summary(self):
        ai = {"type": "ai-title", "aiTitle": "Generated name"}
        custom = {"type": "custom-title", "customTitle": "My name"}
        summary = {"type": "summary", "summary": "A summary"}
        for extra, title in (((ai,), "Generated name"), ((summary, ai), "Generated name"), ((ai, custom), "My name"),
                             ((summary,), "A summary"), ((), "(untitled) first words")):
            with self.subTest(title=title, extra=len(extra)):
                sid = self.session("D:\\t", *extra)
                row = next(line for line in self.listing().splitlines() if sid in line)
                self.assertIn(title, row)


if __name__ == "__main__":
    unittest.main()
