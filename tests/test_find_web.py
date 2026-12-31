"""A search by content on a real server: a "quoted phrase" is searched as one, and a session opened from the result
comes with the message to scroll to (`?find=`). Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_find_web.py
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

SID = "cccccccc-0000-0000-0000-000000000002"


class FindRouteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, SID + ".jsonl")
        texts = ["the basket’s gain is small", "its own big effect", "filler a", "filler b", "the basket's own effect"]
        lines = []
        for k, t in enumerate(texts):
            if k % 2 == 0:
                lines.append({"type": "user", "timestamp": "2026-11-26T10:00:00Z", "message": {"role": "user", "content": t}})
            else:
                lines.append({"type": "assistant", "timestamp": "2026-11-26T10:00:05Z",
                              "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}})
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
        row = {"id": SID, "title": "t", "path": self.path, "first_ms": 1, "last_ms": 2}
        for name, value in (("rows", {SID: row}), ("hay", {SID: "t " + SID})):
            p = mock.patch.object(server.State, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.srv = server.Server(("127.0.0.1", 0), server.Handler)
        self.port = self.srv.server_address[1]
        t = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close(), t.join(5)))

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request("GET", path, headers={"Host": f"127.0.0.1:{self.port}", "X-Token": server.TOKEN})
            r = c.getresponse()
            return r.status, json.loads(r.read().decode("utf-8"))
        finally:
            c.close()

    def search(self, q):
        return self.get("/api/search?full=1&q=" + urllib.parse.quote(q))[1]

    def test_words_match_scattered_and_phrase_needs_them_together(self):
        self.assertEqual(self.search("the basket's own effect")["ids"], [SID])
        self.assertEqual(self.search('"the basket\'s own effect"')["ids"], [SID])  # the last message has it whole
        self.assertEqual(self.search('"own effect big"')["ids"], [])

    def test_phrase_snippet_is_the_phrase_place(self):
        snip = self.search('"own effect"')["snippets"][SID]
        self.assertEqual(snip, "You: the basket's own effect")

    def test_quick_search_phrase_stays_inside_one_part(self):
        # the quick-search text is built part by part: a phrase must not run from the title into the folder
        hay = server.hay_text(["First Title", "second part", "D:\\a\u2019s"])
        self.assertIn("first title", hay)
        self.assertNotIn("title second", hay)
        self.assertIn("d:\\a's", hay)  # curly apostrophe straight, as in the query
        with mock.patch.object(server.State, "hay", {SID: hay}):
            self.assertEqual(server.search('"first title"')["ids"], [SID])
            self.assertEqual(server.search('"title second"')["ids"], [])
            self.assertEqual(server.search("a's")["ids"], [SID])

    def test_session_comes_with_its_hit_and_loads_back_to_it(self):
        q = urllib.parse.quote('"basket’s gain" "small"')
        code, data = self.get(f"/api/session/{SID}?limit=1&find={q}")
        self.assertEqual(code, 200)
        self.assertEqual((data["hit"], data["start"], len(data["items"])), (0, 0, 5))

    def test_without_find_the_tail_only(self):
        code, data = self.get(f"/api/session/{SID}?limit=1")
        self.assertEqual((code, data["start"], len(data["items"])), (200, 4, 1))
        self.assertNotIn("hit", data)


if __name__ == "__main__":
    unittest.main()
