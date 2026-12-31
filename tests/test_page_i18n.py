"""How page.html shows its texts: the static markup is put into the chosen language once, the labels the server sends
are translated by name, months keep each language's spelling, and a filter saved under an old label still works.
"""
import json
import unittest

from page_harness import NODE, PAGE, block_source, function_source, run_node, statement_source

# a stand-in DOM: elements with attributes and child nodes
DOM = r"""
const text = v => ({nodeType: 3, nodeValue: v});
const el = (tagName, attrs, ...childNodes) => ({nodeType: 1, tagName, attrs, childNodes,
  getAttribute: a => Object.hasOwn(attrs, a) ? attrs[a] : null, setAttribute: (a, v) => { attrs[a] = v; }});
"""


def run(script):
    return json.loads(run_node(block_source("i18n") + "\n" + script))


@unittest.skipUnless(NODE, "node is not installed")
class StaticMarkupTest(unittest.TestCase):
    CAT = {"Hide": "Ausblenden", "Find": "Suchen", "Shop": "Laden", "settled|plural": "viele", "settled": "eine"}

    def translate(self, cat):
        body = f"""
            {DOM}
            CAT = {json.dumps(cat)};
            const script = el("SCRIPT", {{}}, text("Hide"));
            const body = el("BODY", {{}},
              el("BUTTON", {{title: "Find", "aria-label": "Find", placeholder: "other"}}, text("\\n  Hide ")),
              el("OPTION", {{"data-i18n": "settled|plural"}}, text("settled")),
              script);
            const document = {{body, title: "Shop"}};
            {function_source("translateStatic")}
            translateStatic();
            const later = el("DIV", {{title: "Hide"}}, text("Hide"));  // a session titled like a button
            body.childNodes.push(later);
            const [button, option] = body.childNodes;
            process.stdout.write(JSON.stringify([button.childNodes[0].nodeValue, button.attrs, option.childNodes[0].nodeValue,
              script.childNodes[0].nodeValue, document.title, later.childNodes[0].nodeValue, later.attrs.title]));
        """
        return run(body)

    def test_texts_and_tooltips_are_translated_with_their_spaces(self):
        self.assertEqual(self.translate(self.CAT),
                         ["\n  Ausblenden ", {"title": "Suchen", "aria-label": "Suchen", "placeholder": "other"},
                          "viele", "Hide", "Laden", "Hide", "Hide"])

    def test_without_a_catalog_the_markup_stays(self):
        self.assertEqual(self.translate(None)[:3],
                         ["\n  Hide ", {"title": "Find", "aria-label": "Find", "placeholder": "other"}, "settled"])

    def test_it_runs_once_before_the_sessions_are_drawn(self):
        start = statement_source("loadCatalog().then", "});")
        stubs = """
            const calls = [], note = name => () => { calls.push(name); };
            const loadCatalog = () => ({then: fn => fn()}), translateStatic = note("static"), load = note("load");
            const restoreFilters = () => {}, setTab = () => {}, setInterval = () => {}, setFullIcon = () => {};
            const dots = () => "", $ = () => ({}), S = {}, G = {}, api = () => new Promise(() => {}), localStorage = null;
        """
        self.assertEqual(run(stubs + start + "\nprocess.stdout.write(JSON.stringify(calls));"), ["static", "load"])

    def test_nothing_watches_the_page_to_rewrite_its_texts(self):
        with open(PAGE, encoding="utf-8") as f:
            page = f.read()
        self.assertEqual(page.count("new MutationObserver"), 1)  # the drawer's tab strip follows data-view
        self.assertEqual(page.count("translateStatic();"), 1)  # its one call


@unittest.skipUnless(NODE, "node is not installed")
class ServerLabelTest(unittest.TestCase):
    CAT = {"Console": "Konsole", "unknown": "unbekannt", "(console)": "(Konsole)", "(token)": "(Schluessel)"}

    def test_only_the_labels_of_the_server_are_translated(self):
        given = ["Console", "unknown", "VS Code (console)", "me@example.com (token)", "Consoles", "unknown shop",
                 "Desktop", "(console) Shop", ""]
        got = run(f"CAT = {json.dumps(self.CAT)}; process.stdout.write(JSON.stringify({json.dumps(given)}.map(appLabel)));")
        self.assertEqual(got, ["Konsole", "unbekannt", "VS Code (Konsole)", "me@example.com (Schluessel)", "Consoles",
                               "unknown shop", "Desktop", "(console) Shop", ""])


@unittest.skipUnless(NODE, "node is not installed")
class ServerTextTest(unittest.TestCase):
    CAT = {"You:": "Du:", "no estimate": "keine Schaetzung"}

    def test_the_prefix_of_a_snippet_is_translated_and_the_message_is_not(self):
        source = "\n".join([statement_source("const esc "), block_source("search-terms"), function_source("snippet")])
        got = run(f"CAT = {json.dumps(self.CAT)}; const S = {{words: ['shop'], snip: {{a: 'You: the shop, You: two', b: 'Claude: shop'}}}};\n"
                  f"{source}\nprocess.stdout.write(JSON.stringify([snippet({{id: 'a'}}), snippet({{id: 'b'}})]));")
        self.assertEqual(got, ['<div class="sub snip">Du: the <mark>shop</mark>, You: two</div>',
                               '<div class="sub snip">Claude: <mark>shop</mark></div>'])

    def test_only_a_summary_the_server_marks_as_its_own_is_a_key(self):
        source = "\n".join([statement_source("const esc "), statement_source("const summaryHtml ")])
        got = run(f"CAT = {json.dumps(self.CAT)};\n{source}\nprocess.stdout.write(JSON.stringify(["
                  "summaryHtml({summary: 'no estimate', own_summary: true}), summaryHtml({summary: 'no estimate'}),"
                  " summaryHtml({summary: '<b>', own_summary: false})]));")
        self.assertEqual(got, ["keine Schaetzung", "no estimate", "&lt;b&gt;"])


@unittest.skipUnless(NODE, "node is not installed")
class CallSiteTest(unittest.TestCase):
    """Where the page must ask for a translation: the links' own summaries, the counters, the header of a request."""

    def test_the_programs_summary_in_the_panel_and_the_feed(self):
        source = "\n".join([statement_source(p) for p in ("const esc ", "const summaryHtml ", "const gN ", "const gTitle ",
                                                          "const gSideOk ", "const statusL ", "const lstatusL ", "const FEED_STEP ")]
                           + [function_source("linkHtml"), function_source("feedHtml")])
        got = run("""
            CAT = {"reclassified": "neu"};
            const whenWd = () => "", linkMoveOptions = () => "", nodes = {a: {title: "A", status: "active", side: "work", criteria: []}};
            const link = (s, own) => ({session_id: s, node_id: "a", status: "accepted", source: "manual", summary: "reclassified", own_summary: own});
            const G = {side: "", feedN: new Map(), data: {nodes, feed: {a: [["s1", "a"], ["s2", "a"]]}, links: [link("s1", true), link("s2", false)]}};
        """ + source + """
            const shown = html => [...html.matchAll(/class="gsum gu">([^<]*)</g)].map(m => m[1]);
            process.stdout.write(JSON.stringify([shown(linkHtml(G.data.links[0], "node")), shown(linkHtml(G.data.links[1], "inbox")), shown(feedHtml("a"))]));""")
        self.assertEqual(got, [["neu"], ["reclassified"], ["neu", "reclassified"]])

    def test_one_session_and_several(self):
        got = run("""
            const day = () => "", tokens = () => "", nodes = {a: {kind: "area"}}, gN = id => nodes[id];
            const G = {data: {progress: {}, contrib: {a: {sessions: 1}}}};
        """ + function_source("gMeasure") + """
            const one = gMeasure("a"); G.data.contrib.a.sessions = 2;
            process.stdout.write(JSON.stringify([one, gMeasure("a")].map(x => String(x).replace(/<[^>]*>/g, "").trim())));""")
        self.assertEqual(got, ["1 session", "2 sessions"])

    def test_a_request_names_the_language(self):
        got = run("""
            const TOKEN = "t", LANG = "ru"; let sent;
            const fetch = (path, opt) => { sent = opt.headers; return Promise.resolve({ok: true, status: 200, json: () => Promise.resolve({})}); };
        """ + function_source("api") + """
            api("/api/goals").then(() => process.stdout.write(JSON.stringify(sent)));""")
        self.assertEqual(got, {"X-Token": "t", "X-Lang": "ru"})


@unittest.skipUnless(NODE, "node is not installed")
class FullscreenKeyTest(unittest.TestCase):
    def test_the_f_key_works_on_any_keyboard_layout(self):
        stubs = """
            const document = {}, S = {sel: "a"}, goalsOn = () => false;
            let n = 0; const toggleFull = () => n++;
            const press = (key, code) => { document.onkeydown({key, code, target: {tagName: "BODY"}}); return n; };
        """
        source = statement_source("document.onkeydown")
        got = run(stubs + source + "\nprocess.stdout.write(JSON.stringify("
                  "[press('f', 'KeyF'), press('\\u0430', 'KeyF'), press('f', ''), press('g', 'KeyG')]));")
        self.assertEqual(got, [1, 2, 3, 3])


@unittest.skipUnless(NODE, "node is not installed")
class MonthTest(unittest.TestCase):
    KEY = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec"

    def days(self, lang, cat):
        source = "\n".join([statement_source("const MONTHS "), function_source("day")])
        return run(f"let LANG = {json.dumps(lang)}; CAT = {json.dumps(cat)};\n{source}\n"
                   "process.stdout.write(JSON.stringify([day(new Date(2026, 10, 17).getTime()),"
                   " day(new Date(2026, 4, 3).getTime(), true), day(0)]));")

    def test_english(self):
        self.assertEqual(self.days("en", None), ["17 Nov", "3 May 2026", ""])

    def test_a_catalog_with_month_names_uses_them(self):
        with open(PAGE.replace("page.html", "locales/ru.json"), encoding="utf-8") as f:
            ru = json.load(f)
        self.assertEqual(self.days("ru", ru), ["17 ноя", "3 мая 2026", ""])

    def test_a_catalog_without_them_leaves_it_to_the_browser(self):
        self.assertEqual(self.days("de", {})[0], "17. Nov.")


@unittest.skipUnless(NODE, "node is not installed")
class SavedFilterTest(unittest.TestCase):
    """The app filter is saved as the label itself, and labels used to be Russian."""

    def restored(self, saved, options):
        stubs = f"""
            const localStorage = {{getItem: () => {json.dumps(json.dumps({"fApp": saved}))}}};
            const el = {{value: "", options: [], set innerHTML(h) {{
              this.options = [...h.matchAll(/<option value="([^"]*)"/g)].map(m => ({{value: m[1]}})); }}}};
            const $ = () => el, esc = String;
        """
        body = (f"fillSelect('fApp', 'all', {json.dumps([[o, o, 1] for o in options])});"
                "process.stdout.write(JSON.stringify(el.value));")
        return run(stubs + block_source("saved-filters") + function_source("fillSelect") + "\n" + body)

    def test_an_old_label_selects_the_new_option(self):
        for old, new in (("Консоль", "Console"), ("неизвестно", "unknown"), ("VS Code (консоль)", "VS Code (console)"),
                         ("IDE (консоль)", "IDE (console)")):
            with self.subTest(old):
                self.assertEqual(self.restored(old, ["Desktop", new]), new)

    def test_a_current_label_is_kept(self):
        self.assertEqual(self.restored("Desktop", ["Desktop", "Console"]), "Desktop")


if __name__ == "__main__":
    unittest.main()
