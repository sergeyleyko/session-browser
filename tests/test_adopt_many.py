"""Bulk “Show in Desktop”: several ticked sessions listed in one Desktop account at once.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_adopt_many.py
"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from sessionbrowser import server

ACC_CUR, ORG_CUR = "acc-current", "org-current"
ACC_OTHER, ORG_OTHER = "acc-other", "org-other"
S1 = "11111111-0000-0000-0000-000000000001"
S2 = "22222222-0000-0000-0000-000000000002"
S3 = "33333333-0000-0000-0000-000000000003"


class BulkAdopt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(setattr, server.LANG, "code", getattr(server.LANG, "code", "en"))
        server.LANG.code = "en"
        self.root = os.path.join(self.tmp, "claude-code-sessions")
        for acc, org in ((ACC_CUR, ORG_CUR), (ACC_OTHER, ORG_OTHER)):
            os.makedirs(os.path.join(self.root, acc, org))
        self.folder = os.path.join(self.tmp, "work")
        os.makedirs(self.folder)
        # S1 is already listed in the other account; S2 and S3 are not listed anywhere
        other = os.path.join(self.root, ACC_OTHER, ORG_OTHER, f"local_{S1}.json")
        with open(other, "w", encoding="utf-8") as f:
            json.dump({"cliSessionId": S1, "isArchived": False}, f)
        self.rows = {
            S1: self.row(S1, desktop=[{"account": ACC_OTHER, "org": ORG_OTHER, "path": other, "archived": False}]),
            S2: self.row(S2),
            S3: self.row(S3),
        }
        meta = {
            "desktop_root": self.root,
            "desktop": {"account": ACC_CUR, "org": ORG_CUR, "label": "cur"},
            "desktop_accounts": [
                {"account": ACC_CUR, "org": ORG_CUR, "label": "cur", "current": True},
                {"account": ACC_OTHER, "org": ORG_OTHER, "label": "other", "current": False},
            ],
        }
        for target, name, value in (
            (server.State, "rows", self.rows),
            (server.State, "meta", meta),
            (server, "rebuild", lambda: None),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def row(self, sid, **kw):
        row = {
            "id": sid, "title": "T " + sid[:2], "cwd": self.folder, "last_cwd": self.folder,
            "account_key": ORG_CUR, "account_label": "cur", "status": "settled",
            "desktop": [], "first_ms": 1, "last_ms": 2, "models": [],
        }
        row.update(kw)
        return row

    def target_file(self, sid):
        return os.path.join(self.root, ACC_OTHER, ORG_OTHER, f"local_{sid}.json")

    def adopt(self, ids, confirmed=True, account=ACC_OTHER):
        return server.adopt_many(ids, account, confirmed, now_ms=123)

    def test_lists_every_ticked_session_in_the_chosen_account(self):
        msg = self.adopt([S2, S3])
        self.assertTrue(os.path.exists(self.target_file(S2)))
        self.assertTrue(os.path.exists(self.target_file(S3)))
        self.assertIn("Listed in Desktop: 2", msg)

    def test_session_already_listed_there_is_skipped_and_counted(self):
        msg = self.adopt([S1, S2])
        with open(self.target_file(S1), encoding="utf-8") as f:  # the existing record is left as it was
            self.assertEqual(json.load(f), {"cliSessionId": S1, "isArchived": False})
        self.assertTrue(os.path.exists(self.target_file(S2)))
        self.assertIn("already there: 1", msg)

    def test_nothing_written_when_every_session_is_already_there(self):
        with self.assertRaises(server.ActionError):
            self.adopt([S1])

    def test_unknown_ids_are_ignored_and_an_empty_selection_is_refused(self):
        self.adopt(["nope", S2])
        self.assertTrue(os.path.exists(self.target_file(S2)))
        with self.assertRaises(server.ActionError):
            self.adopt(["nope"])

    def test_unknown_account_is_refused(self):
        with self.assertRaises(server.ActionError):
            self.adopt([S2], account="no-such-account")
        self.assertFalse(os.path.exists(self.target_file(S2)))

    def test_other_account_asks_first_and_writes_nothing(self):
        with self.assertRaises(server.NeedsConfirm) as cm:
            self.adopt([S2, S3], confirmed=False)
        self.assertIn("other", str(cm.exception))  # the account the batch goes to is named once
        self.assertFalse(os.path.exists(self.target_file(S2)))
        self.assertFalse(os.path.exists(self.target_file(S3)))

    def test_warning_names_only_the_flagged_session(self):
        gone = os.path.join(self.tmp, "gone")
        self.rows[S2] = self.row(S2, cwd=gone, last_cwd=gone)  # folder missing: a warning
        with self.assertRaises(server.NeedsConfirm) as cm:
            self.adopt([S2, S3], confirmed=False)
        text = str(cm.exception)
        self.assertIn("T 22", text)
        self.assertNotIn("T 33", text)
        self.assertFalse(os.path.exists(self.target_file(S2)))

    def test_confirmed_batch_writes_all(self):
        gone = os.path.join(self.tmp, "gone")
        self.rows[S2] = self.row(S2, cwd=gone, last_cwd=gone)
        self.adopt([S2, S3], confirmed=True)
        self.assertTrue(os.path.exists(self.target_file(S2)))
        self.assertTrue(os.path.exists(self.target_file(S3)))

    def test_existing_target_file_is_never_overwritten_and_the_rest_go_on(self):
        with open(self.target_file(S2), "w", encoding="utf-8") as f:
            f.write('{"keep": true}')
        msg = self.adopt([S2, S3])
        with open(self.target_file(S2), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"keep": True})
        self.assertTrue(os.path.exists(self.target_file(S3)))
        self.assertIn("failed: 1", msg)
        self.assertIn("T 22", msg)

    def test_russian_message_keeps_the_persons_title_untranslated(self):
        # Russian on purpose: the catalog translates the program's words, never a title that happens to be a known key
        server.LANG.code = "ru"
        self.rows[S2] = dict(self.row(S2), title="Goals")
        with open(self.target_file(S2), "w", encoding="utf-8") as f:
            f.write('{"keep": true}')
        msg = self.adopt([S2, S3])
        self.assertIn("Показано в Desktop: 1", msg)
        self.assertIn("не удалось: 1", msg)
        self.assertIn("• Goals: файл уже существует, не перезаписываю", msg)
        self.assertNotIn("Цели", msg)

    def test_a_refusal_is_in_russian_too(self):
        server.LANG.code = "ru"
        refused = server.si.AdoptError("not a Claude Code session")
        with mock.patch.object(server.si, "adopt_into_desktop", side_effect=refused):
            self.assertIn("• T 22: сессия не относится к Claude Code", self.adopt([S2]))
            with self.assertRaises(server.ActionError) as e:
                server.adopt(self.row(S2), None)
        self.assertEqual(str(e.exception), "сессия не относится к Claude Code")


if __name__ == "__main__":
    unittest.main()
