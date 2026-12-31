"""Search terms on the page (page.html between `// <search-terms>` and `// </search-terms>`): they must split a query
like the server's `parse_query` and make one regex for the snippet and the in-message highlight. Pure JS, run under
node; expected values are written by hand.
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
    return text[text.index("// <search-terms>"):text.index("// </search-terms>")]


@unittest.skipUnless(NODE, "node is not installed")
class SearchTermsTest(unittest.TestCase):
    def run_js(self, expr):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.js")
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(block() + f"\nprocess.stdout.write(JSON.stringify({expr}));\n")
            out = subprocess.run([NODE, path], capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        return json.loads(out.stdout.decode("utf-8"))

    def terms(self, q):
        return self.run_js(f"parseTerms({json.dumps(q)})")

    def hits(self, terms, text):
        return self.run_js(f"{json.dumps(text)}.match(termRx({json.dumps(terms)}))")

    def test_quoted_part_is_one_term(self):
        self.assertEqual(self.terms('The "Basket’s  own effect" x'), ["the", "basket's own effect", "x"])

    def test_stray_and_empty_quotes(self):
        self.assertEqual(self.terms('"a b'), ["a", "b"])
        self.assertEqual(self.terms('"  " ""'), [])
        self.assertEqual(self.terms("  "), [])

    def test_regex_matches_the_phrase_across_spelling(self):
        self.assertEqual(self.hits(["basket's own effect"], "see The Basket’s  own\neffect now"),
                         ["Basket’s  own\neffect"])

    def test_regex_does_not_match_scattered_words_as_a_phrase(self):
        self.assertIsNone(self.hits(["own effect"], "own big effect"))

    def test_longest_term_wins_and_specials_are_literal(self):
        self.assertEqual(self.hits(["own", "own effect"], "own effect and own"), ["own effect", "own"])
        self.assertEqual(self.hits(["a.b", "(x)"], "a.b axb (x)"), ["a.b", "(x)"])


if __name__ == "__main__":
    unittest.main()
