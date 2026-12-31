"""Languages of the page and the server: the English text in the code is the key of every translation.

The keys are read from the code: `L("...")`, `N("...")` and the static markup of page.html, and the first argument of
`T`, `Text`, `GoalError` and `AdoptError` in the Python files. `ru.json` has exactly those; the other catalogs share one
key set out of them. The page's translator is the `// <i18n>` block of page.html, run here under node.
"""
import ast
import json
import os
import re
import unittest
from html.parser import HTMLParser

from page_harness import NODE, PAGE, block_source, run_node
from sessionbrowser import i18n

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.join(HERE, "sessionbrowser")
HOLE = re.compile(r"\{(\d+)\}")
# I18N_ONLY=de,fr checks just those catalogs (whoever adds a language runs the tests for it alone)
ONLY = [c for c in os.environ.get("I18N_ONLY", "").split(",") if c] or i18n.CATALOGUED
CYRILLIC = re.compile("[\u0400-\u04FF]")
# CLDR plural categories a language uses (a count placeholder may be translated by form)
SLAVIC = {"one", "few", "many", "other"}
PLURALS = {"ar": {"zero", "one", "two", "few", "many", "other"}, "pl": SLAVIC, "uk": SLAVIC, "be": SLAVIC, "ru": SLAVIC}
# letters a Cyrillic language does not have: a catalog containing them was copied from Russian, not translated
NOT_IN = {"uk": re.compile("[ЫыЭэЪъЁё]"), "be": re.compile("[ИиЩщЪъ]")}
# letters only that language has: a real translation uses them
ONLY_IN = {"uk": re.compile("[ІіЇїЄєҐґ]"), "be": re.compile("[ІіЎў]")}
# the Russian text names the program only; the first argument, its English name, has no place in it
FEWER_HOLES = {("ru", "{0} CLI ({1}) was not found in PATH")}
# `L("...")` and `N("...")`; the literals are read as JSON strings, which covers the escapes the page uses
PAGE_KEY = re.compile(r'(?<![\w.$])[LN]\(\s*("(?:[^"\\\n]|\\.)*")')
PYTHON_CALLS = {"T", "Text", "GoalError", "AdoptError"}
LATIN = re.compile("[A-Za-z]")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class Markup(HTMLParser):
    """The texts and tooltips the static HTML of the page shows: what `translateStatic` looks up."""
    VOID = {"meta", "link", "input", "br", "hr", "img"}

    def __init__(self):
        super().__init__()
        self.keys, self.stack = set(), []  # stack: (tag, data-i18n)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for name in ("title", "placeholder", "aria-label"):
            self.add(attrs.get(name))
        if tag not in self.VOID:
            self.stack.append((tag, attrs.get("data-i18n")))

    def handle_endtag(self, tag):
        while self.stack and self.stack.pop()[0] != tag:
            pass

    def handle_data(self, data):
        tag, key = self.stack[-1] if self.stack else ("", None)
        if tag not in ("script", "style") and data.strip():
            self.add(key or data)

    def add(self, text):
        if text and LATIN.search(text):
            self.keys.add(text.strip())


def page_keys():
    text = read(PAGE)
    markup = Markup()
    markup.feed(text[:text.index("\n<script>\n")])
    return markup.keys | {json.loads(m) for m in PAGE_KEY.findall(text)}


def literals(node):
    """The plain string literals an argument can be: itself, or either side of `a if x else b`."""
    if isinstance(node, ast.IfExp):
        return literals(node.body) + literals(node.orelse)
    return [node.value] if isinstance(node, ast.Constant) and isinstance(node.value, str) else []


def python_calls():
    """(file, call) of every call that takes a text of the program first."""
    for folder, _, files in os.walk(PACKAGE):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(folder, name)
            for node in ast.walk(ast.parse(read(path))):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                func = node.func
                if (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)) in PYTHON_CALLS:
                    yield os.path.relpath(path, PACKAGE).replace(os.sep, "/"), node


def python_keys():
    return {key for _, call in python_calls() for key in literals(call.args[0])}


def catalog(code):
    with open(os.path.join(i18n.DIR, code + ".json"), encoding="utf-8") as f:
        return json.load(f)


def holes(s):
    return sorted(set(HOLE.findall(s)))


def forms(v):
    return list(v.values()) if isinstance(v, dict) else [v]


class LanguageList(unittest.TestCase):
    def test_english_is_first_and_the_default(self):
        self.assertEqual(i18n.LANGUAGES[0], ("en", "English"))
        self.assertEqual(i18n.code_of(None), "en")
        self.assertEqual(i18n.code_of("klingon"), "en")
        self.assertEqual(i18n.code_of("de"), "de")

    def test_every_listed_language_but_english_has_a_catalog_file(self):
        self.assertIn("ru", i18n.CATALOGUED)
        for code in i18n.CATALOGUED:
            self.assertTrue(os.path.isfile(os.path.join(i18n.DIR, code + ".json")), code)

    def test_no_stray_catalog_files(self):
        files = {f[:-5] for f in os.listdir(i18n.DIR) if f.endswith(".json")}
        self.assertEqual(files, set(i18n.CATALOGUED) | {"_context"})

    def test_context_notes_are_about_real_keys(self):
        with open(os.path.join(i18n.DIR, "_context.json"), encoding="utf-8") as f:
            notes = json.load(f)
        self.assertEqual(sorted(set(notes) - set(catalog("ru"))), [])
        self.assertTrue(all(isinstance(v, str) and v.strip() for v in notes.values()))

    def test_a_language_the_server_does_not_list_has_no_catalog(self):
        self.assertEqual(i18n.load("en"), {})
        self.assertEqual(i18n.load("../server"), {})


class Keys(unittest.TestCase):
    def test_the_russian_catalog_has_every_key_of_the_code(self):
        have = set(catalog("ru"))
        self.assertEqual(sorted(page_keys() - have), [], "keys of page.html missing in ru.json")
        self.assertEqual(sorted(python_keys() - have), [], "keys of the Python files missing in ru.json")

    def test_the_russian_catalog_has_no_key_the_code_does_not_use(self):
        self.assertEqual(sorted(set(catalog("ru")) - page_keys() - python_keys()), [])

    def test_the_other_catalogs_have_no_dead_key_and_none_that_most_have_is_missing(self):
        """A catalog may be behind ru.json (what it lacks is shown in English), but not behind the others."""
        ru, keys = set(catalog("ru")), {c: set(catalog(c)) for c in i18n.CATALOGUED if c != "ru"}
        common = {k for k in ru if sum(k in have for have in keys.values()) * 2 > len(keys)}
        self.assertGreater(len(common), 300)
        for code in ONLY:
            if code != "ru":
                self.assertEqual(sorted(keys[code] - ru), [], f"{code}: keys the code does not use")
                self.assertEqual(sorted(common - keys[code]), [], f"{code}: keys most catalogs have")

    def test_a_text_of_the_server_is_a_literal(self):
        """`T(f"Opened: {path}")` has no key: it would stay English for ever. Only the command line, which speaks English
        alone, may raise a ready sentence."""
        def ok(node):
            return ok(node.body) and ok(node.orelse) if isinstance(node, ast.IfExp) \
                else isinstance(node, ast.Constant) and isinstance(node.value, str)

        bad = [f"{rel}:{node.lineno}" for rel, node in python_calls()
               if not ok(node.args[0]) and not (isinstance(node.args[0], ast.JoinedStr) and rel == "goals/cli.py")]
        self.assertEqual([b for b in bad if not b.startswith("i18n.py:")], [])

    def test_a_key_of_the_code_is_written_with_double_quotes(self):
        """A key in other quotes would be drawn but never collected above."""
        self.assertEqual(re.findall(r"(?<![\w.$])[LN]\(\s*['`].{0,40}", read(PAGE)), [])

    def test_a_key_needs_no_escaping_in_html(self):
        self.assertEqual(sorted(k for k in page_keys() if re.search('["<&]', k)), [])


class Catalogs(unittest.TestCase):
    def test_a_translation_keeps_the_placeholders_of_its_key(self):
        for code in ONLY:
            for key, v in catalog(code).items():
                for form in forms(v):
                    self.assertIsInstance(form, str, f"{code}: {key!r}")
                    self.assertTrue(form.strip(), f"{code}: empty translation of {key!r}")
                    if (code, key) in FEWER_HOLES:
                        self.assertLessEqual(set(holes(form)), set(holes(key)), f"{code}: {key!r} -> {form!r}")
                    else:
                        self.assertEqual(holes(form), holes(key), f"{code}: {key!r} -> {form!r}")

    def test_a_translation_can_be_put_into_html_as_it_is(self):
        """The page puts translations into markup and attributes without escaping them."""
        for code in ONLY:
            for key, v in catalog(code).items():
                for form in forms(v):
                    self.assertIsNone(re.search('["<&]', form), f"{code}: {key!r} -> {form!r}")

    def test_the_month_names_are_twelve(self):
        key = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec"
        for code in ONLY:
            if key in catalog(code):
                self.assertEqual(len(catalog(code)[key].split(" ")), 12, code)

    def test_a_translation_is_in_its_language_not_in_russian(self):
        for code in ONLY:
            if code in ("ru", "uk", "be", "bg", "sr"):
                continue
            for key, v in catalog(code).items():
                for form in forms(v):
                    self.assertFalse(CYRILLIC.search(form), f"{code}: {key!r} -> {form!r}")

    def test_a_cyrillic_catalog_is_in_its_own_alphabet_not_russian(self):
        for code in NOT_IN:
            if code not in ONLY:
                continue
            texts = [form for v in catalog(code).values() for form in forms(v)]
            for form in texts:
                self.assertFalse(NOT_IN[code].search(form), f"{code}: a letter the language does not have: {form!r}")
            self.assertGreater(sum(bool(ONLY_IN[code].search(t)) for t in texts), len(texts) // 3, code)

    def test_plural_forms_are_categories_of_the_language_and_have_other(self):
        for code in ONLY:
            for key, v in catalog(code).items():
                if isinstance(v, dict):
                    allowed = PLURALS.get(code, {"one", "other"})
                    self.assertLessEqual(set(v), allowed, f"{code}: {key!r}")
                    self.assertIn("other", v, f"{code}: {key!r}")
                    self.assertTrue(HOLE.search(key), f"{code}: plural forms for a text without a count: {key!r}")

    def test_the_server_reads_a_translation_back(self):
        code = i18n.CATALOGUED[0]
        word = "Session"
        self.assertEqual(i18n.tr(word, code), catalog(code)[word] if isinstance(catalog(code)[word], str) else word)
        self.assertEqual(i18n.tr("no such text", code), "no such text")
        self.assertEqual(i18n.tr(word, "en"), word)


@unittest.skipUnless(NODE, "node is not installed")
class Translator(unittest.TestCase):
    def tr(self, cat, calls, lang="de"):
        """`calls`: [[key, arg, ...], ...] -> what `i18nText` returns for each."""
        js = (f"const cat = {json.dumps(cat)}, rules = new Intl.PluralRules({json.dumps(lang)});"
              f"process.stdout.write(JSON.stringify({json.dumps(calls)}.map(([k, ...a]) => i18nText(cat, rules, k, a))));")
        return json.loads(run_node(block_source("i18n") + "\n" + js))

    def test_a_text_the_catalog_has_and_one_it_does_not(self):
        self.assertEqual(self.tr({"Hide": "Ausblenden"}, [["Hide"], ["Hidden"], ["constructor"]]),
                         ["Ausblenden", "Hidden", "constructor"])

    def test_no_catalog_gives_the_english_text(self):
        self.assertEqual(self.tr(None, [["{0} of {1}", 3, 10], ["settled|plural"]]), ["3 of 10", "settled"])

    def test_arguments_go_where_the_translation_puts_them(self):
        self.assertEqual(self.tr({"{0} of {1}": "{1} von {0}"}, [["{0} of {1}", 3, 10]]), ["10 von 3"])

    def test_arguments_are_filled_in_one_pass(self):
        self.assertEqual(self.tr({}, [["{0} and {1}", "{1}", "$&"]]), ["{1} and $&"])

    def test_without_arguments_the_text_is_untouched(self):
        self.assertEqual(self.tr({"Hide": "a {0} b"}, [["Hide"]]), ["a {0} b"])

    def test_an_argument_that_is_a_known_word_is_not_translated(self):
        self.assertEqual(self.tr({"Only {0}": "Nur {0}", "red": "rot"}, [["Only {0}", "red"]]), ["Nur red"])

    def test_a_meaning_suffix_falls_back_to_the_text_before_it(self):
        both = {"settled": "eine", "settled|plural": "viele"}
        self.assertEqual(self.tr(both, [["settled|plural"], ["settled"]]), ["viele", "eine"])
        self.assertEqual(self.tr({"settled": "eine"}, [["settled|plural"]]), ["eine"])
        self.assertEqual(self.tr({}, [["settled|plural"]]), ["settled"])

    def test_plural_forms_follow_the_languages_rules(self):
        cat = {"{0} sessions": {"one": "{0} сессия", "few": "{0} сессии", "many": "{0} сессий", "other": "{0} сессии"}}
        self.assertEqual(self.tr(cat, [["{0} sessions", n] for n in (1, 3, 5, 21, 22)], lang="ru"),
                         ["1 сессия", "3 сессии", "5 сессий", "21 сессия", "22 сессии"])

    def test_a_form_the_catalog_leaves_out_is_other(self):
        self.assertEqual(self.tr({"{0} sessions": {"other": "{0} x"}}, [["{0} sessions", 1]]), ["1 x"])


class PageWiring(unittest.TestCase):
    def setUp(self):
        self.text = read(PAGE)

    def test_the_page_has_no_cyrillic_letter(self):
        self.assertEqual([line for line in self.text.split("\n") if CYRILLIC.search(line)][:5], [])

    def test_the_server_fills_in_the_language_list(self):
        self.assertIn("const LANGS = __LANGS__;", self.text)

    def test_the_page_is_english_until_a_language_is_chosen(self):
        self.assertIn('let LANG = "en";', self.text)
        self.assertIn('<html lang="en">', self.text)
        self.assertNotIn("navigator.language", self.text)

    def test_the_language_is_a_list_not_a_two_way_switch(self):
        self.assertIn('<select id="lang"', self.text)

    def test_page_title_and_heading_are_generic(self):
        self.assertIn("<title>Session Browser</title>", self.text)
        self.assertIn("<h1>Session Browser</h1>", self.text)
        self.assertEqual(catalog("ru")["Session Browser"], "Браузер сессий")


if __name__ == "__main__":
    unittest.main()
