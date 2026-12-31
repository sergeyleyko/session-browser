"""i18n.tr, Text and TextError: how a text of the program finds its language and its arguments.

Run from the repo root: python -X utf8 -m unittest discover -s tests -p test_texts.py
"""
import json
import unittest
from unittest import mock

from sessionbrowser import i18n
from sessionbrowser.i18n import Text, TextError, tr

CATALOG = {"Moved to {0}": "Перенесено в {0}", "{0} merged into {1}": "в {1} слит {0}", "Shop": "Магазин",
           "{0} files": {"one": "{0} файл", "other": "{0} файлов"}, "empty": "", "{0}": "[{0}]"}


class LabelTest(unittest.TestCase):
    """Names of apps and accounts: only the words the index puts there itself are translated."""

    def test_russian(self):
        for label, expected in (("Console", "Консоль"), ("unknown", "неизвестно"), ("PyCharm (console)", "PyCharm (консоль)"),
                                ("deepseek (token)", "deepseek (токен)"), ("me@example.com", "me@example.com"),
                                ("Consoles", "Consoles"), ("(token) x", "(token) x")):
            with self.subTest(label=label):
                self.assertEqual(i18n.label(label, "ru"), expected)
                self.assertEqual(i18n.label(label, "en"), label)


class TextTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(i18n._cache, {"ru": CATALOG, "de": {}})
        p.start()
        self.addCleanup(p.stop)

    def test_translation_then_arguments(self):
        self.assertEqual(tr("Moved to {0}", "ru", "Shop"), "Перенесено в Shop")  # the argument is not translated
        self.assertEqual(tr("{0} merged into {1}", "ru", "a", "b"), "в b слит a")

    def test_no_translation_is_english(self):
        for code in ("de", "en", "xx"):
            self.assertEqual(tr("Moved to {0}", code, 5), "Moved to 5")
        self.assertEqual(tr("empty", "ru"), "empty")

    def test_braces_inside_an_argument_stay(self):
        self.assertEqual(tr("{0} merged into {1}", "ru", "{1}", "{0}"), "в {0} слит {1}")

    def test_a_text_without_arguments_is_not_a_template(self):
        self.assertEqual(tr("quoted {0} {7}", "en"), "quoted {0} {7}")
        self.assertEqual(Text("quoted {7}"), "quoted {7}")

    def test_a_text_with_plural_forms_uses_the_general_one(self):
        self.assertEqual(tr("{0} files", "ru", 5), "5 файлов")

    def test_text_is_an_english_string_with_a_memory(self):
        t = Text("Moved to {0}", "Shop")
        self.assertEqual(t, "Moved to Shop")
        self.assertEqual(json.dumps({"summary": t}), '{"summary": "Moved to Shop"}')
        self.assertEqual((t.to("ru"), t.to("en"), t.to("de")), ("Перенесено в Shop", "Moved to Shop", "Moved to Shop"))

    def test_a_text_inside_a_text_is_translated(self):
        t = Text("Moved to {0}", Text("Shop"))
        self.assertEqual((str(t), t.to("ru")), ("Moved to Shop", "Перенесено в Магазин"))

    def test_error(self):
        e = TextError("Moved to {0}", "Shop")
        self.assertEqual((str(e), e.to("ru")), ("Moved to Shop", "Перенесено в Shop"))

    def test_unknown_header_is_english(self):
        self.assertEqual([i18n.code_of(h) for h in ("ru", "en", None, "", "../ru", "xx")], ["ru", "en", "en", "en", "en", "en"])


if __name__ == "__main__":
    unittest.main()
