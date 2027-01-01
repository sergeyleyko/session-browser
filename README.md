# session-browser

Local web page over all Claude Code, OpenAI Codex and Antigravity sessions on this machine (every app and account): list, filters, search,
transcript, details (tokens, context window, copyable values), colours, hide, "show in Desktop". An optional
goal graph (`goals`) links sessions to bigger goals and shows progress.

![The list of sessions from several apps, with filters and colours](docs/screenshots/sessions.png)

| A session opened next to the list | The goal graph, as a tree |
| --- | --- |
| ![A session's conversation in the side panel](docs/screenshots/session.png) | ![Goals with their progress and the time spent on them](docs/screenshots/goals.png) |

The screenshots show made-up data.

- Standard library only, Python 3.10+, no network access except the optional goal classifier (see Privacy).
- The page listens on `127.0.0.1` only and every `/api` call needs a per-launch token.
- The page is English by default (it never picks a language from the browser) and has a language list in the header:
  English, Español, Русский, Deutsch, 日本語, Français, Português, 中文, Italiano, Türkçe, فارسی, Polski, Nederlands,
  Bahasa Indonesia, العربية, Tiếng Việt, 한국어, Українська, Беларуская. The longer guide to the goal graph is in
  English (`docs/goals-guide.md`) and Russian (`docs/goals-guide-ru.md`).
- Languages: the code is written in English, and an English text is the key of its translations; every other language is a
  catalog `sessionbrowser/locales/<code>.json` (English text -> translation, `{0}` for values, plural forms as objects;
  `_context.json` says where the short ones appear). `ru.json` is the complete one, with every text of the program.
  To add a language: put its code and name into `sessionbrowser/i18n.py`, copy `ru.json` to `<code>.json`, translate
  the values, and run `I18N_ONLY=<code> python -X utf8 -m unittest discover -s tests -p test_i18n.py`. A text with no translation shows in English.
- Developed and used on Windows; the code has POSIX branches, but they are less tested.

## Privacy

Everything is read from your own transcripts (`~/.claude/projects`, `~/.codex`, Antigravity's folders) and kept on your machine (index cache in
`~/.claude/cache/`, hidden sessions and colours in `~/.claude/session_browser/`). The goal graph's classifier is the
one part that sends data out: it runs `claude -p --model haiku` with the opening and closing text of a session, and
only for sessions whose folder a side rule names. It never runs unless you register the Stop hook or run
`goals backfill` / `goals classify` yourself; use `--dry-run` first.

## Install

```
uv tool install git+https://github.com/sergeyleyko/session-browser
```

or from a clone, editable: the installed commands run the code straight from the folder.

```
git clone https://github.com/sergeyleyko/session-browser
uv tool install --editable ./session-browser
```

After a change: `page.html` is read on every request, so reloading the browser page is enough; a change to a `.py`
file needs a server restart; a change to `pyproject.toml` (commands, dependencies) needs a reinstall with the server
stopped (on Windows it locks uv's `Scripts` folder): `uv tool install --editable --reinstall ./session-browser`.

```
session-browser                          # opens http://127.0.0.1:8766/  (--port, --no-open)
claude-sessions --since 2d               # the same sessions as a markdown table
python -X utf8 -m unittest discover -s tests -p "test_*.py"   # from the repo root
```

The drawer's “Conversation” / “Details” are tabs under the action buttons (they switch the view, they do not act).
Export: the “Export” menu in a session's drawer, item “Markdown (.md)”, downloads the whole main thread (nothing cut, tool calls as
bullet lists, compaction summaries marked) as `<title> (<id>).md`; the route is `GET /api/session/<id>/export`
(`session_index.export_markdown`). Sub-agent threads and tool output are not included. The “Printable page (.html)” item
(`?format=html`, `session_index.export_html`) downloads the same conversation as one self-contained page with print
styles (no markdown is interpreted, code blocks stay whole); open it and use “Print / Save as PDF”. Labels
follow the page language.

A file link in a transcript opens in its default program only for types that are read, not run (documents, data,
most source files, pictures, media) and for folders; anything else, `.py` and `.js` included, is only shown in Explorer
(`server.OPENED`). A link to a network share (`\\host\share`) is refused unless the session itself works on
that share: merely looking at such a path signs in to that host.

“Show in Desktop” (`POST /api/desktop-adopt`, `server.adopt_warning`) asks for a confirmation before it writes the record when the session may still be in use (status “● live now” or T3's “not settled”: two programs would write to one transcript), when its last folder no longer exists (a T3 worktree can go with its thread), or when it ran under another account than the Desktop one chosen. Several problems come as one question. This is how a session moves from T3 Code to Claude Desktop: T3 runs ordinary Claude Code, so its transcript is the session; close the thread in T3 yourself afterwards (the T3 database is only ever read).

Status: the “Status” column, its filter and the “Status” line in the details (`sessionbrowser/status.py`) give one status
from every source that has an opinion, in this order: “● live now” (live: the transcript was written less than 2
minutes ago, so it works for every app, not only T3), then T3 Code's own state: “not settled” (active, not settled),
“settled” (settled; a thread archived in T3 counts as settled), “snoozed” (snoozed). Empty: nobody knows. Archive is
not a status: Claude Desktop's archive hides a session from the list (“+ archived”, the Desktop column). The tooltip and
the details name the sources. T3's state is read (`sessionbrowser/t3.py`) from its database `~/.t3/userdata/statev2.sqlite` (`$T3_HOME` for
another place) through a read-only connection; a thread names its Claude session in its provider thread
(`native-thread:<id>`) or, for a thread T3 started itself, in the run attempt (`nativeThreadId`). A missing, locked or
changed database means no T3 state, never an error (the empty column then looks the same as “not in T3”). The
connection is read-only, but SQLite may leave empty `-wal`/`-shm` files next to the database when T3 is not running;
T3 accepts them. “settled” follows T3's sidebar: only an explicit `settledOverride: "settled"` counts. A session in
several T3 threads takes its not-archived thread first, then the most recently updated. The page re-reads the list every 30 s while the sessions tab is in front.

Codex sessions (`sessionbrowser/codex.py`): every program that writes Codex rollouts is read, i.e. the CLI, `codex exec`, the
IDE extension, the desktop app and T3 Code (“T3 · Codex”), from `~/.codex/sessions` and `~/.codex/archived_sessions`
(`$CODEX_HOME` for another place, several with commas). They have the same list, filters, search, transcript, export, tokens,
colours and goals links as Claude ones; “Open terminal” runs `codex resume <id>`. “Show in Desktop” is for Claude
Code sessions only. Sub-agent and review threads are counted under their parent, not listed. The account is the e-mail of
the present Codex login: it is taken from `auth.json`, whose tokens are never kept or shown; a session that names another account shows
that account's id. The goal classifier never sends a Codex session to the model; link it with `goals link`. Compressed
rollouts (`.jsonl.zst`) need Python 3.14, on an older one they are not listed. File locations and token counting follow
[ccusage](https://github.com/ryoppippi/ccusage), with simpler rules for rare cases: a fork shows and counts the history it took
from its parent (so tokens and hours of a parent and its fork, linked to one goal, count that part twice); turns taken back
with a rollback inside one file stay visible and counted; tokens of a context compaction done on OpenAI's side are not
counted unless Codex adds them to its totals. With several homes in `$CODEX_HOME`, `codex resume` itself still needs the one
home the session lies in.

Theme: the ☾/☀ button in the header switches light and dark and remembers the choice in the browser (`sbTheme`); until it is
clicked the page follows the system theme.

One-off without installing: `uvx --from ./session-browser session-browser`.

## Goal graph (`goals`)

Every session serves some bigger goal. `sessionbrowser/goals/` keeps goals as a DAG (a node may have several
parents) in `~/.claude/goals/` (`graph.json`, `links.jsonl`, `classified.json`, `backups/`; `--dir` or `$GOALS_DIR`
for another place) and links sessions to nodes.

- Sides: `side_rules` in `~/.claude/goals/config.json` map folder prefixes to `work` or `personal`, e.g.
  `{"side_rules": [["D:/work", "work"], ["D:/personal", "personal"]]}` (there are no built-in rules, and without
  them no session is sent to the model; see `docs/goals-guide.md`); a session that was in any `work` folder is
  `work`; a session in folders no rule names has no side and is not sent to the model (`default_side`). A folder that holds
  both kinds goes into `mixed_folders` (`{"mixed_folders": ["C:/Users/me/scratch"]}`): a session that was in it and in
  no `work` folder is not sent, even if it also went into a `personal` one.
  Nodes may also be `shared` (career, income): work and personal nodes meet only there, and a session sees only its
  own side plus the shared nodes.
- Kinds: `project` (finite: % from criteria, from children by edge weight, or a session's estimate) and `area`
  (never finished: only contribution, i.e. sessions, active time, tokens, finished projects below).
- Classifier (`classify.py`): rules first (a ticket in the branch or title, a folder, a branch regex from the node's
  `match`), then one `claude -p --model haiku` call with a JSON schema, isolated (no tools, hooks, settings, MCP,
  nothing saved, only allowlisted environment variables). A session goes to the model only if its organisation is
  the one the console `claude` is logged into; others are left for `goals link`. Links below confidence 0.8 and new
  nodes are `proposed`; proposed and rejected nodes do not count in their parents' progress.
- Language of the goals: the classifier writes the titles of new nodes, their criteria and the summary of every link
  in the language of `GOALS_LANG`, **English when it is not set**. It is independent of the page language, and
  only texts written after the change are affected; nodes you made by hand and nodes already proposed keep their words.
  Values (a code, any case, a region is ignored: `pt-BR` is `pt`):

  | Value | Language | Value | Language | Value | Language |
  | --- | --- | --- | --- | --- | --- |
  | `en` | English | `es` | Spanish | `ru` | Russian |
  | `de` | German | `ja` | Japanese | `fr` | French |
  | `pt` | Portuguese | `zh` | Chinese | `it` | Italian |
  | `tr` | Turkish | `fa` | Persian | `pl` | Polish |
  | `nl` | Dutch | `id` | Indonesian | `ar` | Arabic |
  | `vi` | Vietnamese | `ko` | Korean | `uk` | Ukrainian |
  | `be` | Belarusian | | | | |

  Any other language is given by its name in words (letters, spaces, brackets, a hyphen; up to 40 characters), e.g.
  `GOALS_LANG="Brazilian Portuguese"` or `GOALS_LANG=Esperanto`; anything else (a sentence, a line break) is ignored
  and means English. The classifier is `claude -p`, so a language the model writes badly gives bad titles.
  The variable is read by the process that runs the classifier. For the automatic worker that is the process the
  `Stop` hook starts, so set it for your user and restart Claude Code, and stop a worker that is already running (its
  pid is in `worker.lock`; it keeps the environment it started with and exits on its own when the queue is empty):
  `setx GOALS_LANG uk` in PowerShell (new processes only), or `export GOALS_LANG=uk` in your shell profile. For one
  command: `$env:GOALS_LANG = "uk"; goals backfill --since 14d`.
- Page: the “Goals” tab of `session-browser` shows the tree (a node with several parents in full once, elsewhere
  “↗ see above”), the graph (an SVG drawing of the DAG: layer = the longest path from a root, order by barycentre,
  long edges bend around the boxes they pass; it scrolls sideways inside its own box; click, Enter or Space opens a
  node), a node panel (criteria, parents/children with weights, linked sessions that open the transcript, the
  contribution feed: accepted links of the node and of the nodes below it, newest first, 30 at a time; editing,
  merge) and the inbox (proposed links and nodes: accept / reject / move / merge). The numbers and the feed come from
  `progress.py` through `GET /api/goals`; every change is one `POST /api/goals` action (`goals/web.py`). A person's
  decision on a link is written with `source: "manual"`, so the classifier never overwrites it. Accepting a link
  does not tick its criteria: “Tick criteria” does that.
- Automatic attachment: a `Stop` hook in `~/.claude/settings.json` (registered `async`: the base uv python runs
  `~/.claude/hooks/goals_stop.py`, a copy of `hooks/goals_stop.py`, which loads `goals/hook.py`) writes the session
  to `inbox/<session>.json` after every turn (no lock to wait for) and starts a detached worker if none runs. The
  worker (`goals/worker.py`, one per goals folder, held by an OS lock on `worker.lock`) merges the inbox into
  `queue.json` (inbox files are deleted only after that write), classifies sessions silent for 15 minutes that changed since their last classification, retries a
  failed call twice (10, then 20 minutes later), then parks the session for 6 hours (three rounds, then it is left
  for `goals backfill`), and exits when nothing active is left. A watchdog ends a worker that makes no progress for
  30 minutes; `claude -p` that times out is killed with its whole process tree. Sessions without a transcript (the
  classifier's own `claude -p`) are skipped. Logs: `hook.log` (errors only) and `worker.log` in the goals folder.
- `/goal` inside a session (`skills/goal/SKILL.md`, copied to `~/.claude/skills/goal/`): runs `goals session <id>`
  (the session's side, its links, the tree of its side and the shared nodes only), proposes a correction and
  writes it with `--source goal-cmd` after a yes.

```
goals add "Shop" --side work --kind area      # prints the id of the new node: shop
goals add "Improve the shop search" --id shop-search --side work --parent shop --criterion "A/B test done" --criterion "in production" --ticket PROJ-123
goals edit shop-search --done 1               # its first criterion is met
goals edge shop-search shop --weight 0.4      # how much of the parent it makes up
goals show --side work
goals link <session> <node>         # writes the session's active time, tokens, last activity
goals backfill --since 14d [--dry-run]          goals classify <session> [--force] [--dry-run]
goals session <session>             goals worker            goals hook-stop   (the hook; JSON on stdin)
python -X utf8 mutate_goals.py      # every rule of the package has a mutant; a SURVIVED line is a gap
```

Package `sessionbrowser/`: `session_index.py` (scan + cache in `~/.claude/cache/session_index.json`), `server.py`
(server, actions), `page.html` (page, shipped as package data), `claude_sessions.py` (text cleaning, CLI listing), `codex.py` and `antigravity.py` (sessions of those programs).
Tests, in `tests/`: `test_session_index.py`, `test_codex.py`, `test_codex_web.py`, `test_goals*.py` (`test_goals_web.py`: the goal routes on a real server;
`test_goals_graph.py`: the `// <dag-layout>` block of page.html, run under node), `test_page_dirtree.py` (the folder
tree of page.html, run under node) and `test_page_drawer.py` (the session panel across the list's re-reads: page.html's
own functions under node, taken out by `page_harness.py`). Per-user state (hidden sessions, colours) is kept in `~/.claude/session_browser/`.
