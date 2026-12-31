"""Folder tree of the folder filter in page.html: which rows the menu shows and which sessions a chosen root takes in.

The functions live in page.html between the `// <dir-tree>` and `// </dir-tree>` markers and use no DOM; each test
runs that block under node with one expression and compares the JSON result with hand-written expected values.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessionbrowser", "page.html")
NODE = shutil.which("node")


def dir_tree_block():
    with open(PAGE, encoding="utf-8") as f:
        text = f.read()
    start, end = text.index("// <dir-tree>"), text.index("// </dir-tree>")
    return text[start:end]


@unittest.skipUnless(NODE, "node is not installed")
class DirTreeTest(unittest.TestCase):
    def js(self, expr):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.js")
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(dir_tree_block() + f"\nprocess.stdout.write(JSON.stringify({expr}));\n")
            out = subprocess.run([NODE, path], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        return json.loads(out.stdout.decode("utf-8"))

    def tree(self, entries):
        return self.js(f"dirTree({json.dumps(entries)})")

    def test_common_parents_are_added_only_where_branches_meet(self):
        rows = self.tree([
            ["d:/personal/a", "D:\\personal\\a", 3],
            ["d:/personal/b", "D:\\personal\\b", 2],
            ["d:/work/x", "D:\\work\\x", 4],
            ["c:/users/me/proj", "C:\\Users\\me\\proj", 1],
        ])
        # d: has two branches (personal, work), d:/personal has two (a, b); d:/work and c:/users have one each
        self.assertEqual([r["k"] for r in rows], ["c:/users/me/proj", "d:", "d:/personal", "d:/personal/a", "d:/personal/b", "d:/work/x"])
        by = {r["k"]: r for r in rows}
        self.assertEqual([by[k]["depth"] for k in ["c:/users/me/proj", "d:", "d:/personal", "d:/personal/a", "d:/work/x"]], [0, 0, 1, 2, 1])
        self.assertEqual((by["d:"]["n"], by["d:"]["total"], by["d:"]["kids"]), (0, 9, True))
        self.assertEqual((by["d:/personal"]["total"], by["d:/personal/a"]["total"], by["d:/personal/a"]["kids"]), (5, 3, False))
        # a parent nobody worked in takes its spelling from a session's folder; a bare drive gets its backslash
        self.assertEqual((by["d:"]["label"], by["d:/personal"]["label"]), ("D:\\", "D:\\personal"))
        self.assertEqual((by["d:/personal"]["rel"], by["d:/personal/a"]["rel"], by["d:/work/x"]["rel"]), ("personal", "a", "work\\x"))

    def test_folder_with_sessions_and_subfolders_counts_both(self):
        rows = self.tree([
            ["d:/personal/sb", "D:\\personal\\sb", 5],
            ["d:/personal/sb/.claude/worktrees/w1", "D:\\personal\\sb\\.claude\\worktrees\\w1", 2],
        ])
        by = {r["k"]: r for r in rows}
        self.assertEqual(sorted(by), ["d:/personal/sb", "d:/personal/sb/.claude/worktrees/w1"])
        self.assertEqual((by["d:/personal/sb"]["n"], by["d:/personal/sb"]["total"], by["d:/personal/sb"]["kids"]), (5, 7, True))
        self.assertEqual(by["d:/personal/sb/.claude/worktrees/w1"]["depth"], 1)

    def test_name_sharing_a_prefix_is_not_a_subfolder(self):
        rows = self.tree([
            ["d:/personal", "D:\\personal", 1],
            ["d:/personal-x", "D:\\personal-x", 1],
            ["d:/personalops", "D:\\personalops", 1],
            ["d:/personal/a", "D:\\personal\\a", 1],
        ])
        # d:/personal's subtree stays together even though "-" sorts before "/"
        self.assertEqual([r["k"] for r in rows], ["d:", "d:/personal", "d:/personal/a", "d:/personal-x", "d:/personalops"])
        by = {r["k"]: r for r in rows}
        self.assertEqual((by["d:/personal"]["total"], by["d:/personal-x"]["depth"], by["d:/personalops"]["depth"]), (2, 1, 1))

    def test_posix_paths_get_no_empty_root(self):
        rows = self.tree([["/home/u/a", "/home/u/a", 1], ["/home/u/b", "/home/u/b", 1], ["", "?", 4]])
        self.assertEqual([r["k"] for r in rows], ["", "/home/u", "/home/u/a", "/home/u/b"])
        by = {r["k"]: r for r in rows}
        self.assertEqual((by["/home/u"]["label"], by["/home/u"]["total"], by[""]["kids"]), ("/home/u", 2, False))

    def test_root_takes_in_itself_and_subfolders_only(self):
        keys = ["d:/personal", "d:/personal/a", "d:/personal/a/b", "d:/personalops", "d:/de", "d:", "", "d:/work"]
        got = self.js(f"{json.dumps(keys)}.filter(k => dirMatch(k, new Set(), new Set(['d:/personal'])))")
        self.assertEqual(got, ["d:/personal", "d:/personal/a", "d:/personal/a/b"])

    def test_exact_folders_and_roots_combine(self):
        keys = ["d:/personal", "d:/personal/a", "d:/work", "d:/work/x", "c:/x"]
        got = self.js(f"{json.dumps(keys)}.filter(k => dirMatch(k, new Set(['d:/work']), new Set(['d:/personal/a'])))")
        self.assertEqual(got, ["d:/personal/a", "d:/work"])

    def test_drive_root_takes_in_the_whole_drive(self):
        keys = ["d:", "d:/personal/a", "c:/x", "d:x"]
        got = self.js(f"{json.dumps(keys)}.filter(k => dirMatch(k, new Set(), new Set(['d:'])))")
        self.assertEqual(got, ["d:", "d:/personal/a"])


if __name__ == "__main__":
    unittest.main()
