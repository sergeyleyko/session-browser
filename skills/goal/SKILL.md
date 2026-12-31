---
name: goal
description: Show and fix which goal of the user's goal graph this Claude Code session is attached to (the `goals` CLI from session-browser). Use when the user types /goal, or asks which goal this session serves, or to attach the session to a goal / create a goal for it.
argument-hint: "[node id or what this session is for]"
---

# /goal: this session in the goal graph

The user keeps a graph of goals (`goals` CLI, data in `~/.claude/goals/`). Sessions are attached to nodes by a
background classifier; this command lets you, with the whole conversation in view, check and correct that.

This session's id: `${CLAUDE_SESSION_ID}`. Arguments of the call (may be empty): `$ARGUMENTS`

## Steps

1. Run `goals session ${CLAUDE_SESSION_ID}`. It prints the session's side (work/personal), its current links
   (node, status, who decided: classifier/rule/manual/goal-cmd, summary) and the goal tree **of its side only**
   plus the shared top nodes. Never run plain `goals show` here: it lists the other side's goals too, and work and
   personal must not mix inside one session.
   - If it says the transcript was not found, the id substitution did not work: take the id from the scratchpad
     path in your system prompt (`.../<session-id>/scratchpad`), or ask the user.
2. Decide from the conversation what this session actually moved: the deepest node that fits (not its parents:
   contribution rolls up by itself), maybe one more as `--role also`.
3. Without arguments: show the user, in their language, a short block:
   - current attachment (or "not attached"), with status and who set it;
   - your proposal: keep / move to `<node>` / new node `<title>` under `<parent>` (side, kind project|area,
     1–4 checkable criteria for a project);
   - the exact `goals` commands you would run.
   With arguments: treat them as the node id or the description of the goal and propose the same way.
4. **Write nothing before the user says yes.** Then run the commands:
   - attach: `goals link ${CLAUDE_SESSION_ID} <node> --source goal-cmd --summary "<one sentence: what moved>"`
     (`--role also` for a second node; `--progress N` only for a project without criteria);
   - remove a wrong link: `goals link ${CLAUDE_SESSION_ID} <node> --source goal-cmd --status rejected`;
   - new node: `goals add "<title>" --side <side of this session> --kind project|area --parent <id>
     --criterion "..."` (prints the new id), then link to it;
   - a criterion this session closed: `goals edit <node> --done <N>` (number from 1).
   A record with `--source goal-cmd` is a person's decision: the classifier never overwrites it.
5. Run `goals session ${CLAUDE_SESSION_ID}` again and show the result in two or three lines.

## Rules

- A session links only to nodes of its own side or shared ones; `goals link` refuses the rest. Never use `--force`
  to get around that unless the user explicitly asks.
- A session whose side is `unknown` (its folders match no rule) sees only the shared nodes, and `goals link`
  does not check its side. Propose only a shared node, or ask the user which side the work belongs to; never guess
  a work or personal node for it, and never create one with `goals add --side` on a guess.
- Links the output calls hidden (other side or deleted nodes) are not shown on purpose; send the user to the
  Goals page of session-browser to change them.
- Never run `goals backfill` or `goals classify` from here (they send transcripts to a model).
- If `goals` is not found: it is installed with `uv tool install -e <path to the session-browser clone>`; say so and stop.
