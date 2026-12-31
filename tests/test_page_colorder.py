"""Saved column order of the list in page.html: a column added by a new version must not reset the user's order.

`mergeOrder(saved, defaults)` lives in page.html between the `// <col-order>` and `// </col-order>` markers and uses
no DOM; each test runs that block under node and compares the JSON result with hand-written expected values.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessionbrowser", "page.html")
NODE = shutil.which("node")
D = ["sel", "a", "b", "c", "d", "status"]


def block():
    with open(PAGE, encoding="utf-8") as f:
        text = f.read()
    return text[text.index("// <col-order>"):text.index("// </col-order>")]


@unittest.skipUnless(NODE, "node is not installed")
class MergeOrderTest(unittest.TestCase):
    def merge(self, saved, defaults=D):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.js")
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(block() + f"\nprocess.stdout.write(JSON.stringify(mergeOrder({json.dumps(saved)}, {json.dumps(defaults)})));\n")
            out = subprocess.run([NODE, path], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        return json.loads(out.stdout.decode("utf-8"))

    def test_saved_order_is_kept_when_nothing_changed(self):
        self.assertEqual(self.merge(["sel", "d", "c", "b", "a", "status"]), ["sel", "d", "c", "b", "a", "status"])

    def test_a_new_column_goes_after_its_default_predecessor(self):
        # a user's order from before "status" existed: it lands after "d", its predecessor in the defaults
        self.assertEqual(self.merge(["sel", "d", "c", "b", "a"]), ["sel", "d", "status", "c", "b", "a"])
        self.assertEqual(self.merge(["sel", "a", "d", "b", "c"], ["sel", "a", "b", "c", "d", "x"]), ["sel", "a", "d", "x", "b", "c"])
        self.assertEqual(self.merge(["sel", "b", "a", "c"], ["sel", "a", "n", "b", "c"]), ["sel", "b", "a", "n", "c"])

    def test_a_removed_column_is_dropped(self):
        self.assertEqual(self.merge(["sel", "gone", "c", "a", "b", "d", "status"]), ["sel", "c", "a", "b", "d", "status"])

    def test_sel_is_always_first_and_duplicates_are_dropped(self):
        self.assertEqual(self.merge(["a", "sel", "a", "b", "c", "d", "status"]), ["sel", "a", "b", "c", "d", "status"])

    def test_junk_gives_the_defaults(self):
        for junk in (None, "x", 5, {}, [], [1, 2]):
            self.assertEqual(self.merge(junk), D)

    def test_new_column_without_predecessor_in_saved_goes_last(self):
        self.assertEqual(self.merge(["sel", "a"], ["sel", "a", "b"]), ["sel", "a", "b"])


if __name__ == "__main__":
    unittest.main()
