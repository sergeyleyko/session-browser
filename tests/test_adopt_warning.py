"""Confirmation text before “Show in Desktop”: a session that may still be in use in T3 Code or a terminal, a
folder that is gone, a different account. Each warning stands on its own; several come as one question.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_adopt_warning.py
"""
import os
import shutil
import tempfile
import unittest

from sessionbrowser import server

ORG_A = "aaaaaaaa-0000-0000-0000-000000000001"
ORG_B = "bbbbbbbb-0000-0000-0000-000000000002"
DEST = {"account": "acc0000a", "org": ORG_A, "label": "me@home.example"}


class AdoptWarning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(setattr, server.LANG, "code", getattr(server.LANG, "code", "en"))
        server.LANG.code = "en"

    def row(self, **kw):
        row = {"account_key": ORG_A, "account_label": "me@home.example", "status": "settled", "cwd": self.tmp, "last_cwd": self.tmp}
        row.update(kw)
        return row

    def test_quiet_when_nothing_is_wrong(self):
        self.assertIsNone(server.adopt_warning(self.row(), DEST))

    def test_unknown_status_is_quiet(self):
        self.assertIsNone(server.adopt_warning(self.row(status=None), DEST))

    def test_not_settled_thread_warns(self):
        text = server.adopt_warning(self.row(status="active"), DEST)
        self.assertIn("T3", text)
        self.assertIn("not settled", text)
        self.assertTrue(text.endswith("Continue?"))

    def test_live_session_warns(self):
        text = server.adopt_warning(self.row(status="live"), DEST)
        self.assertIn("right now", text)
        self.assertNotIn("not settled", text)  # a different cause: the file is being written this minute

    def test_settled_and_snoozed_do_not_warn(self):
        for status in ("settled", "snoozed"):
            self.assertIsNone(server.adopt_warning(self.row(status=status), DEST), status)

    def test_missing_folder_warns_and_names_it(self):
        gone = os.path.join(self.tmp, "worktree-gone")
        text = server.adopt_warning(self.row(cwd=gone, last_cwd=gone), DEST)
        self.assertIn(gone, text)
        self.assertIn("not found", text)

    def test_folder_is_the_last_one_not_the_first(self):
        gone = os.path.join(self.tmp, "gone")
        self.assertIsNone(server.adopt_warning(self.row(cwd=gone, last_cwd=self.tmp), DEST))  # moved to a live folder
        text = server.adopt_warning(self.row(cwd=self.tmp, last_cwd=gone), DEST)
        self.assertIn(gone, text)

    def test_row_without_folder_does_not_crash(self):
        self.assertIsNone(server.adopt_warning(self.row(cwd=None, last_cwd=None), DEST))

    def test_other_account_still_warns(self):
        text = server.adopt_warning(self.row(account_key=ORG_B, account_label="work@corp.example"), DEST)
        self.assertIn("work@corp.example", text)
        self.assertIn("me@home.example", text)

    def test_unknown_account_is_quiet(self):
        self.assertIsNone(server.adopt_warning(self.row(account_key="unknown"), DEST))

    def test_no_destination_is_quiet_about_account(self):
        self.assertIsNone(server.adopt_warning(self.row(account_key=ORG_B), None))

    def test_several_problems_make_one_question(self):
        gone = os.path.join(self.tmp, "gone")
        text = server.adopt_warning(
            self.row(account_key=ORG_B, account_label="work@corp.example", status="active", cwd=gone, last_cwd=gone), DEST
        )
        self.assertEqual(text.count("Continue?"), 1)
        for part in ("work@corp.example", "not settled", gone):
            self.assertIn(part, text)
        self.assertNotRegex(text.replace(gone, ""), "[\u0400-\u04ff]")  # no Russian is left in the English question

    def test_russian(self):
        server.LANG.code = "ru"  # Russian on purpose: it comes from the catalog, like every other language
        gone = os.path.join(self.tmp, "gone")
        text = server.adopt_warning(self.row(status="active", cwd=gone, last_cwd=gone), DEST)
        self.assertIn("Тред этой сессии в T3 Code не закрыт.", text)
        self.assertIn(f"Папка сессии не найдена: {gone}", text)
        self.assertTrue(text.endswith("Продолжить?"))
        self.assertNotIn("Continue", text)

    def test_labels_of_accounts_are_in_the_language_of_the_page(self):
        row = self.row(account_key="token:deepseek", account_label="deepseek (token)")
        dest = dict(DEST, label="shop (token)")
        for lang, one, two in (("en", "deepseek (token)", "shop (token)"), ("ru", "deepseek (токен)", "shop (токен)")):
            server.LANG.code = lang
            for text in (server.adopt_warning(row, dest), server.mismatch(row, dest, "Desktop")):
                with self.subTest(lang=lang, text=text):
                    self.assertIn(f"“{one}”" if lang == "en" else f"«{one}»", text)
                    self.assertIn(f"“{two}”" if lang == "en" else f"«{two}»", text)


if __name__ == "__main__":
    unittest.main()
