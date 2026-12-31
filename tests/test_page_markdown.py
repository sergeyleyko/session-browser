"""Inline markdown of the transcript view: page.html's own `inline` under node; expected HTML is written by hand."""
import json
import unittest

from page_harness import NODE, block_source, function_source, run_node, statement_source


def link(path, label):
    return f'<a href="#" class="ref" data-file="{path}" title="Open: {path}">{label}</a>'


@unittest.skipUnless(NODE, "node is not installed")
class InlineTest(unittest.TestCase):
    def render(self, *texts):
        source = "\n".join([block_source("i18n"), statement_source("const esc "), function_source("emphasize"), function_source("inline")])
        return json.loads(run_node(f"{source}\nprocess.stdout.write(JSON.stringify({json.dumps(texts)}.map(inline)));\n"))

    def check(self, *cases):
        for (text, html), got in zip(cases, self.render(*(c[0] for c in cases))):
            with self.subTest(text):
                self.assertEqual(got, html)

    def test_a_link_target_and_its_label_keep_underscores_and_stars(self):
        self.check(
            ("[init](pkg/__init__.py)", link("pkg/__init__.py", "init")),
            ("[pkg/__init__.py](pkg/__init__.py)", link("pkg/__init__.py", "pkg/__init__.py")),
            ("[t](src/__tests__/a.js)", link("src/__tests__/a.js", "t")),
            ("[g](<a **b** c/d_e_.txt>)", link("a **b** c/d_e_.txt", "g")),
            ("[w](https://x.test/_a_/__b__)",
             '<a href="https://x.test/_a_/__b__" target="_blank" rel="noreferrer">w</a>'),
        )

    def test_paths_in_prose_are_not_emphasized(self):
        self.check(
            ("see pkg/__init__.py", "see pkg/__init__.py"),
            ("__init__.py and __main__.py", "__init__.py and __main__.py"),
            ("src/__tests__/a.js", "src/__tests__/a.js"),
            (r"D:\p\__pycache__\x", r"D:\p\__pycache__\x"),
            ("a/_private_/b and _conf_.py", "a/_private_/b and _conf_.py"),
        )

    def test_emphasis_still_works_around_and_inside_links(self):
        self.check(
            ("__bold__.", "<b>bold</b>."),
            ("(__bold__) and _it_, _it_.", "(<b>bold</b>) and <i>it</i>, <i>it</i>."),
            ("**[a](b)**", "<b>" + link("b", "a") + "</b>"),
            ("[**a** and *i*](b)", link("b", "<b>a</b> and <i>i</i>")),
            ("**see** `x_y_` [`c_d`](e)", "<b>see</b> <code>x_y_</code> " + link("e", "<code>c_d</code>")),
        )

    def test_placeholder_characters_in_a_transcript_are_dropped(self):
        self.check(("a\u00027\u0002 b\u00013\u0001", "a7 b3"))


if __name__ == "__main__":
    unittest.main()
