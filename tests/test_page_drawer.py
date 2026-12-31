"""The session panel of page.html across the list's automatic re-reads: page.html's own `load`, `openSession`,
`closeDrawer`, `showSessionById` and the panel's handlers run under node over a stand-in DOM.
"""
import json
import re
import unittest

from page_harness import NODE, PAGE, block_source, function_source, run_node, statement_source

FUNCTIONS = ("load", "openSession", "markSel", "closeDrawer", "showSessionById")

# Only what this code touches. Assigning #actions.innerHTML builds fresh #dAcc, #dDesk and #expMenu from the text, as a
# browser would, so anything picked in the old ones is gone.
STUBS = r"""
const els = {};
function element() {
  const classes = new Set();
  return {value: "", checked: false, disabled: false, textContent: "", innerHTML: "", dataset: {}, children: [],
    classList: {add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
                toggle: c => classes.has(c) ? classes.delete(c) : classes.add(c)},
    closest: () => null};
}
let built = {}, drawn = 0, actionsHtml = "";
const actions = element();
Object.defineProperty(actions, "innerHTML", {get: () => actionsHtml, set: html => {
  actionsHtml = html; drawn++; built = {};
  if (html.includes('id="dAcc"')) {
    const options = [...html.matchAll(/<option value="([^"]*)"([^>]*)>/g)];
    const chosen = options.find(o => / selected/.test(o[2])) || options.find(o => !/ disabled/.test(o[2]));
    built.dAcc = Object.assign(element(), {id: "dAcc", value: chosen ? chosen[1] : ""});
  }
  const box = /<input id="dDesk"([^>]*)>/.exec(html);
  if (box) built.dDesk = Object.assign(element(), {id: "dDesk", checked: / checked/.test(box[1]), disabled: / disabled/.test(box[1])});
  if (html.includes('id="expMenu"')) built.expMenu = element();
}});
els.actions = actions;
const INSIDE_ACTIONS = ["dAcc", "dDesk", "expMenu"];
const $ = id => INSIDE_ACTIONS.includes(id) ? built[id] || null : els[id] || (els[id] = element());
const location = {hash: "", pathname: "/", search: ""};
const history = {replaceState: (state, title, url) => {
  const at = url.indexOf("#"); location.hash = at < 0 ? "" : url.slice(at);
}};
const row = (id, more) => ({id, title: id, source: "claude", desktop: [], desktop_state: "none", ...more});
let rows = [row("A"), row("B")], failList = false;
let accounts = [{account: "first", org: "o", label: "first", current: true}, {account: "second", org: "o", label: "second"}];
const api = async () => {
  if (failList) throw new Error("server is down");
  return {sessions: rows.map(r => ({...r})), meta: {scanned: 0, desktop_accounts: accounts.map(a => ({...a}))}};
};
const chats = [], posts = [], hides = [];
const showChat = s => chats.push(s.id);
const post = (path, s, confirmed, extra) => posts.push([path, s.id, extra]);
const hideIds = (ids, hide, desktop) => hides.push([ids, hide, desktop]);
const toast = () => {}, setColor = () => {}, exportSession = () => {}, showInfo = () => {}, toggleFull = () => {};
const esc = String, dots = (cls, color) => String(color || ""), dirKey = () => "", counted = () => [], dirTree = () => [];
const fillSelect = () => {}, renderDirMenu = () => {}, render = () => {};
let searches = 0;
const runSearch = () => searches++;
const setFullIcon = () => {}, applyLayout = () => {}, closeExpMenu = () => {}, resumeCommand = () => "";
const state = () => ({sel: S.sel, open: $("drawer").classList.contains("open"), hash: location.hash, chats: [...chats]});
const panel = () => ({account: $("dAcc") && $("dAcc").value, desk: $("dDesk").checked,
                      menu: $("expMenu").classList.contains("open")});
const click = act => $("actions").onclick({target: {dataset: {act}, closest: () => null}});
const change = (id, props) => { const el = Object.assign($(id), props); $("actions").onchange({target: el}); };
"""


def page_script(body, extra=""):
    source = "\n".join([block_source("i18n"), statement_source("const S = "), statement_source("const WHO = ")]
                       + [function_source(n) for n in FUNCTIONS])
    return (f"{STUBS}\n{source}\n{extra}\n(async () => {{\nconst out = [];\n{body}\n"
            "process.stdout.write(JSON.stringify(out));\n})();\n")


@unittest.skipUnless(NODE, "node is not installed")
class DrawerAddressTest(unittest.TestCase):
    def steps(self, body):
        """Run `body` (JS that pushes onto `out`) with the page's functions; return `out`."""
        return json.loads(run_node(page_script(body)))

    def test_address_opens_its_session_on_the_first_load(self):
        out = self.steps("""
            location.hash = "#B";
            await load(); out.push(state());
            await load(); out.push(state());
        """)
        self.assertEqual(out[0], {"sel": "B", "open": True, "hash": "#B", "chats": ["B"]})
        # the re-read keeps the panel and does not load its chat again
        self.assertEqual(out[1], {"sel": "B", "open": True, "hash": "#B", "chats": ["B"]})

    def test_closed_panel_stays_closed_and_the_address_is_cleared(self):
        out = self.steps("""
            location.hash = "#B";
            await load(); closeDrawer(); out.push(state());
            await load(); out.push(state());
        """)
        self.assertEqual(out[0], {"sel": None, "open": False, "hash": "", "chats": ["B"]})
        self.assertEqual(out[1], {"sel": None, "open": False, "hash": "", "chats": ["B"]})

    def test_link_followed_then_closed_does_not_come_back(self):
        out = self.steps("""
            await load(); showSessionById("A"); out.push(state());
            closeDrawer(); await load(); out.push(state());
        """)
        self.assertEqual(out[0], {"sel": "A", "open": True, "hash": "#A", "chats": ["A"]})
        self.assertEqual(out[1], {"sel": None, "open": False, "hash": "", "chats": ["A"]})

    def test_address_typed_after_the_first_load_is_not_picked_up_by_a_re_read(self):
        out = self.steps("""
            await load(); location.hash = "#A";
            await load(); out.push(state());
        """)
        self.assertEqual(out[0], {"sel": None, "open": False, "hash": "#A", "chats": []})

    def test_address_is_read_by_the_first_load_that_succeeds(self):
        out = self.steps("""
            location.hash = "#A"; failList = true;
            await load(); out.push(state());
            failList = false; await load(); out.push(state());
        """)
        self.assertEqual(out[0], {"sel": None, "open": False, "hash": "#A", "chats": []})
        self.assertEqual(out[1], {"sel": "A", "open": True, "hash": "#A", "chats": ["A"]})

    def test_session_gone_from_the_list_closes_its_panel_and_address(self):
        out = self.steps("""
            await load(); showSessionById("A");
            rows = [row("B")]; await load(); out.push(state());
        """)
        self.assertEqual(out[0], {"sel": None, "open": False, "hash": "", "chats": ["A"]})


@unittest.skipUnless(NODE, "node is not installed")
class DrawerPicksTest(unittest.TestCase):
    """What the user picked in the open panel survives the re-read: “Show in Desktop” must write where they chose."""
    OWN = {"account": "first", "desk": True, "menu": False}       # the defaults for a session with a Desktop record
    PICKED = {"account": "second", "desk": False, "menu": True}
    RECORD = 'desktop: [{account: "other", org: "o"}]'
    PICK = """
        await load(); openSession("A");
        change("dAcc", {value: "second"}); change("dDesk", {checked: false}); $("expMenu").classList.add("open");
    """

    def steps(self, body):
        handlers = statement_source('$("actions").onclick') + "\n" + statement_source('$("actions").onchange')
        script = f'rows = [row("A", {{{self.RECORD}}}), row("B", {{{self.RECORD}}})];\n{body}'
        return json.loads(run_node(page_script(script, handlers)))

    def test_re_read_keeps_the_picks_and_leaves_the_buttons_alone(self):
        out = self.steps(self.PICK + """
            const before = drawn; await load(); out.push(panel(), drawn - before);
            click("adopt"); out.push(posts);
        """)
        self.assertEqual(out[0], self.PICKED)
        self.assertEqual(out[1], 0)  # nothing changed: redrawing would drop the focus and close an open list
        self.assertEqual(out[2], [["/api/desktop-adopt", "A", {"account": "second"}]])

    def test_changed_buttons_carry_the_picks_over(self):
        out = self.steps(self.PICK + """
            rows[0].color = "red"; const before = drawn; await load(); out.push(panel(), drawn - before);
            click("adopt"); click("hide"); out.push(posts, hides);
        """)
        self.assertEqual(out[:2], [self.PICKED, 1])
        self.assertEqual(out[2], [["/api/desktop-adopt", "A", {"account": "second"}]])
        self.assertEqual(out[3], [[["A"], True, False]])

    def test_another_session_gets_its_own_defaults(self):
        out = self.steps(self.PICK + """
            openSession("B"); out.push(panel());
            openSession("A"); out.push(panel());
        """)
        self.assertEqual(out, [self.OWN, self.OWN])

    def test_picked_account_that_got_the_session_is_not_kept(self):
        out = self.steps(self.PICK + """
            rows[0].desktop = [{account: "second", org: "o"}]; await load(); out.push(panel().account);
        """)
        self.assertEqual(out, ["first"])

    def test_checkbox_without_a_desktop_record_stays_unchecked(self):
        out = self.steps(self.PICK + """
            change("dDesk", {checked: true});
            rows[0].desktop = []; await load(); out.push($("dDesk").checked, $("dDesk").disabled);
        """)
        self.assertEqual(out, [False, True])

    def test_an_account_nobody_picked_follows_the_current_one(self):
        out = self.steps("""
            await load(); openSession("A"); out.push(panel().account);
            accounts[0].current = false; accounts[1].current = true; await load(); out.push(panel().account);
        """)
        self.assertEqual(out, ["first", "second"])


@unittest.skipUnless(NODE, "node is not installed")
class UndoHideTest(unittest.TestCase):
    def test_undo_sends_back_exactly_what_the_server_changed(self):
        body = """
            globalThis.answer = {message: "hidden", changed: {hidden: ["A"], records: [["A", "acc", "org"]]}};
            S.checked = new Set(["A", "B"]);
            await hideIds(["A", "B"], true, true, true); await offers[0][1](); out.push(sent.slice(), offers[0][0]);
            answer = {message: "nothing", changed: {hidden: [], records: []}};
            await hideIds(["A"], true, true, true); out.push(offers.length);
        """
        extra = """
            const sent = [], offers = [], api = async (path, b) => { sent.push([path, b]); return answer; };
            const toast = (message, bad, action) => { if (action) offers.push(action); };
            const load = async () => {};
        """
        source = "\n".join([block_source("i18n"), statement_source("const S = "), function_source("hideIds")])
        script = f"{extra}\n{source}\n(async () => {{\nconst out = [];\n{body}\nprocess.stdout.write(JSON.stringify(out));\n}})();\n"
        sent, label, offered = json.loads(run_node(script))
        changed = {"hidden": ["A"], "records": [["A", "acc", "org"]]}
        self.assertEqual(sent, [["/api/hide", {"ids": ["A", "B"], "desktop": True}],
                                ["/api/unhide", {"ids": [], "desktop": True, "undo": changed}]])
        self.assertEqual(label, "Restore")
        self.assertEqual(offered, 2)  # the undo offers its own; an action that changed nothing offers none


@unittest.skipUnless(NODE, "node is not installed")
class ReReadSearchTest(unittest.TestCase):
    """The search over all files takes about a second: the 30 s timer must not repeat it behind the user's back."""
    # the page's own start-up runs, so the timer it sets is the real one
    START = r"""
    const timers = [], setInterval = fn => timers.push(fn), loadCatalog = () => ({then: fn => fn()});
    const translateStatic = () => {}, restoreFilters = () => {}, setTab = () => {}, goalsOn = () => false, renderGoals = () => {}, G = {};
    const document = {visibilityState: "visible"};
    const tick = async () => { timers[0](); await new Promise(r => setTimeout(r)); };
    """

    def searches(self, full, query="basket"):
        start = statement_source("loadCatalog().then", "});")
        body = f"""
            await new Promise(r => setTimeout(r));  // the first load of the start-up
            $("q").value = {json.dumps(query)}; $("fFull").checked = {json.dumps(full)};
            let was = searches; await tick(); out.push(searches - was);
            was = searches; await load(); out.push(searches - was);
        """
        return json.loads(run_node(page_script(body, self.START + start)))

    def test_timer_repeats_only_the_quick_search(self):
        self.assertEqual(self.searches(full=False), [1, 1])

    def test_timer_leaves_the_search_over_all_files_alone(self):
        self.assertEqual(self.searches(full=True), [0, 1])  # “Refresh” and the actions still repeat it

    def test_no_query_no_search(self):
        self.assertEqual(self.searches(full=False, query="  "), [0, 0])


class FullscreenTest(unittest.TestCase):
    """Fullscreen is the panel over the whole page: nothing of the list beside it. The `full` class stays on a closed
    panel (it opens fullscreen again), so only a panel that is open and full may count as fullscreen."""

    def test_list_is_locked_only_under_an_open_fullscreen_panel(self):
        with open(PAGE, encoding="utf-8") as f:
            style = f.read().split("</style>")[0]
        rules = [sel for sel, body in re.findall(r"^(html:has\([^{]*)\{([^}]*)\}", style, re.M)
                 if "overflow:hidden" in body]
        self.assertEqual(rules, ["html:has(#drawer.open.full)"])

    @unittest.skipUnless(NODE, "node is not installed")
    def test_list_gives_room_to_the_panel_that_is_beside_it(self):
        stubs = """
            const panel = (...on) => ({classList: {contains: c => on.includes(c)}});
            const root = () => ({clientWidth: 2000, scrollTop: 0, classList: {toggle: () => {}}});
            const document = {documentElement: root(), body: root()}, window = {scrollY: 0, scrollTo: () => {}};
            const matchMedia = () => ({matches: true}), goalsOn = () => true;
            const S = {}, W = {}, DEF_W = {}, COLS = [], MIN_TITLE = 280, HIDE_ORDER = [];
            let els;
            const $ = id => els[id];
            const beside = (drawer, goal) => {
              els = {drawer, gpanel: goal, colhide: {textContent: ""}}; applyLayout(); return S.pane === true;
            };
        """
        cases = """
            const goal = panel("open"), none = panel();
            process.stdout.write(JSON.stringify([
              beside(none, none), beside(panel("open"), none), beside(panel("open", "full"), none),
              beside(panel("full"), none), beside(none, goal), beside(panel("full"), goal),
              beside(panel("open", "full"), goal)]));
        """
        out = json.loads(run_node(stubs + function_source("applyLayout") + cases))
        #                 nothing, panel, fullscreen, closed from fullscreen, goal, goal after that, fullscreen over goal
        self.assertEqual(out, [False, True, False, False, True, True, False])


if __name__ == "__main__":
    unittest.main()
