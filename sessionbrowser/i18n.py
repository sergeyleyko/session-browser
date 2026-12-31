"""Languages of the program and its catalogs.

The code is written in English, and an English text is the key of its translations: every other language has
`locales/<code>.json`, English text -> the translation. A text with {0}, {1} is a template whose arguments are put in after
the translation, so a person's own words are never translated. A count as {0} may have plural forms: {"one": ..., "few":
..., "other": ...} (the page picks the form; a text of the server has one). Where one English text needs different
translations, the key says which after a bar: "settled|plural"; English and a catalog without that key use the part
before it (the page only, see its `// <i18n>` block). test_i18n.py reads the keys from the code and keeps the catalogs complete.
English is the default: nothing picks a language from the browser or the system.
"""
import json
import os
import re

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")

# (code, the language's own name), in the order of the page's list: English first, then by how much of the web is written in it
LANGUAGES = [
    ("en", "English"), ("es", "Español"), ("ru", "Русский"), ("de", "Deutsch"), ("ja", "日本語"), ("fr", "Français"),
    ("pt", "Português"), ("zh", "中文"), ("it", "Italiano"), ("tr", "Türkçe"), ("fa", "فارسی"), ("pl", "Polski"),
    ("nl", "Nederlands"), ("id", "Bahasa Indonesia"), ("ar", "العربية"), ("vi", "Tiếng Việt"), ("ko", "한국어"),
    ("uk", "Українська"), ("be", "Беларуская"),
]
# the same languages named in English: what the goal classifier is told to write in (GOALS_LANG)
ENGLISH_NAMES = {
    "en": "English", "es": "Spanish", "ru": "Russian", "de": "German", "ja": "Japanese", "fr": "French",
    "pt": "Portuguese", "zh": "Chinese", "it": "Italian", "tr": "Turkish", "fa": "Persian", "pl": "Polish",
    "nl": "Dutch", "id": "Indonesian", "ar": "Arabic", "vi": "Vietnamese", "ko": "Korean",
    "uk": "Ukrainian", "be": "Belarusian",
}
CODES = [c for c, _ in LANGUAGES]
CATALOGUED = [c for c in CODES if c != "en"]  # the languages that have a catalog file
RTL = ("ar", "fa")  # written right to left
HOLE = re.compile(r"\{(\d+)\}")

_cache = {}


def code_of(header):
    """The language an X-Lang header names; anything unknown or missing is English."""
    return header if header in CODES else "en"


def load(code):
    """The catalog of a language as a dict ({} for English and anything unknown or unreadable)."""
    if code not in CATALOGUED:
        return {}
    if code not in _cache:
        try:
            with open(os.path.join(DIR, code + ".json"), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        _cache[code] = data if isinstance(data, dict) else {}
    return _cache[code]


def _fill(text, args):
    """Arguments into their places, in one pass: a brace inside an argument stays as it is. A text without arguments is
    returned untouched, it may quote anything."""
    return HOLE.sub(lambda m: str(args[int(m.group(1))]), text) if args else text


def tr(key, code, *args):
    """An English text in a language: its translation, else the English itself; then the arguments go in."""
    v = load(code).get(key)
    if isinstance(v, dict):
        v = v.get("other")
    return _fill(v if isinstance(v, str) and v else key, args)


def label(text, code):
    """The name of an app or an account in a language: only the words the index itself puts there ("Console", "unknown",
    "x (token)") are translated. The page's appLabel() is its twin."""
    if text in ("Console", "unknown"):
        return tr(text, code)
    for mark in ("(console)", "(token)"):
        if text.endswith(" " + mark):
            return text[:-len(mark)] + tr(mark, code)
    return text


class Text(str):
    """An English text that remembers its template and arguments, so that the page can have it in another language while
    logs and the command line just print it. An argument that is a Text itself is translated too, any other is not."""
    key: str
    params: tuple

    def __new__(cls, key, *args):
        self = super().__new__(cls, _fill(key, args))
        self.key, self.params = key, args
        return self

    def to(self, code):
        return tr(self.key, code, *(a.to(code) if isinstance(a, Text) else a for a in self.params))


class TextError(Exception):
    """An error whose reason is a Text: str() is the English, to() says it in a language."""

    def __init__(self, text, *args):
        super().__init__(Text(text, *args))

    def to(self, code):
        return self.args[0].to(code)
