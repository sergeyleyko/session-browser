"""Theme button of page.html: which theme shows and what a click switches to.

`effectiveTheme(stored, systemDark)` and `nextTheme(stored, systemDark)` live in page.html between the `// <theme>` and
`// </theme>` markers and use no DOM; each test runs that block under node.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessionbrowser", "page.html")
NODE = shutil.which("node")


def block():
    with open(PAGE, encoding="utf-8") as f:
        text = f.read()
    return text[text.index("// <theme>"):text.index("// </theme>")]


@unittest.skipUnless(NODE, "node is not installed")
class ThemeTest(unittest.TestCase):
    def js(self, expr):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.js")
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(block() + f"\nprocess.stdout.write(JSON.stringify({expr}));\n")
            out = subprocess.run([NODE, path], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        return json.loads(out.stdout.decode("utf-8"))

    def test_nothing_chosen_follows_the_system(self):
        self.assertEqual(self.js('[effectiveTheme(null, true), effectiveTheme(null, false)]'), ["dark", "light"])

    def test_a_choice_beats_the_system(self):
        self.assertEqual(self.js('[effectiveTheme("light", true), effectiveTheme("dark", false)]'), ["light", "dark"])

    def test_junk_in_storage_is_ignored(self):
        self.assertEqual(self.js('[effectiveTheme("blue", true), effectiveTheme("", false), effectiveTheme(5, true)]'), ["dark", "light", "dark"])

    def test_a_click_switches_to_the_other_theme(self):
        self.assertEqual(self.js('[nextTheme(null, true), nextTheme(null, false), nextTheme("light", true), nextTheme("dark", false)]'),
                         ["light", "dark", "dark", "light"])


class PageWiring(unittest.TestCase):
    """The theme is applied before the page paints (no flash) and both stylesheets know the forced theme."""

    def setUp(self):
        with open(PAGE, encoding="utf-8") as f:
            self.text = f.read()

    def test_a_forced_theme_has_its_own_variables_and_the_system_one_yields(self):
        self.assertIn(':root[data-theme="dark"]{', self.text)
        self.assertIn(':root:not([data-theme="light"]){', self.text)

    def test_the_stored_theme_is_applied_in_the_head_before_the_body(self):
        head = self.text[:self.text.index("<body")]
        self.assertIn("sbTheme", head)


if __name__ == "__main__":
    unittest.main()
