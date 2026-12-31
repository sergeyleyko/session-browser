# Goals: user guide and internals

[Русская версия](goals-guide-ru.md)

This guide has two parts. Part 1 is how to use the goal graph. Part 2 is how it works inside.
Code: `sessionbrowser/goals/`; page: the “Goals” tab of `session-browser`; data: `~/.claude/goals/`.

---

# Part 1. User guide

## 1. What it is for

Every Claude Code session is a step towards some bigger goal (“launch the new search”, “reach an income of X”). Without
links to goals you only see a list of sessions. With them you see:

- **how much is done** in a project (a percentage);
- **how much effort went** into a goal: the number of sessions, active time, tokens, the date of the last work;
- **which sessions** moved the goal forward (the contribution feed; a click opens the transcript).

## 2. Main concepts

| Concept | What it is |
|---|---|
| **Node** | One goal. Nodes form a graph: a node may have several parents (a project can serve two bigger goals). |
| **Node kind** | `project` is a finite goal and has a percentage. `area` is never finished (career, health): it has no percentage, only contribution. |
| **Side** | `work`, `personal` or `shared` (common to both: career, income). You set the folders of each side yourself in `~/.claude/goals/config.json`, e.g. `{"side_rules": [["D:/work", "work"], ["D:/personal", "personal"]]}` (there are no built-in rules, and until you add some no session is sent to the model). Work and personal meet only in `shared`; a session sees its own side plus `shared`. A folder that holds both work and personal sessions goes into `mixed_folders` (`{"mixed_folders": ["C:/Users/me/scratch"]}`): a session that was in it and never in a `work` folder is not sent to the model, even if it also went into a personal one. |
| **Node status** | `active`, `paused`, `done` are confirmed. `proposed` (suggested by the classifier) and `rejected` affect nothing until you decide. |
| **Criteria** | 1–4 checkable conditions for a project to be done (“there is an A/B test”, “in production”). A project's percentage = met / all. |
| **Edge and weight** | A “child → parent” relation. The weight (0..1) is the share of the parent that the child makes up. The weights of one parent's children add up to 1 at most. |
| **Link** | “Session X moved node Y forward”. Status: `proposed` / `accepted` / `rejected`. Role: `main` (the session's main node) or `also` (an additional one). |
| **Inbox** | Everything the classifier did not dare to accept by itself: proposed links and new nodes. |

## 3. Quick start

1. Run `session-browser` and open the **“Goals”** tab. It has three views: **Tree**, **Graph**, **Inbox**.
2. Create the top nodes with the **“+ Node”** button on the page, or in a terminal:
   ```
   goals add "Shop" --side work --kind area
   goals add "Better search" --side work --parent shop --criterion "A/B test done" --criterion "in production" --ticket PROJ-123
   ```
   `--ticket`, `--cwd-match` and `--branch-match` are automatic link rules (see section 5).
3. Work as usual. After every turn of Claude a hook puts the session into a queue; once the session has been silent for
   15 minutes, a background worker classifies it. This needs the hook registered once: the command and the `GOALS_REPO`
   variable are described at the top of `hooks/goals_stop.py`. Without the hook, sessions are linked with `goals backfill`,
   `goals classify` and `goals link`.
4. Look into the **Inbox** (the counter is in the tab's title): accept, reject, move or merge the proposals.
5. To go through the sessions you already have: `goals backfill --since 14d --dry-run` (shows what would be sent to the
   model), then the same without `--dry-run`. **Note:** without `--dry-run` the transcripts are sent to a model.

## 4. How to read the progress

Every project has a number under it. The rules, in the order they apply:

1. Status `done` → **100%**.
2. **A leaf** (no child projects): % = criteria met / all criteria. With no criteria, the **estimate** of the last accepted
   session is used (and marked as an estimate). With no estimate either, there is no percentage (“unknown”, not 0%).
3. **A parent**: the sum of `weight × child's %`. Children without a weight share equally what the explicit weights leave.
   The rest that no child covers is covered by the parent's own criteria; if it has none, that is “unassigned” work, and the
   parent cannot reach 100%.
4. If a child has no percentage, the parent is marked “not all children measured”.
5. **An area** has no percentage: it shows sessions, active time, tokens, the last activity and the number of finished
   projects below it.

Worth knowing:
- Contribution goes **up the graph by itself**: link a session to the deepest node that fits, not to its parents.
  A session that can be reached by two paths counts once.
- An accepted link **does not tick criteria**. The **“Tick criteria”** button does (or
  `goals edit <node> --done N`). So it is you who moves the percentage, not the model.
- Proposed and rejected nodes do not count in their parents' percentages and contribution.
- Active time is the time between messages that are no more than 30 minutes apart; longer breaks do not count.

## 5. How sessions get linked to goals

There are three sources, from the strongest to the weakest:

1. **Your decision** (the page, `goals link`, `/goal`): a record with `source: manual` / `goal-cmd`. The classifier never
   overwrites it. It never proposes a node you rejected again.
2. **The node's rules** (`match`): a ticket in the branch or title (`PROJ-123`), a folder prefix, a regular expression for the
   branch. A match is accepted at once, with no model and no questions.
3. **The classifier**: one fast model (`claude -p --model haiku`). With a confidence of 0.8 or more and an existing node
   the link is accepted by itself. Below 0.8, and for any **new** node, it goes to the Inbox as `proposed`.

A session is not sent to the model if its folder matches no side rule (its side is unknown), or if its
organisation/account is not the one the console `claude` is logged in to (link such sessions by hand).

## 6. Working with the page

- **Tree**: the hierarchy; a node with several parents is shown in full once, elsewhere as “↗ see above”.
- **Graph**: a drawing of the whole DAG. A click, Enter or Space opens a node. A wide graph scrolls inside its own box.
- **Node panel**: criteria, parents and children with weights, linked sessions (a click opens the transcript), the
  contribution feed (accepted links of the node and of everything below it, newest first, 30 at a time), editing, merging.
- **Inbox**:
  - a link: accept it, reject it, move it to another node, tick criteria;
  - a proposed node: accept it, reject it, or merge it into an existing one (its parents, children, criteria and sessions
    go to the target; only nodes of one side can be merged);
  - accept all links of one session at once.
- Filters: the side (all sides / work / personal) and “+ rejected”.

## 7. The `/goal` command inside a session

Type `/goal`, and Claude (which sees the whole conversation) reads `goals session <id>`, shows the current links and
suggests what to do: keep them, move them, or create a node with criteria. It writes **only after your “yes”**. The command
takes an argument: `/goal search`. It sees only the tree of the session's side and the `shared` nodes, so that work and
personal do not mix.

The command is a skill: copy `skills/goal/SKILL.md` to `~/.claude/skills/goal/` first.

## 8. Command reference

```
goals show [--side work]                      the tree
goals add "Title" --side work --kind project --parent <id> [--weight 0.4] [--criterion "…"] [--ticket PROJ-1]
goals edit <id> [--title … --status done|paused|active --add-criterion "…" --done 2 --undone 2]
goals edge <child> <parent> --weight 0.4      set the weight;  --remove deletes the edge
goals rm <id>                                 delete a node
goals link <session> <node> [--summary "…" --progress 40 --role also --status rejected]
goals classify <session> [--force] [--dry-run]
goals backfill --since 14d [--side work --limit N --dry-run]
goals session <session>                       links and the tree of its side (for /goal)
goals worker / goals hook-stop                internal (started by the hook)
```
Another data folder: `--dir <path>` or the `GOALS_DIR` variable.

The language the classifier writes in (titles of new nodes, criteria, summaries) is set by the `GOALS_LANG` variable
(`ru`, `uk`, `de`, … or the name of a language in words); the default is **English**. The full list of values and how to set
the variable for the worker are in `README.md`. Nodes you made by hand and nodes already proposed keep their words.

## 9. If something is wrong

| Symptom | Cause / what to do |
|---|---|
| A session was not linked | Less than 15 minutes of silence; a folder with no side rule; another account; a model error (tried again after 10, then 20 minutes); the hook is not registered. See `~/.claude/goals/worker.log` and `hook.log`. |
| A project has no percentage | No criteria, no children with a percentage and no estimate, so it is unknown. Add criteria. |
| A parent does not reach 100% | The children's weights add up to less than 1 and it has no criteria of its own: the rest is unassigned. Add weight or criteria. |
| The error `would sum to … > 1` | The weights of one parent's children cannot add up to more than 1. |
| The errors `makes a cycle` / `sides meet only in shared nodes` | The graph has no cycles; work and personal meet only in `shared`. |
| You changed a `.py` file of the package | The worker keeps the old code: stop it (its pid is in `worker.lock`) and restart the server. |

The data can be edited by hand (`graph.json`); a copy is saved to `backups/` before every write (the last 50 are kept).

---

# Part 2. How it works

## 1. Overview

```
Claude Code session ──Stop hook──▶ inbox/<session>.json
                                      │  (worker, one per folder)
                                      ▼
                  queue.json ──15 min of silence──▶ classify_session
                                                   │ rules → claude -p haiku
                                                   ▼
          links.jsonl (log of links)   graph.json (nodes, edges)   classified.json (cache)
                                      │
                       progress.py ◀──┘  (percentages, contribution, feed)
                                      │
              GET /api/goals ──▶ page.html (tree, graph, inbox)
              POST /api/goals ◀── a person's actions (web.py)
```

Only the Python standard library is used. The data are plain files in `~/.claude/goals/`.

| Module | Role |
|---|---|
| `store.py` | The graph model (`Graph`), the file store (`Store`), locks, backups, the log of links |
| `classify.py` | Rules + the model call + turning the answer into links and proposed nodes |
| `hook.py`, `hooks/goals_stop.py` | The Stop hook: quickly puts a session into the queue |
| `worker.py` | The background process: queue, waiting, retries, watchdog |
| `progress.py` | Pure functions: percentages, contribution, feed |
| `cli.py` | The `goals` command |
| `web.py` | The snapshot for the page and one POST action per change |
| `page.html` | The “Goals” tab (tree, SVG graph, node panel, inbox) |
| `skills/goal/SKILL.md` | The `/goal` command |

## 2. Data

- **`graph.json`**: `nodes` (title, side, kind, status, description, criteria[{text, done}], match{tickets, cwd,
  branch}, created_by) and `edges` (child, parent, weight, note). A node's id is its transliterated title.
  Statuses: `active/done/paused/proposed/rejected`.
- **`links.jsonl`**: an append-only log. A record holds session_id, node_id, role, status, source
  (`classifier|rule|manual|goal-cmd`), summary, confidence, progress_estimate, and the **session's stats at the moment of
  writing** (`active_ms`, `out_tokens`, `session_last_ms`). The **last** record of a (session, node) pair wins. So
  “reject” is a new record, not a deletion, and the history stays.
- **`classified.json`**: the cache. For each session it keeps the transcript's `[size, mtime]` key and the account. **Only
  success is cached**: an error leaves no key, and the next run asks again.
- **`queue.json`**, **`inbox/`**, **`worker.lock`**, **`backups/`**, **`config.json`** (`side_rules`, `default_side`, `mixed_folders`).

### Safe writing
- The graph and the links change under a lock. An action that changes both does it in one operation
  (`Store.edit_with_links`), after checking every record: a refusal at any step changes nothing.
- Files are read and written through `_read_bytes/_write_bytes/append_links`: they retry on Windows sharing violations,
  never take a busy file for an empty one, and write one session's records in one append.
- A copy goes to `backups/` before the graph is written.
- The graph checks its invariants on every change: no cycles, the sum of weights ≤ 1, the parent's side is allowed
  (`parent_side_allowed`: work and personal meet only in shared).

## 3. Sides and privacy

A session's side comes from **all** its folders (`cwd`, `last_cwd`, relocated ones) by the rules in `config.json`
(`D:/work → work`, `D:/personal → personal` in the example above); any work folder makes the session a work one. A folder
outside the rules gives no side, and such a session is **not sent to the model**. The classifier sees only the nodes of its
side plus `shared`. In addition, every organisation the transcript names (the owner, the bridge, the credential lines) must
be the one the console `claude` is logged in to. It is read again before every model call, because the worker lives for
hours. The rule: “unknown” means “do not send”.

The model call is isolated: no tools, hooks, settings or MCP, nothing is saved, and environment variables go through an
allowlist.

## 4. The classifier (`classify.py`)

The steps of `classify_session`:
1. The cache: the same `[size, mtime]` and account → “unchanged”.
2. The checks of the organisation and the side (see above).
3. `session_facts`: folder, branch, title, PR, the user's first 3 messages plus as many of the last ones as fit
   into 6000 characters (what the task was and where it ended), the end of the last answer, `active_ms` (the sum of gaps
   ≤ 30 minutes), tokens.
4. `rule_matches`: the nodes whose `match` fits (a ticket `[A-Z][A-Z0-9]+-\d+` in the branch or title, a folder prefix, a
   regular expression for the branch; a broken expression matches nothing but does not break the rest).
5. `build_prompt`: the list of visible nodes (id | kind | status | path to the top | criteria) + the answer rules + the facts.
6. `claude -p --model haiku` with a JSON schema: `skip`, `links[]` (node_id, role, summary, criteria_done,
   progress_estimate, confidence), `new_node`.
7. `_clean_links`: keeps only visible nodes, removes duplicates and leaves **exactly one `main`** (first a rule match, then
   the model's first `main`, then the first link). `progress_estimate` stays only for a project without criteria. Rule matches
   are always added and `accepted` at once; the others are `accepted` with `confidence ≥ 0.8`, otherwise `proposed`.
8. If there is no accepted main and the model suggested a node, `_propose_node` creates a `proposed` node (or takes an
   existing `proposed` one with the same title; if a person rejected such a node, it is **not proposed again**).
9. Writing: pairs a person decided (`source` is not `classifier`/`rule`) are **not touched**. Automatic links the model no
   longer returns are marked `rejected` (“reclassified”). Only then is the cache written.

## 5. Automatic linking: the hook and the worker

**The hook.** The Stop hook in `~/.claude/settings.json` is registered as `async` and runs after **every turn of every
session on the machine**, so it has to be cheap and safe: it raises no exceptions (errors go to `hook.log`),
prints nothing, always exits with code 0, and imports `subprocess`, `argparse` and the like only inside functions.
The base uv Python runs it as the copy `~/.claude/hooks/goals_stop.py`, outside the repository: on a branch without the
package this costs a line in the log, not an error after every turn. The hook **takes no locks**: it writes
`inbox/<session>.json` and checks for a worker; if none is running, it starts one (with a hidden console,
`CREATE_NO_WINDOW`).

**The worker** (`worker.py`, one per folder, held by an OS lock on `worker.lock`; the OS releases it however the process
dies, so it never goes stale):
- moves `inbox/` into `queue.json` (an inbox file is deleted **only after the queue was written**);
- classifies sessions that have been silent for `IDLE_S = 15 min` and changed since their last classification;
- after an error tries again in 10, then 20 minutes; after 3 failures it “parks” the entry for 6 hours; after 3 such rounds
  it leaves the session for `goals backfill`;
- sleeps 60 s at most, and exits when no active entries are left;
- a **watchdog** ends a process that has made no progress for 30 minutes and kills the `claude -p` process tree; a call
  that times out also has its whole tree killed;
- skips sessions without a transcript (the classifier's own calls).

## 6. Computing the progress (`progress.py`)

These are pure functions of the graph and the links, with no input or output. They use `Fraction`, so that shares and
weights do not pile up rounding errors.

- `node_progress`: a memoised recursion by the formula of section 4 of part 1.
- `_rollup`: the ancestors a session counts for; it stops at unconfirmed nodes (they count the session themselves but do
  not pass it up).
- `_counted`: the only source of “which link counts for which node” (accepted; the node exists and is not rejected).
  `contributions()` (the counters) and `feed()` both go through it, so they cannot disagree; a test checks that they are
  equal for every node.
- `contributions`: the distinct sessions of a node and of everything below it. The stats come from the session's latest record
  that has `active_ms` (a record with stats beats an empty one); then the sums of time and tokens, and the number of finished
  projects below.
- `feed`: ordered by the session's real last activity from the list of sessions (the record keeps the value from the moment
  of writing, which is only a fallback).

Nodes as keys: a node's id is made of the user's words (“Constructor” → `constructor`), so in JS the maps keyed by id are
built with `Map`/`Object.create(null)`/`Object.hasOwn`, not plain objects.

## 7. The page and the server

- `GET /api/goals` returns a snapshot: the graph, links, percentages, contribution, feed. For a view of one side the graph is
  **cut first** (`visible_part`), and only then are the percentages computed: otherwise a personal session could work out the
  hours spent on work goals. The id of a node of the other side is not shown either; it is only counted.
- `POST /api/goals` with an `action` field: `link_status`, `link_move`, `link_criteria`, `node_status`, `node_add`,
  `node_update`, `node_delete`, `criterion`, `criterion_add`, `edge_add`, `edge_remove`, `edge_weight`, `merge`.
  A person's decision is written with `source: "manual"` and copies the session's stats. A merge or a move never downgrades
  a person's decision (an accepted link does not become a proposal again).
- The graph is drawn as SVG by plain JS between the `// <dag-layout>` markers: a layer is the longest path from a root, the
  order within a layer is by barycentre, and long edges get intermediate points on the layers they cross and bend around
  the boxes there. This block is tested under node (`tests/test_goals_graph.py`).

## 8. `/goal`

The skill is `skills/goal/SKILL.md` (copied to `~/.claude/skills/goal/`). Claude calls `goals session <id>` (the side,
the links, the tree **of its own side only** and shared), suggests a change, and writes it with `goals link/add/edit` and
`--source goal-cmd` only after a “yes”. `goals backfill` and `classify` are forbidden there: they send transcripts to a
model.

## 9. How it is tested

- `tests/test_goals*.py`: the graph model, the classifier (with a stand-in for the model run and a real round trip through a
  fake `claude.cmd`), the hook and the worker, a real server on a temporary `GOALS_DIR`.
- `mutate_goals.py`: the mutation check. Every rule of the package has a “mutant” (a copy broken on purpose), and the tests
  must fail on it. A `SURVIVED` line means a gap in the tests. A new rule in `goals` gets a mutant in the same change.
- Tests and experiments never touch the real `~/.claude/goals`.

## 10. Principles that turned out to matter

1. A decision about privacy uses every attribute of the session; “unknown” means “do not send”.
2. The cache keeps only success.
3. Automation never overwrites a person's decision; what was rejected is not proposed again.
4. An edit changes only what was given.
5. Unconfirmed nodes affect nothing outside themselves.
6. Anything read once at the start of a long-lived process goes stale, so checks run right before the act itself.
7. One number, one rule: two views of the same number are computed in one place.
