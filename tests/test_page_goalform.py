"""Saving a goal from its panel sends only what was changed there: page.html's own `renderPanel` and the button handler
run under node over a stand-in form.
"""
import json
import unittest

from page_harness import NODE, block_source, function_source, run_node, statement_source

FUNCTIONS = ("renderPanel", "goalAct", "goalButton")

# The form's fields are rebuilt from the panel's HTML, as a browser would build them.
STUBS = r"""
const els = {};
function element() {
  const classes = new Set();
  return {value: "", defaultValue: "", innerHTML: "", textContent: "", dataset: {},
          classList: {add: c => classes.add(c), remove: c => classes.delete(c)}};
}
const unescape = t => t.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
let form = {};
const body = element();
let bodyHtml = "";
Object.defineProperty(body, "innerHTML", {get: () => bodyHtml, set: html => {
  bodyHtml = html; form = {};
  const field = (id, value) => { form[id] = Object.assign(element(), {value, defaultValue: value}); };
  const title = /id="geTitle" value="([^"]*)"/.exec(html);
  if (title) field("geTitle", unescape(title[1]));
  const desc = /<textarea id="geDesc"[^>]*>([\s\S]*?)<\/textarea>/.exec(html);
  // as an HTML parser does: CRLF becomes LF, and one new line right after <textarea> is not part of the text
  if (desc) field("geDesc", unescape(desc[1]).replace(/\r\n?/g, "\n").replace(/^\n/, ""));
  for (const [, id, inner] of html.matchAll(/<select id="(ge\w+)">([\s\S]*?)<\/select>/g)) {
    const chosen = /<option value="([^"]*)"[^>]* selected/.exec(inner);
    field(id, chosen ? chosen[1] : "");
  }
}});
const $ = id => id === "gpbody" ? body : /^ge[A-Z]/.test(id) ? form[id] || null : /^gp[A-Z]/.test(id) && !["gpanel", "gptitle", "gpmeta"].includes(id) ? null : els[id] || (els[id] = element());
let node = {title: 'Basket "v2"', description: "line one\r\nline two", kind: "project", status: "active", side: "work", criteria: []};
const G = {sel: "basket", newNode: false, side: "", data: {links: []}, feedN: new Map()};
const sent = [], toasts = [];
const api = async (path, b) => { sent.push(b); return {goals: G.data, message: "saved"}; };
const renderGoals = () => renderPanel();
const toast = m => toasts.push(m);
const gN = () => node, badges = () => "", gMeasure = () => "", gUps = () => [], gDowns = () => [];
const nodeOptions = () => "", edgeRow = () => "", linkHtml = () => "", feedHtml = () => "";
const kindL = x => x, statusL = x => x, sideL = x => x;
const save = () => goalButton({dataset: {a: "n-save"}, closest: () => null});
"""


@unittest.skipUnless(NODE, "node is not installed")
class SaveGoalTest(unittest.TestCase):
    def run_steps(self, body):
        source = "\n".join([block_source("i18n"), statement_source("const esc "), statement_source("const KEEP_FIELDS"),
                            statement_source("const opts ")]
                           + [function_source(n) for n in FUNCTIONS])
        script = (f"{STUBS}\n{source}\n(async () => {{\n{body}\n"
                  "process.stdout.write(JSON.stringify({sent, toasts}));\n})();\n")
        return json.loads(run_node(script))

    def test_only_the_changed_field_is_sent(self):
        """Another tab paused the goal meanwhile: saving a new title here must not make it active again."""
        out = self.run_steps("""renderPanel(); $("geTitle").value = "Basket v3"; await save();""")
        self.assertEqual(out["sent"], [{"action": "node_update", "node_id": "basket", "title": "Basket v3"}])

    def test_every_field_that_was_changed_is_sent(self):
        out = self.run_steps("""renderPanel();
            $("geDesc").value = "new"; $("geKind").value = "area"; $("geStatus").value = "done";
            $("geSide").value = "shared"; await save();""")
        self.assertEqual(out["sent"], [{"action": "node_update", "node_id": "basket", "description": "new",
                                        "kind": "area", "status": "done", "side": "shared"}])

    def test_nothing_changed_sends_nothing(self):
        out = self.run_steps("""renderPanel(); await save();""")
        self.assertEqual(out, {"sent": [], "toasts": ["Nothing changed"]})

    def test_a_description_that_begins_with_a_new_line_is_not_taken_for_a_change(self):
        out = self.run_steps("""node = {...node, description: "\\nsecond line"}; renderPanel(); await save();
            node = {...node, description: "\\r\\nsecond line"}; renderPanel(); await save();""")
        self.assertEqual(out["sent"], [])

    def test_typed_text_kept_over_a_redraw_is_still_sent_alone(self):
        out = self.run_steps("""renderPanel(); $("geTitle").value = "Typed";
            node = {...node, status: "paused"}; renderPanel(); await save();""")
        self.assertEqual(out["sent"], [{"action": "node_update", "node_id": "basket", "title": "Typed"}])


if __name__ == "__main__":
    unittest.main()
