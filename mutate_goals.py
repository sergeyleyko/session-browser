"""Mutation check of the goals package: each mutant runs in a throwaway copy of the repo.

Run from the repo root: python -X utf8 mutate_goals.py
Every rule of sessionbrowser/goals gets a mutant here; a SURVIVED line means a rule no test guards.
"""
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.abspath(__file__))
S = "sessionbrowser/goals/store.py"
P = "sessionbrowser/goals/progress.py"
C = "sessionbrowser/goals/cli.py"
K = "sessionbrowser/goals/classify.py"
WEB = "sessionbrowser/goals/web.py"
SRV = "sessionbrowser/server.py"
H = "sessionbrowser/goals/hook.py"
W = "sessionbrowser/goals/worker.py"
I18N = "sessionbrowser/i18n.py"
PG = "sessionbrowser/page.html"  # its <dag-layout> block, run under node by tests/test_goals_graph.py

MUTANTS = [
    ("classifier: other account sent", K, "    if not orgs or orgs != {cli_org}:", "    if False:"),
    ("classifier: unknown account sent", K, "    if not orgs or orgs != {cli_org}:", "    if orgs and orgs != {cli_org}:"),
    ("classifier: all nodes visible", K, "    visible = visible_nodes(g, side)", "    visible = list(g.nodes)"),
    ("classifier: rejected nodes offered", K, ' if g.nodes[n]["status"] != "rejected"]', "]"),
    ("classifier: answer language ignored", K, "in {answer_language(env)}.\"", "in English.\""),
    ("classifier: answer language not passed to the model", K, '"--system-prompt", system_prompt()]', '"--system-prompt", SYSTEM]'),
    ("classifier: default answer language", K, 'return v if _LANG_NAME.match(v) else "English"', 'return v if _LANG_NAME.match(v) else "Russian"'),
    ("classifier: language name unchecked", K, 'return v if _LANG_NAME.match(v) else "English"', 'return v or "English"'),
    ("classifier: language code case-sensitive", K, 'code = re.split(r"[-_]", v.lower())[0]', 'code = re.split(r"[-_]", v)[0]'),
    ("classifier: language region kept", K, 'code = re.split(r"[-_]", v.lower())[0]', "code = v.lower()"),
    ("classifier: invisible link kept", K, "if nid not in visible or nid in seen:", "if nid not in g.nodes or nid in seen:"),
    ("classifier: threshold exclusive", K, "conf >= AUTO_ACCEPT", "conf > AUTO_ACCEPT"),
    ("classifier: rule hit not accepted", K, " or nid in rules else \"proposed\"", " else \"proposed\""),
    ("classifier: rule hit not added", K, "    for nid in rules:\n        if nid not in seen:", "    for nid in []:\n        if nid not in seen:"),
    ("classifier: several mains", K, "l[\"role\"] = \"main\" if l is first else \"also\"", "l[\"role\"] = l[\"role\"]"),
    ("classifier: rule hit not main", K, "first = next((l for l in links if l[\"node_id\"] in rules), None) \\\n        or ", "first = "),
    ("classifier: no cache", K, "if not force and state.get(\"key\") == key and state.get(\"cli_org\") == cli_org:", "if False:"),
    ("classifier: cache ignores account", K, " and state.get(\"cli_org\") == cli_org:", ":"),
    ("classifier: stale links kept", K, " and nid not in new_ids and ", " and False and "),
    ("classifier: manual links rejected too", K, "old.get(\"source\") in AUTO_SOURCES and ", ""),
    ("classifier: manual pair overwritten", K, " if current.get(l[\"node_id\"], {}).get(\"source\", \"classifier\") in AUTO_SOURCES]", "]"),
    ("classifier: error cached", K, "{\"key\": None, \"cli_org\": cli_org, \"result\": f\"error: {e}\"}", "{\"key\": key, \"cli_org\": cli_org, \"result\": f\"error: {e}\"}"),
    ("classifier: unnamed folder sent", K, "    if side is None:", "    if False:"),
    ("classifier: host env inherited", K, "if k.upper() in ENV_ALLOWLIST", "if True"),
    ("classifier: session persisted", K, "\"--no-session-persistence\", ", ""),
    ("classifier: hooks on", K, "'{\"disableAllHooks\": true}'", "'{}'"),
    ("classifier: tickets from messages", K, "TICKET_RX.findall(f\"{facts.get('branch') or ''} {facts.get('title') or ''}\")",
     "TICKET_RX.findall(f\"{facts.get('branch') or ''} {facts.get('title') or ''} {' '.join(facts.get('texts') or [])}\")"),
    ("classifier: cwd rule without boundary", K, "cwd.startswith(_norm(p) + \"/\")", "cwd.startswith(_norm(p))"),
    ("classifier: any parent for new node", K, "if p in visible and parent_side_allowed(side, g.nodes[p][\"side\"])]", "if p in g.nodes]"),
    ("classifier: duplicate proposals", K, "n[\"title\"].strip().lower() == title.lower()", "n[\"title\"] == title"),
    ("classifier: skip drops rule hit", K, "links = [] if out.get(\"skip\") and not rules else", "links = [] if out.get(\"skip\") else"),
    ("classifier: done criteria re-proposed", K, " and not crit[i - 1][\"done\"]]", "]"),
    ("classifier: estimate despite criteria", K, "node[\"kind\"] != \"project\" or crit or", "node[\"kind\"] != \"project\" or"),
    ("classifier: estimate not clamped", K, "max(0, min(100, pe))", "pe"),
    ("classifier: pause limit exclusive", K, "if b - a <= gap)", "if b - a < gap)"),
    ("classifier: new node despite main", K, "if nn and not any(", "if nn and True or not any("),
    ("side rule always true", S, 'return parent_side == "shared" or parent_side == child_side', "return True"),
    ("no cycle check", S, "if child == parent or child in self.ancestors(parent):", "if False:"),
    ("cwd prefix without boundary", S, 'p.startswith(q + "/")', "p.startswith(q)"),
    ("unnamed folders guessed personal", S, "DEFAULT_SESSION_SIDE = None", 'DEFAULT_SESSION_SIDE = "personal"'),
    ("config default ignored for sessions", S, '        return self.config().get("default_side") or DEFAULT_SESSION_SIDE\n', "        return DEFAULT_SESSION_SIDE\n"),
    ("backfill: org read once", "sessionbrowser/goals/cli.py", "            cli_org = _cli_org()\n            if not cli_org:", "            cli_org = run_backfill.__dict__.setdefault('org', _cli_org())\n            if not cli_org:"),
    ("backfill: unreadable org taken for another account", "sessionbrowser/goals/cli.py", "            if not cli_org:  # not", "            if False:  # not"),
    ("cli edit: sessions of the node not checked", "sessionbrowser/goals/cli.py", "            check_new_side(store, g, links, args.id, args.side, rows)", "            pass"),
    ("cli edit: session folders not looked up", "sessionbrowser/goals/cli.py", "        rows = _rows_by_id() if args.side else {}", "        rows = {}"),
    ("cli rm: links not rejected", "sessionbrowser/goals/cli.py", "            delete_node(g, links, out, args.id)", "            g.remove_node(args.id)"),
    ("classify: graph not read again", "sessionbrowser/goals/classify.py", "        if not gone:\n", "        gone = []\n        if not gone:\n"),
    ("classify: rejected or moved node still takes links", "sessionbrowser/goals/classify.py", "still = set(visible_nodes(g, side))", "still = set(g.nodes)"),
    ("classify: moved node still takes links", "sessionbrowser/goals/classify.py", "still = set(visible_nodes(g, side))", 'still = {n for n in g.nodes if g.nodes[n]["status"] != "rejected"}'),
    ("store: links written without the lock", S, "        with self._lock(wait):\n            out = []\n            yield self.load_graph()", "        with contextlib.nullcontext():\n            out = []\n            yield self.load_graph()"),
    ("classify: goal in use gets a namesake", "sessionbrowser/goals/classify.py", 'n["status"] in ("active", "done", "paused"):', 'n["status"] in ():'),
    ("classify: paused goal gets a namesake", "sessionbrowser/goals/classify.py", 'n["status"] in ("active", "done", "paused"):', 'n["status"] in ("active", "done"):'),
    ("classify: shared goal gets a namesake", "sessionbrowser/goals/classify.py", 'if n["side"] in (side, "shared") and', 'if n["side"] == side and'),
    ("classify: linked goal proposed twice", "sessionbrowser/goals/classify.py", 'if nid and not any(l["node_id"] == nid for l in links):', "if nid:"),
    ("cli link: node taken as it was before the transcript was read", "sessionbrowser/goals/cli.py",
     "if args.node not in store.load_graph().nodes:", "before = store.load_graph()\n        if args.node not in before.nodes:",
     "with store.edit_links() as (g, _, out):  # the node", "with store.edit_links() as (_, _, out):\n            g = before  # the node"),
    ("side: mixed folders ignored", S, "if any(side_of_cwd(p, mixed, None) for p in folders if p):", "if False:"),
    ("side: mixed folder outweighs a work one", S, '        if "work" in sides:\n            return "work"\n        mixed = self.mixed_rules()\n        if any(side_of_cwd(p, mixed, None) for p in folders if p):\n            return None\n', '        mixed = self.mixed_rules()\n        if any(side_of_cwd(p, mixed, None) for p in folders if p):\n            return None\n        if "work" in sides:\n            return "work"\n'),
    ("side: one mixed folder without a list matches nothing", S, "[folders] if isinstance(folders, str) else folders", "folders"),
    ("side: manual link ignores mixed folders", S, 'return self.side_of_session({"cwd": cwd})', 'return side_of_cwd(cwd, self.side_rules(), self.config().get("default_side") or DEFAULT_SESSION_SIDE)'),
    ("cli: two copies of one session refused", "sessionbrowser/goals/cli.py", "    claude_hits = fresher_copies(", "    claude_hits = list("),
    ("side by first folder only", S, 'sides = {side_of_cwd(p, rules, None) for p in folders if p}', 'sides = {side_of_cwd(p, rules, None) for p in folders[:1] if p}'),
    ("side ignores folders in the middle", S, '*(s.get("cwds") or ()))', ')'),
    ("scanner: folders in the middle dropped", "sessionbrowser/session_index.py", "                _add(cwds, last_cwd)", "                pass"),
    ("scanner: relocations not listed", "sessionbrowser/session_index.py", '                    _add(cwds, d["relocatedCwd"])', "                    pass"),
    ("work does not win", S, '        if "work" in sides:', "        if False:"),
    ("no retry on replace", S, "_retry(lambda: os.replace(tmp, path))", "os.replace(tmp, path)"),
    ("temp file left after a refused replace", S, "            os.remove(tmp)\n        raise", "            pass\n        raise"),
    ("no retry on read", S, "    return _retry(read)", "    return read()"),
    ("lock PermissionError uncaught", S, "except (FileExistsError, PermissionError):  # Windows", "except FileExistsError:  # Windows"),
    ("torn tail glued", S, 'if f.read(1) != b"\\n":', "if False:"),
    ("whole file decoded", S, 'for line in raw.split(b"\\n"):', 'for line in raw.decode("utf-8").encode("utf-8").split(b"\\n"):'),
    ("backup stamp wraps", S, 'f"-{ns % 10**9:09d}"', 'f"-{ns % 10**6:06d}"'),
    ("CANARY equivalent (comment only)", S, "# a torn last line from a crash: do not glue onto it", "# canary"),
    ("stale lock broken blindly", S, "    if got == seen:", "    if True:"),
    ("fresh lock not restored", S, "os.rename(aside, path)  # it was somebody's fresh lock", "pass  # it was somebody's fresh lock"),
    ("classifier: prompt from the cut index", K, '"texts": _pick_texts(users),', '"texts": _pick_texts(s.get("texts") or []),'),
    ("classifier: one matching org is enough", K, "if not orgs or orgs != {cli_org}:", "if cli_org not in orgs:"),
    ("classifier: rule links unmarked", K, '"source": "rule" if nid in rules else "classifier",', '"source": "classifier",'),
    ("classifier: rule records are a person's", S, 'AUTO_SOURCES = ("classifier", "rule")', 'AUTO_SOURCES = ("classifier",)'),
    ("classifier: rejected proposal reopened", K, '                if n["status"] == "rejected":', "                if False:"),
    ("classifier: bad regex crashes", K, "or any(_search(rx, branch)", "or any(re.search(rx, branch)"),
    ("cli: regex not validated", C, "            re.compile(rx)", "            pass"),
    ("cli: edge note resets weight", C, "                if args.weight is not None:\n                    g.set_weight",
     "                if True:\n                    g.set_weight"),
    ("cli: edge note ignored", C, 'g.edge(args.child, args.parent)["note"] = args.note', "pass"),
    ("cli: manual estimate has no time", C, "session_last_ms=int(time.time() * 1000))", "session_last_ms=0)"),
    ("no weight sum check", S, "if total > 1 + 1e-9:", "if False:"),
    ("no weight range check", S, "not 0 <= weight <= 1", "False"),
    ("duplicate edge allowed", S, "if self.edge(child, parent):\n            raise", "if False:\n            raise"),
    ("add_node not atomic", S, "            self.remove_node(nid)\n            raise", "            raise"),
    ("side change unchecked", S, "        if new[\"side\"] != node[\"side\"]:", "        if False:"),
    ("from_json trusts edges", S, "            g.add_edge(e[\"child\"], e[\"parent\"], weight=e.get(\"weight\"), note=e.get(\"note\", \"\"))",
     "            g.edges.append({\"child\": e[\"child\"], \"parent\": e[\"parent\"], \"weight\": e.get(\"weight\"), \"note\": \"\"})"),
    ("edit saves on exception", S, "            yield g\n            self._save_graph(g)",
     "            try:\n                yield g\n            finally:\n                self._save_graph(g)"),
    ("stale lock never taken", S, "os.path.getmtime(path) > stale", "os.path.getmtime(path) > 10**9"),
    ("links first wins", S, "last[(rec.get(\"session_id\"), rec.get(\"node_id\"))] = rec",
     "last.setdefault((rec.get(\"session_id\"), rec.get(\"node_id\")), rec)"),
    ("estimate by write time", P, "(l.get(\"session_last_ms\") or 0) > (best.get(\"session_last_ms\") or 0)",
     "(l.get(\"at\") or 0) > (best.get(\"at\") or 0)"),
    ("rejected links count", P, "return [l for l in links if l.get(\"status\", \"accepted\") == \"accepted\"]",
     "return [l for l in links if l.get(\"status\") != \"bogus\"]"),
    ("free weights get nothing", P, "free_share = (1 - explicit) / n_free if n_free else Fraction(0)",
     "free_share = Fraction(0)"),
    ("own criteria ignored in parent", P, "                pct += rest * crit_ratio * 100", "                pass"),
    ("done status ignored", P, "        if node[\"status\"] == \"done\":", "        if False:"),
    ("area child counted", P, "if graph.nodes[c][\"kind\"] == \"project\" and graph.nodes[c]", "if graph.nodes[c]"),
    ("unconfirmed children count", P, " and graph.nodes[c][\"status\"] in CONFIRMED]", "]"),
    ("rollup from proposed node", P, "[nid] if ok(nid) else []", "[nid]"),
    ("rollup through proposed parent", P, "                if ok(p):\n                    todo.append(p)", "                todo.append(p)"),
    ("rejected node links count", P, " or graph.nodes[l[\"node_id\"]][\"status\"] == \"rejected\":", ":"),
    ("bare link wins stats", P, "rank = lambda l: (\"active_ms\" in l, l.get(\"at\") or 0)", "rank = lambda l: l.get(\"at\") or 0"),
    ("unknown below shown as 0%", P, "res[\"pct\"] = pct if known or crit_ratio is not None else None", "res[\"pct\"] = pct"),
    ("partial flag lost", P, "                res[\"partial\"] = True", "                pass"),
    ("diamond double count", P, "            \"sessions\": len(sessions),",
     "            \"sessions\": sum(len(own[d]) for d in below | {nid}),"),
    ("cli link side check off", C, "if side is not None and node_side not in (side, \"shared\") and not args.force:",
     "if False:"),
    ("cli prints repeat in full", C, "        if nid in printed:", "        if False:"),
    ("merge: sides may differ", S, '        if na["side"] != nb["side"]:', "        if False:"),
    ("merge: b's edge does not win", S, 'if e["parent"] != b and not self.edge(b, e["parent"]):', 'if e["parent"] != b:'),
    ("merge: children not moved", S, "        for e in downs:", "        for e in []:"),
    ("merge: criteria not carried", S, '        nb["criteria"] += [', '        nb["criteria"] + ['),
    ("web: decision not manual", WEB, '    out.update(fields, source="manual")', "    out.update(fields)"),
    ("web: move across sides", WEB, 'if side is not None and to_side not in (side, "shared"):', "if False:"),
    ("web: side from record only", WEB, "    return store.side_of_session(rows[sid]) if sid in rows else None", "    return None"),
    ("web: move side not from old node", WEB, '            side = g.nodes[nid]["side"]  # nothing', "            pass  # nothing"),
    ("web: side change unchecked", WEB, 'if s is not None and new_side not in (s, "shared"):', "if False:"),
    ("web: criteria of rejected link", WEB, '        if cur.get("status") == "rejected":\n            raise GoalError("the link is rejected',
     '        if False:\n            raise GoalError("the link is rejected'),
    ("web: reading creates the folder", WEB, "    if not os.path.isdir(goals_root()):", "    if False:"),
    ("web: any field type", WEB, "    if not isinstance(v, str):\n        raise GoalError(\"field {0} must be a string", "    if False:\n        raise GoalError(\"field {0} must be a string"),
    ("web: done not bool", WEB, "        if not isinstance(done, bool):", "        if False:"),
    ("web: any node id", WEB, "        check_new_id(new_id)\n", ""),
    ("web: merge overrules manual rejection", WEB, '(kept.get("status") == "rejected" and kept.get("source") not in AUTO_SOURCES)\n            or ', ""),
    ("web: rule rejection blocks merge", WEB, 'kept.get("source") not in AUTO_SOURCES)', 'kept.get("source") != "classifier")'),
    ("web: merge equal status overwrites", WEB, ' >= LINK_RANK.get(l.get("status"), 0))', ' > LINK_RANK.get(l.get("status"), 0))'),
    ("web: merged decision not manual", WEB, "                moved = _decided(l)\n", '                moved = {k: v for k, v in l.items() if k != "at"}\n'),
    ("web: merged proposal made manual", WEB, '            if l.get("status") != "proposed":\n                moved', "            if True:\n                moved"),
    ("store: graph saved before links checked", S, "            recs = self._prepare_links(out)\n            self._save_graph(g)",
     "            self._save_graph(g)\n            recs = self._prepare_links(out)"),
    ("web: moved link keeps criteria", WEB, 'status="accepted", criteria_done=[])', 'status="accepted")'),
    ("web: link status unchecked", WEB, '        if status not in ("accepted", "rejected"):', "        if False:"),
    ("web: criteria by position", WEB, ' if c["text"] in texts]', "]"),
    ("web: update takes any field", WEB, 'for k in ("title", "description", "kind", "status", "side") if k in body}',
     'for k in body if k not in ("action", "node_id")}'),
    ("web: deleted node keeps links", WEB, "    out += _rejections(links, nid)\n", "    pass\n"),
    ("web: merge overwrites target link", WEB, "        b_wins = kept is not None and (", "        b_wins = False and ("),
    ("web: merge keeps old links", WEB, "_merged_links(links, nid, into) + _rejections(links, nid)", "_merged_links(links, nid, into)"),
    ("web: unknown node links listed", WEB, '        if l.get("node_id") not in g.nodes:\n            continue',
     '        if False:\n            continue'),
    ("web: inbox keeps rejected nodes", WEB, ' and g.nodes[l["node_id"]]["status"] != "rejected":', ":"),
    ("web: inbox oldest first", WEB, 'key=lambda s: -(s["last_ms"] or 0)', 'key=lambda s: s["last_ms"] or 0'),
    ("web: goals dir fixed at import", WEB, 'return os.environ.get("GOALS_DIR") or os.path.join(HOME, ".claude", "goals")',
     # a throwaway folder stands for "the folder seen at import": the real ~/.claude/goals must never be touched
     "return GOALS_DIR_AT_IMPORT\nGOALS_DIR_AT_IMPORT = __import__(\"tempfile\").mkdtemp()"),
    ("server: goals POST without token", SRV, "        if not self.host_ok() or not self.token_ok():\n            return self.send_json(403, {\"error\": \"forbidden\"})",
     "        if not self.host_ok():\n            return self.send_json(403, {\"error\": \"forbidden\"})"),
    ("server: goal errors not translated", SRV, "        raise ActionError(e.to(lang()))\n    return dict(extra", "        raise ActionError(str(e))\n    return dict(extra"),
    ("server: goal messages not translated", SRV, "message=msg.to(lang())", "message=msg"),
    ("store: backup of the same clock tick replaced", S, "        ns += 1\n    return path", "        break\n    return path"),
    ("store: old Russian summaries shown as they are", S, 'OLD_SUMMARIES.get(rec["summary"], rec["summary"])', 'rec["summary"]'),
    ("store: a person's summary rewritten", S, 'if rec.get("source") in AUTO_SOURCES and isinstance(', "if isinstance("),
    ("web: a person's summary taken for the program's", WEB, ' or rec.get("source") in AUTO_SOURCES and rec.get("summary") in', ' or rec.get("summary") in'),
    ("web: a decision forgets whose summary it is", WEB, '        out["own_summary"] = True', "        pass"),
    ("web: a decision about a decision forgets it", WEB, 'return bool(rec.get("own_summary")) or ', "return "),
    ("classifier: a failure looks final", K, 'return outcome.startswith(FAILED + ": ")', "return False"),
    ("classifier: a goal named error is a failure", K, 'return outcome.startswith(FAILED + ": ")', "return FAILED in outcome"),
    ("store: letters of another alphabet lost", S, '"\\n").encode("utf-8") for r in recs)', '"\\n").encode("ascii", "replace") for r in recs)'),
    ("hook: letters of another alphabet lost in the log", H, '{text}\\n".encode("utf-8", "replace")', '{text}\\n".encode("ascii", "replace")'),
    ("server: a spoilt graph told in English", SRV, "        raise ActionError(e.to(lang()))\n\n\ndef goals_action", "        raise ActionError(str(e))\n\n\ndef goals_action"),
    ("i18n: arguments filled in turn", I18N, "return HOLE.sub(lambda m: str(args[int(m.group(1))]), text) if args else text",
     'for i, a in enumerate(args):\n        text = text.replace("{%d}" % i, str(a))\n    return text'),
    ("i18n: words of a person translated", I18N, "*(a.to(code) if isinstance(a, Text) else a for a in self.params)",
     "*(tr(a, code) if isinstance(a, str) else a for a in self.params)"),
    ("i18n: a sentence without arguments is a template", I18N, " if args else text", ""),
    ("cli: any node id taken", C, "        check_new_id(args.id)\n", ""),
    ("cli side filter off", C,"visible = set(g.visible_to(side)) if side else set(g.nodes)", "visible = set(g.nodes)"),
    ("hook: session without transcript queued", H, "or not os.path.isfile(path):", "or False:"),
    ("hook: any session id", H, "or not SID_RX.fullmatch(sid):", "or False:"),
    ("hook: non-object input", H, "    if not isinstance(d, dict):\n        return None", "    if False:\n        return None"),
    ("hook: worker started twice", H, "    if worker_running(store.worker_lock_path):", "    if False:"),
    ("worker: inbox entry keeps old tries", W, "                q[sid] = item\n", "                q[sid] = {**q[sid], **item} if sid in q else item\n"),
    ("worker: leftover resets tries", W, 'if sid not in q or _num(item.get("at")) > _num(q[sid].get("at")):', "if True:"),
    ("worker: inbox dropped before the queue is written", W, "    entries, taken = store.take_inbox()\n",
     "    entries, taken = store.take_inbox()\n    store.drop_taken(taken)\n"),
    ("inbox: unreadable file dropped", S, "            except OSError:\n                continue  # not readable now",
     "            except OSError:\n                item = None  # not readable now"),
    ("hook: takes the queue lock", H, "    store.put_inbox(sid, item)", "    store.change_queue(lambda q: q.__setitem__(sid, item), wait=0.2)"),
    ("worker: no inbox look after exit", W, "            if store.inbox_waiting() and lock.acquire():", "            if False:"),
    ("inbox: read in place", S, '                aside = f"{path}.{os.urandom(4).hex()}.taking"\n                try:\n                    _retry(lambda: os.replace(path, aside))\n                except FileNotFoundError:\n                    continue',
     "                aside = path"),
    ("inbox: older entry wins", S, "_at(item) >= _at(out[sid])", "True"),
    ("inbox: dead hook temp kept", S, "if time.time() - os.path.getmtime(path) > 3600:", "if False:"),
    ("inbox: killed worker's files left", S, 'elif name.endswith(".taking"):\n                aside = path', 'elif False:\n                aside = path'),
    ("worker: parked entry keeps it alive", W, '    return not item.get("parked") or', "    return True or"),
    ("worker: dropped without parking", W, '        elif cur.get("rounds", 0) + 1 < MAX_ROUNDS:', "        elif False:"),
    ("worker: parked for ever", W, '        elif cur.get("rounds", 0) + 1 < MAX_ROUNDS:', "        elif True:"),
    ("worker: retry stays parked", W, '            cur.pop("parked", None)\n', ""),
    ("worker: written links asked again", W, '        if applied.get("result"):', "        if False:"),
    ("classify: links written unannounced", K, '        applied["result"] = result', "        pass"),
    ("watchdog: never fires", W, "        if after - _beat[0] > limit:", "        if False:"),
    ("watchdog: fires on a fresh beat", W, "        if after - _beat[0] > limit:", "        if True:"),
    ("watchdog: machine sleep ends the worker", W, "        if after - before > every * 3 + 30:", "        if False:"),
    ("watchdog: claude tree left alive", W, "            kill_running()\n", ""),
    ("runner: kill_running kills nothing", K, "    for p in list(_running):\n        _kill_tree(p)", "    pass"),
    ("runner: interrupt leaves the tree", K, "    except BaseException:\n        _kill_tree(p)", "    except subprocess.TimeoutExpired:\n        _kill_tree(p)"),
    ("watchdog: not started", W, "        threading.Thread(target=watchdog, args=(store,), daemon=True).start()\n", ""),
    ("worker: no heartbeat", W, "def beat():\n    _beat[0] = time.monotonic()", "def beat():\n    pass"),
    ("runner: only the child killed", K, "        _kill_tree(p)\n        raise", "        p.kill()\n        raise"),
    ("runner: waits for pipes after the kill", K, "        _kill_tree(p)\n        raise", "        _kill_tree(p)\n        p.communicate()\n        raise"),
    ("hook: KeyboardInterrupt escapes", H, "    except BaseException:  # KeyboardInterrupt", "    except Exception:  # KeyboardInterrupt"),
    ("hook: unwritable log raises", H, "    except Exception:\n        pass\n", "    except FileNotFoundError:\n        pass\n"),
    ("hook: waits on the graph lock", S, "self._lock(wait, self.queue_lock_path, stale=QUEUE_STALE)", "self._lock(wait, stale=QUEUE_STALE)"),
    ("spawn: console-less worker", H, "flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP", "flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP"),
    ("spawn: no breakaway", H, "creationflags=flags | CREATE_BREAKAWAY_FROM_JOB", "creationflags=flags"),
    ("spawn: no fallback inside a strict job", H, "    except PermissionError:  # the job forbids", "    except ZeroDivisionError:  # the job forbids"),
    ("spawn: pythonw kept", H, 'if name.lower() == "pythonw.exe" and', "if False and"),
    ("spawn: not isolated", H, 'return [exe, "-I", "-c", WORKER_BOOT', 'return [exe, "-c", WORKER_BOOT'),
    ("worker lock: not locked", W, "                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)", "                pass"),
    ("worker: second worker runs", W, "    if not lock.acquire():\n        if sys.stderr:", "    if not lock.acquire() and False:\n        if sys.stderr:"),
    ("worker: lock kept after a crash", W, "    finally:\n        lock.release()", "    finally:\n        pass"),
    ("worker: idle threshold exclusive", W, "    if t < due:", "    if t <= due:"),
    ("worker: idle not waited", W, "st.st_mtime + IDLE_S", "st.st_mtime"),
    ("worker: retry time ignored", W, 'max(st.st_mtime + IDLE_S, _num(item.get("retry_at")))', "st.st_mtime + IDLE_S"),
    ("worker: sleeps past the poll", W, "sleep(min(POLL_S, max(1, min(waits))))", "sleep(max(1, min(waits)))"),
    ("worker: unchanged session read again", W, '    if last.get("key") == key and last.get("cli_org") == cli_org:', "    if False:"),
    ("worker: cache ignores account", W, ' and last.get("cli_org") == cli_org:', ":"),
    ("worker: key unlike the index", W, 'row.update(path=item["path"], size=key[0], mtime_ms=key[1])', 'row.update(path=item["path"])'),
    ("worker: empty session sent", W, '        if not row.get("n_user"):', "        if False:"),
    ("worker: one crash stops the queue", W, "    except Exception as e:  # one bad transcript", "    except ImportError as e:  # one bad transcript"),
    ("worker: model error counted done", W, '("error" if classify.failed(res) else "done")', '"done"'),
    ("worker: error parked at once", W, "        elif tries < MAX_TRIES:", "        elif False:"),
    ("worker: error retried forever", W, "        elif tries < MAX_TRIES:", "        elif True:"),
    ("session: whole graph shown", C, "render_tree(g, links, view)]", "render_tree(g, links, None)]"),
    ("session: no side sees personal", C, 'view = side or "shared"', 'view = side or "personal"'),
    ("session: other side's link shown", C, "        if nid not in visible:  # not even the id", "        if nid not in g.nodes:  # not even the id"),
    ("side view counts the other side", C, "    if side:\n        g = visible_part(g, visible)", "    if False:\n        g = visible_part(g, visible)"),
    ("worker: console account read once", W, "    while True:\n        beat()\n        q = _take(",
     "    org_of = (lambda o: lambda: o)(org_of())\n    while True:\n        beat()\n        q = _take("),
    ("worker: unread account counted as other", W, "    if not cli_org:\n        return \"error\"", "    if False:\n        return \"error\""),
    ("worker: bad 'at' crashes the sort", W, 'key=lambda kv: _num(kv[1].get("at"))', 'key=lambda kv: kv[1].get("at") or 0'),
    ("worker: bad retry_at crashes", W, 'max(st.st_mtime + IDLE_S, _num(item.get("retry_at")))',
     'max(st.st_mtime + IDLE_S, item.get("retry_at") or 0)'),
    ("worker: retry not doubled", W, "RETRY_S * 2 ** (tries - 1)", "RETRY_S"),
    ("worker: unreadable entry crashes", W, "    except (OSError, KeyError, TypeError):", "    except KeyError:"),
    ("worker: probe writes its pid", W, "        self.fd = fd\n        return True", "        self.fd = fd\n        self.write_pid()\n        return True"),
    ("worker: silent when already running", W, "            print(f\"the worker is already", "            0 and print(f\"the worker is already"),
    ("worker boot: failure silent", H, "except BaseException as e:  # a checkout without the package", "except ZeroDivisionError as e:  # a checkout without the package"),
    ("worker boot: repo shadows stdlib", H, "sys.path.append({parent!r})", "sys.path.insert(0, {parent!r})"),
    ("loader: unwritable log raises", "hooks/goals_stop.py", "    except BaseException:\n        pass", "    except BaseException:\n        raise"),
    ("loader: repo shadows stdlib", "hooks/goals_stop.py", "    sys.path.append(REPO)", "    sys.path.insert(0, REPO)"),
    ("loader: failure raises", "hooks/goals_stop.py", "except BaseException as e:\n    try:", "except ZeroDivisionError as e:\n    try:"),
    ("spawn: worker keeps the session's folder", H, "close_fds=True,\n              cwd=root)", "close_fds=True)"),
    ("spawn: no own process group", H, "flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP", "flags = CREATE_NO_WINDOW"),
    ("hook: any file as transcript", H, 'or not path.endswith(".jsonl") or', "or"),
    ("hook: log never rotated", H, '                os.replace(path, path + ".1")', "                pass"),
    ("hook: terminal stdin read", H, "if stdin is None or sys.stdin.isatty():", "if stdin is None:"),
    ("queue: written without change", S, "            if json.dumps(q, sort_keys=True) != before:", "            if True:"),
    ("queue: broken file raises", S, "        except ValueError:  # a hand-edited or broken file", "        except KeyError:  # a hand-edited or broken file"),
    ("queue: bad entries kept", S, "{k: v for k, v in q.items() if isinstance(v, dict)}", "q"),
    ("queue: lock stale like the graph's", S, "self.queue_lock_path, stale=QUEUE_STALE)", "self.queue_lock_path)"),
    ("queue: live lock broken", S, "QUEUE_STALE = 15", "QUEUE_STALE = 1"),
    ("session: other sessions' links", C, 'mine = [l for l in links if l.get("session_id") == s["id"]]', "mine = list(links)"),
    # contribution feed, stats of manual links, the “Graph” layout
    ("feed: own node only", P, "        for nid in hit:\n            out[nid].append(l)",
     '        for nid in {l["node_id"]}:\n            out[nid].append(l)'),
    ("feed: climbs past proposed nodes", P, "        for nid in hit:\n            out[nid].append(l)",
     '        for nid in hit | graph.ancestors(l["node_id"]):\n            out[nid].append(l)'),
    ("feed: oldest first", P, "newest = lambda l: (-when(l),", "newest = lambda l: (when(l),"),
    ("feed: tie ignores the newer record", P, ' -(l.get("at") or 0), l["session_id"]', ' l["session_id"]'),
    ("cli link: no active time", C, ',\n                       active_ms=active_ms([it["ts"] for it in items]))', ")"),
    ("web: feed not sent", WEB, '"feed": progress.feed(g, links, {sid: r.get("last_ms") for sid, r in rows.items()})}', '"feed": {}}'),
    ("web: move drops session stats", WEB, 'moved = _decided(cur, node_id=to, status="accepted", criteria_done=[])',
     'moved = _decided({k: cur[k] for k in ("session_id", "summary", "side") if k in cur}, node_id=to, status="accepted", criteria_done=[])'),
    ("web: merge drops session stats", WEB, 'moved = {k: v for k, v in l.items() if k != "at"}',
     'moved = {k: v for k, v in l.items() if k not in ("at", "active_ms", "out_tokens", "session_last_ms")}'),
    ("web: decision drops session stats", WEB, '    out = {k: v for k, v in rec.items() if k != "at"}',
     '    out = {k: v for k, v in rec.items() if k not in ("at", "active_ms", "session_last_ms")}'),
    # JS mutants stay valid code: a SyntaxError in node's output would read as "does not load"
    ("graph: layer by the shortest path", PG, "for (const p of ups[id]) k = Math.max(k, at(p) + 1);",
     "for (const p of ups[id]) k = k ? Math.min(k, at(p) + 1) : at(p) + 1;"),
    ("graph: hidden parent's edges kept", PG, "return edges.filter(e => has.has(e.child) && has.has(e.parent) && e.child !== e.parent);",
     "return edges.filter(e => has.has(e.child) && e.child !== e.parent);"),
    ("graph: `in` finds Object members", PG, "if (Object.hasOwn(layer, id)) return layer[id];", "if (id in layer) return layer[id];"),
    ("graph: equal titles not by id", PG, "name(a).localeCompare(name(b)) || (a < b ? -1 : a > b ? 1 : 0);", "name(a).localeCompare(name(b));"),
    ("feed: by the record's date, not the session's", P, "when = lambda l: (last_ms or {}).get(l[\"session_id\"]) or l.get(\"session_last_ms\") or 0",
     "when = lambda l: l.get(\"session_last_ms\") or 0"),
    ("web: feed without the session list's dates", WEB, "progress.feed(g, links, {sid: r.get(\"last_ms\") for sid, r in rows.items()})",
     "progress.feed(g, links)"),
    ("graph: order by id, not title", PG, "const order = layers.map(row => [...row].sort(byName));", "const order = layers.map(row => [...row]);"),
    ("graph: no barycentre", PG, "order[k] = [...order[k]].sort((x, y) => b[x] - b[y]);", "order[k] = [...order[k]];"),
    ("graph: no upward sweep", PG, "for (let k = order.length - 2; k >= 0; k--) sweep(k, downs);", "for (let k = -1; k >= 0; k--) sweep(k, downs);"),
    ("graph: best order not kept", PG, "if (n < bestN) {", "if (false) {"),
    ("graph: crossings inverted", PG, "(xAt(a, bot) - xAt(b, bot)) < 0) n++;", "(xAt(a, bot) - xAt(b, bot)) > 0) n++;"),
    ("graph: boxes may overlap", PG, "L[i] = i ? Math.max(want[i], L[i - 1] + gap(row[i - 1], row[i])) : want[i];",
     "L[i] = i ? Math.max(want[i], L[i - 1]) : want[i];"),
    ("graph: children not under parents", PG, "place(order[k], order[k].map(id => mean(ups[id], x[id])));",
     "place(order[k], order[k].map(id => mean([], 0)));"),
    ("graph: rows overlap vertically", PG, "y: o.pad + lay[id] * (o.h + o.gy)})", "y: o.pad + lay[id] * o.gy})"),
    ("graph: width misses the padding", PG, "width: all.length ? right - left + 2 * o.pad : 0,", "width: all.length ? right - left : 0,"),
    ("graph: long edge straight through", PG, "for (let k = lay[e.parent] + 1; k < lay[e.child]; k++) {",
     "for (let k = lay[e.child]; k < lay[e.child]; k++) {"),
    ("graph: title cut one too long", PG, '.slice(0, per - 1).trimEnd() + "…"', '.slice(0, per).trimEnd() + "…"'),
    ("cli: patched PROJECTS leaks real Antigravity", C, "return None if PROJECTS == _DEFAULT_PROJECTS else []", "return None"),
    ("cli: find_session ignores Antigravity", C, "if ag_roots != []:", "if False:"),
    ("cli: find_session ignores Codex", C, "if codex_homes != []:", "if False:"),
]


RAN_RX = re.compile(r"^Ran (\d+) tests?", re.M)


def run_copy(mutant=None):
    """Run the goal tests in a throwaway copy, optionally with one mutant applied.
    Returns (verdict, detail): verdict is ok / failed / broken."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    tmp = tempfile.mkdtemp(prefix="mut-")
    try:
        dst = os.path.join(tmp, "repo")
        shutil.copytree(REPO, dst, ignore=shutil.ignore_patterns(".git", "build", "*.egg-info", "__pycache__", ".serena", "*.tmp", "*.tmp.*"))
        if mutant:
            _, rel, *pairs = mutant  # old, new, and more such pairs when one rule needs two places
            path = os.path.join(dst, rel)
            with open(path, "rb") as f:
                src = f.read().decode("utf-8")
            for old, new in zip(pairs[::2], pairs[1::2]):
                if src.count(old) != 1:
                    return "broken", f"{src.count(old)} matches of the mutated text"
                src = src.replace(old, new)
            with open(path, "wb") as f:
                f.write(src.encode("utf-8"))
        try:
            r = subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-p",
                                "test_goals*.py"], cwd=dst, capture_output=True, encoding="utf-8", errors="replace",
                               env=env, stdin=subprocess.DEVNULL, timeout=300)
        except subprocess.TimeoutExpired:
            # a mutant that makes a test hang: caught, but by the clock and not by an assertion; worth a guard
            return "failed", "TIMEOUT after 300 s (a test hung: add a bound to it)"
        m = RAN_RX.search(r.stderr)
        ran = int(m.group(1)) if m else 0
        fails = [l for l in r.stderr.splitlines() if l.startswith(("FAIL:", "ERROR:"))]
        if re.search(r"\b(SyntaxError|ImportError|ModuleNotFoundError|IndentationError)\b", r.stderr):
            return "broken", "the code does not load: " + r.stderr.strip().splitlines()[-1]
        if ran != BASELINE.get("ran", ran):
            return "broken", f"ran {ran} tests, baseline {BASELINE['ran']}"
        if r.returncode == 0:
            return "ok", f"ran {ran}"
        return "failed", f"{fails[0] if fails else r.stderr.strip().splitlines()[-1]}  ({len(fails)} failing)"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


BASELINE = {}


def main():
    """`--only TEXT` runs just the mutants whose name contains TEXT (a new rule's mutants; the full run is the check
    before a commit). The baseline and the canary rules of the full run are the same."""
    global MUTANTS
    if "--only" in sys.argv:
        text = sys.argv[sys.argv.index("--only") + 1]
        MUTANTS = [m for m in MUTANTS if text in m[0]]
        if not MUTANTS:
            print(f"no mutant has {text!r} in its name")
            return 1
    verdict, detail = run_copy()
    if verdict != "ok":
        print(f"BASELINE FAILED ({verdict}): {detail}\nan unmutated copy must pass; nothing below would mean anything")
        return 1
    BASELINE["ran"] = int(detail.split()[1])
    print(f"baseline: {detail} tests pass in a clean copy")
    bad = 0
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for mutant, (verdict, detail) in zip(MUTANTS, pool.map(run_copy, MUTANTS)):
            name = mutant[0]
            canary = name.startswith("CANARY")
            if verdict == "broken":
                print(f"BROKEN MUTANT: {name}: {detail}")
                bad += 1
            elif canary:
                if verdict == "ok":
                    print(f"canary ok: {name} survived as it must")
                else:
                    print(f"SUSPECT: canary {name} was 'caught' ({detail}): the runner reports caught for everything")
                    bad += 1
            elif verdict == "ok":
                print(f"SURVIVED: {name}")
                bad += 1
            else:
                print(f"caught:   {name}  <- {detail}")
    print(f"\n{len(MUTANTS)} mutants, {bad} survived/broken/suspect")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
