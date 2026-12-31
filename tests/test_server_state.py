"""The server's own state files (hidden sessions, colours): a busy or damaged file is never taken for empty and
written over, and two requests at once do not lose each other's change.
"""
import builtins
import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from sessionbrowser import i18n, server
from sessionbrowser.goals import store

SIDS = [f"dddddddd-0000-0000-0000-{i:012d}" for i in range(4)]


class StateFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.colors = os.path.join(self.tmp, "colors.json")
        self.hidden = os.path.join(self.tmp, "hidden.json")
        self.write(self.colors, {"old-1": "red", "old-2": "blue"})
        self.write(self.hidden, {"old-1": 1, "old-2": 2})
        for target, name, value in ((server, "COLORS_FILE", self.colors), (server, "HIDDEN", self.hidden),
                                    (server.State, "rows", {s: {"id": s, "desktop": []} for s in SIDS}),
                                    (server, "rebuild", lambda: None), (store, "RETRY_PAUSE", 0)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, path, data):
        with open(path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def text(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def busy(self, path, times):
        """Reading `path` raises PermissionError `times` times, as a file held by another program does."""
        real, left = builtins.open, [times]

        def fake(file, mode="r", *args, **kwargs):
            if file == path and "r" in mode and left[0]:
                left[0] -= 1
                raise PermissionError(13, "used by another process", file)
            return real(file, mode, *args, **kwargs)
        return mock.patch("builtins.open", fake)

    def changes(self):
        return [("colors", self.colors, lambda sid: server.set_color([sid], "green")),
                ("hidden", self.hidden, lambda sid: server.set_hidden([sid], True, False))]

    def test_file_busy_for_a_moment_keeps_what_it_held(self):
        for name, path, change in self.changes():
            with self.subTest(name), self.busy(path, 3):
                change(SIDS[0])
            self.assertEqual(set(json.loads(self.text(path))), {"old-1", "old-2", SIDS[0]}, name)

    def test_file_busy_for_good_refuses_and_is_not_touched(self):
        for name, path, change in self.changes():
            before = self.text(path)
            with self.subTest(name), self.busy(path, 10 ** 6):
                with self.assertRaises(server.ActionError) as caught:
                    change(SIDS[0])
            self.assertIn(path, str(caught.exception))
            self.assertEqual(self.text(path), before, name)

    def test_damaged_file_refuses_and_is_not_touched(self):
        for bad in ('{"old-1": "re', '["old-1"]'):
            for name, path, change in self.changes():
                self.write(path, bad)
                with self.subTest(name, bad=bad), self.assertRaises(server.ActionError):
                    change(SIDS[0])
                self.assertEqual(self.text(path), bad, name)

    def test_missing_file_is_empty(self):
        for name, path, change in self.changes():
            os.remove(path)
            change(SIDS[0])
            self.assertEqual(list(json.loads(self.text(path))), [SIDS[0]], name)

    def test_two_requests_at_once_keep_both_changes(self):
        for (name, path, change), loader in zip(self.changes(), ("load_colors", "load_hidden")):
            real = getattr(server, loader)

            def slow():
                data = real()
                time.sleep(0.2)  # without a lock the other request reads the same old file meanwhile
                return data

            with self.subTest(name), mock.patch.object(server, loader, slow):
                threads = [threading.Thread(target=change, args=(sid,)) for sid in SIDS[:2]]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(10)
            self.assertEqual(set(json.loads(self.text(path))), {"old-1", "old-2", SIDS[0], SIDS[1]}, name)

    def test_replace_refused_for_a_moment_is_retried(self):
        real, left = os.replace, [2]

        def busy_replace(a, b):
            if left[0]:
                left[0] -= 1
                raise PermissionError(13, "used by another process", b)
            return real(a, b)

        with mock.patch("os.replace", busy_replace):
            server.set_color([SIDS[0]], "green")
        self.assertEqual(json.loads(self.text(self.colors))[SIDS[0]], "green")

    def connect(self):
        srv = server.Server(("127.0.0.1", 0), server.Handler)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(5)))
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        self.addCleanup(c.close)
        return c, {"Host": f"127.0.0.1:{srv.server_address[1]}", "X-Token": server.TOKEN}

    def post(self, path, body):
        c, headers = self.connect()
        c.request("POST", path, json.dumps(body), headers)
        return json.loads(c.getresponse().read())

    def test_the_page_cannot_be_put_in_a_frame(self):
        """A frame on someone's site would let their page place the buttons of this one under the cursor."""
        c, headers = self.connect()
        c.request("GET", "/", headers=headers)
        response = c.getresponse()
        response.read()
        self.assertEqual(response.getheader("X-Frame-Options"), "DENY")

    def test_route_answers_what_changed_and_takes_it_back(self):
        answer = self.post("/api/hide", {"ids": SIDS[:1], "desktop": False})
        self.assertEqual(answer["changed"], {"hidden": SIDS[:1], "records": []})
        self.write(self.hidden, {SIDS[0]: 5, SIDS[1]: 6})
        self.post("/api/unhide", {"ids": [], "undo": answer["changed"]})
        self.assertEqual(json.loads(self.text(self.hidden)), {SIDS[1]: 6})

    def test_messages_say_what_was_done(self):
        self.assertEqual(server.set_color([SIDS[0]], "green"), "Color set: 1")
        self.assertEqual(server.set_color([SIDS[0]], None), "Color removed: 1")
        self.assertEqual(server.set_hidden([SIDS[0]], True, False)[0], "Hidden: 1")
        self.assertEqual(server.set_hidden([SIDS[0]], False, False)[0], "Restored: 1")

    def test_every_language_but_english_has_its_catalog_served(self):
        c, headers = self.connect()

        def get(code):
            c.request("GET", "/api/locale?lang=" + code, headers=headers)
            response = c.getresponse()
            return response.status, json.loads(response.read())

        for code in i18n.CATALOGUED:
            status, catalog = get(code)
            self.assertEqual(status, 200, code)
            self.assertGreater(len(catalog), 300, code)
        self.assertEqual(get("ru")[1]["Sessions"], "Сессии")
        for code in ("en", "xx", "", "../ru"):
            self.assertEqual(get(code)[0], 404, code)

    def test_list_is_still_built_when_a_state_file_cannot_be_read(self):
        self.write(self.colors, "not json")
        self.assertEqual(server.shown_marks(server.load_colors), {})
        self.assertEqual(server.shown_marks(server.load_hidden), {"old-1": 1, "old-2": 2})


class RebuildTest(unittest.TestCase):
    def test_the_list_is_built_when_a_marks_file_is_broken(self):
        """Colours are a small thing: a broken file of theirs must not turn the whole list into an error."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        broken = os.path.join(tmp, "colors.json")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("{half")
        session = {"id": SIDS[0]}
        row = {"id": SIDS[0], "title": "T", "account_label": "deepseek (token)", "app": "Console"}
        for target, name, value in ((server, "COLORS_FILE", broken), (server, "HIDDEN", os.path.join(tmp, "hidden.json")),
                                    (server.State, "rows", {}), (server.State, "hay", {}), (server.State, "meta", {}), (server.si, "load_all_sessions", lambda: ([session], 1)),
                                    (server.si, "desktop_root", lambda: None), (server.si, "cli_current", lambda: None),
                                    (server.si, "build_labels", lambda *a: {}), (server.si, "describe", lambda *a: dict(row)),
                                    (server.t3, "load_threads", dict)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        server.rebuild()
        self.assertEqual(list(server.State.rows), [SIDS[0]])
        # the app and the account are found by the word the page shows: English, Russian, German
        for query in ("console", "консоль", "konsole", "deepseek", "токен"):
            self.assertEqual(server.search(query)["ids"], [SIDS[0]], query)
        self.assertEqual(server.search("shop")["ids"], [])


if __name__ == "__main__":
    unittest.main()
