"""Tests for GET /api/session/<id>/export: a session as a markdown download, on a real server.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_export_web.py
"""
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

from sessionbrowser import server

SID = "cccccccc-0000-0000-0000-000000000001"


class ExportRouteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, SID + ".jsonl")
        lines = [
            {"type": "user", "timestamp": "2026-11-26T10:00:00Z", "message": {"role": "user", "content": "hello there"}},
            {"type": "assistant", "timestamp": "2026-11-26T10:00:05Z",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "a reply"}]}},
        ]
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
        # a Cyrillic title on purpose: the download's file name must survive an ASCII-only header
        row = {"id": SID, "title": "Тест: экспорт", "cwd": "D:\\work\\x", "branch": "main", "path": self.path,
               "first_ms": 1, "last_ms": 2}
        patch = mock.patch.object(server.State, "rows", {SID: row})
        patch.start()
        self.addCleanup(patch.stop)
        self.srv = server.Server(("127.0.0.1", 0), server.Handler)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close(), t.join(5)))

    def get(self, path, token=True, host=None, lang=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Host": host or f"127.0.0.1:{self.port}"}
            if lang:
                headers["X-Lang"] = lang
            if token:
                headers["X-Token"] = server.TOKEN
            c.request("GET", path, headers=headers)
            r = c.getresponse()
            return r.status, r.getheader("Content-Type"), r.getheader("Content-Disposition"), r.read().decode("utf-8")
        finally:
            c.close()

    def test_returns_markdown_attachment(self):
        code, ctype, disp, body = self.get(f"/api/session/{SID}/export")
        self.assertEqual(code, 200)
        self.assertTrue(ctype.startswith("text/markdown"), ctype)
        self.assertTrue(body.startswith("# Тест: экспорт\n"))
        self.assertIn("hello there", body)
        self.assertIn("a reply", body)
        self.assertTrue(disp.startswith("attachment;"), disp)
        name = urllib.parse.unquote(disp.split("filename*=UTF-8''", 1)[1])
        self.assertEqual(name, f"Тест экспорт ({SID}).md")
        disp.encode("ascii")  # the header itself must be plain ascii

    def test_html_format_is_an_attachment_too(self):
        code, ctype, disp, body = self.get(f"/api/session/{SID}/export?format=html")
        self.assertEqual(code, 200)
        self.assertTrue(ctype.startswith("text/html"), ctype)
        self.assertTrue(body.startswith("<!doctype html>"))
        self.assertTrue(disp.startswith("attachment;") and disp.endswith(".html"), disp)
        self.assertIn("hello there", body)

    def test_unknown_format_is_refused(self):
        code, _, _, body = self.get(f"/api/session/{SID}/export?format=pdf")
        self.assertEqual(code, 400)
        self.assertIn("error", json.loads(body))

    def test_language_follows_the_page(self):
        en = self.get(f"/api/session/{SID}/export", lang="en")[3]
        self.assertIn("## You", en)
        self.assertIn("- Folder: ", en)
        ru = self.get(f"/api/session/{SID}/export", lang="ru")[3]  # Russian on purpose: labels come from the catalog
        self.assertIn("## Вы", ru)
        self.assertIn("- Папка: ", ru)
        self.assertIn("- Ветка: ", ru)

    def test_token_and_host_are_checked(self):
        self.assertEqual(self.get(f"/api/session/{SID}/export", token=False)[0], 403)
        self.assertEqual(self.get(f"/api/session/{SID}/export", host="evil.example:80")[0], 403)

    def test_unknown_session_is_an_error_not_a_crash(self):
        # a session whose id is "export" exists, so the old reader route would have found it
        with mock.patch.dict(server.State.rows, {"export": dict(server.State.rows[SID], id="export")}):
            code, _, _, body = self.get("/api/session/nope/export")
        self.assertEqual(code, 400)
        self.assertIn("error", json.loads(body))

    def test_the_reader_route_still_works(self):
        code, _, _, body = self.get(f"/api/session/{SID}")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["total"], 2)


if __name__ == "__main__":
    unittest.main()
