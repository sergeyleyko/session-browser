"""Codex session adapter: discovery, scanning, tokens, account, transcript. All data here is made up."""
import base64
import json
import os
import pickle
import sys
import tempfile
import unittest
from unittest import mock

from sessionbrowser import codex

SID1 = "01990000-0000-7000-8000-000000000001"
SID2 = "01990000-0000-7000-8000-000000000002"
SID3 = "01990000-0000-7000-8000-000000000003"
SID4 = "01990000-0000-7000-8000-000000000004"
RID = "01990000-0000-7000-8000-0000000000ff"  # a rollout id of its own, as a reverted thread has


def rec(kind, payload, ts="2026-12-01T10:00:00.000Z"):
    return {"timestamp": ts, "type": kind, "payload": payload}


def meta(sid=SID1, cwd="D:\\proj", **kw):
    p = {"id": sid, "timestamp": "2026-12-01T10:00:00.000Z", "cwd": cwd, "originator": "codex_cli_rs",
         "cli_version": "0.150.0", "source": "cli", "model_provider": "openai"}
    p.update(kw)
    return rec("session_meta", p)


def turn(model="gpt-5.5", cwd="D:\\proj", **kw):
    return rec("turn_context", dict({"cwd": cwd, "model": model, "approval_policy": "on-request"}, **kw))


def user_event(text, **kw):
    return rec("event_msg", {"type": "user_message", "message": text}, **kw)


def raw_user(text):
    return rec("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]})


def answer(text, **kw):
    return rec("response_item", {"type": "message", "role": "assistant",
                                 "content": [{"type": "output_text", "text": text}]}, **kw)


def usage(inp, cached, out, write=0):
    return {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": write,
            "output_tokens": out, "reasoning_output_tokens": 0, "total_tokens": inp + out}


def tokens(total, last=None, window=258400):
    info = {"total_token_usage": total, "model_context_window": window}
    if last is not None:
        info["last_token_usage"] = last
    return rec("event_msg", {"type": "token_count", "info": info})


def write_rollout(home, records, sid=SID1, rid=None, sub="sessions/2026/12/01", stamp="2026-12-01T10-00-00", mtime=None):
    folder = os.path.join(home, *sub.split("/"))
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"rollout-{stamp}-{sid}{'_' + rid if rid else ''}.jsonl")
    with open(path, "wb") as f:
        for r in records:
            f.write(r if isinstance(r, bytes) else json.dumps(r, ensure_ascii=False).encode("utf-8") + b"\n")
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


def write_auth(home, email="me@example.com", account="acc-1"):
    claims = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    with open(os.path.join(home, "auth.json"), "w", encoding="utf-8") as f:
        json.dump({"tokens": {"id_token": f"h.{claims}.s", "access_token": "SECRET", "account_id": account}}, f)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "codex")
        os.makedirs(self.home)
        self.cache = os.path.join(self.tmp.name, "cache.json")

    def load(self):
        rows, scanned = codex.load_index(homes=[self.home], cache_path=self.cache)
        return {r["id"]: r for r in rows}, scanned

    def one(self, records, **kw):
        if os.path.exists(self.cache):  # a file rewritten at the same size within one clock tick looks unchanged
            os.remove(self.cache)
        write_rollout(self.home, records, **kw)
        return self.load()[0][SID1]


class Homes(Base):
    def test_codex_home_variable_replaces_the_default_and_repeats_count_once(self):
        other = os.path.join(self.tmp.name, "other")
        os.makedirs(other)
        with mock.patch.dict(os.environ, {"CODEX_HOME": f"{self.home}, {other},{self.home}"}):
            self.assertEqual(codex.default_homes(), [os.path.realpath(self.home), os.path.realpath(other)])

    def test_default_is_dot_codex_of_the_user_and_a_missing_one_is_no_home(self):
        with mock.patch.dict(os.environ, {"CODEX_HOME": " "}):
            self.assertEqual(codex.default_homes(user_home=self.tmp.name), [])
            os.makedirs(os.path.join(self.tmp.name, ".codex"))
            self.assertEqual(codex.default_homes(user_home=self.tmp.name),
                             [os.path.realpath(os.path.join(self.tmp.name, ".codex"))])


class Discovery(Base):
    def test_sessions_and_archived_sessions_are_listed_other_files_are_not(self):
        write_rollout(self.home, [meta(), user_event("one")])
        write_rollout(self.home, [meta(SID2), user_event("two")], sid=SID2, sub="archived_sessions")
        with open(os.path.join(self.home, "sessions", "notes.jsonl"), "w") as f:
            f.write("{}\n")
        self.assertEqual(set(self.load()[0]), {SID1, SID2})

    def test_active_copy_wins_over_a_fresher_archived_one(self):
        active = write_rollout(self.home, [meta(), user_event("active")], mtime=1000)
        write_rollout(self.home, [meta(), user_event("archived")], sub="archived_sessions", mtime=2000)
        rows, _ = self.load()
        self.assertEqual(rows[SID1]["path"], active)

    def test_a_thread_in_several_rollouts_is_one_session_from_the_fresher(self):
        write_rollout(self.home, [meta(), user_event("before revert")], mtime=1000)
        write_rollout(self.home, [meta(), user_event("after revert")], rid=RID, stamp="2026-12-01T11-00-00", mtime=2000)
        rows, _ = self.load()
        self.assertEqual(list(rows), [SID1])
        self.assertEqual(rows[SID1]["first"], "after revert")

    def test_subagent_and_internal_threads_are_counted_under_their_parent_not_listed(self):
        write_rollout(self.home, [meta(), user_event("parent")])
        write_rollout(self.home, [meta(SID2, source={"subagent": {"thread_spawn": {"parent_thread_id": SID1, "depth": 1}}}),
                                  user_event("child")], sid=SID2)
        write_rollout(self.home, [meta(SID3, source={"subagent": "review"}, parent_thread_id=SID1), user_event("r")], sid=SID3)
        write_rollout(self.home, [meta(SID4, source={"internal": "guardian"}, parent_thread_id=SID1), user_event("g")], sid=SID4)
        rows, _ = self.load()
        self.assertEqual(list(rows), [SID1])
        self.assertEqual(rows[SID1]["subagents"], 3)

    def test_unchanged_files_come_from_the_cache_and_a_failed_read_is_not_cached(self):
        write_rollout(self.home, [meta(), user_event("one")])
        with mock.patch.object(codex, "scan_rollout", side_effect=PermissionError):
            self.assertEqual(self.load(), ({}, 0))
        self.assertEqual(self.load()[1], 1)
        rows, scanned = self.load()
        self.assertEqual((rows[SID1]["first"], scanned), ("one", 0))

    def test_a_busy_file_shows_what_was_read_before_and_is_read_again_later(self):
        write_rollout(self.home, [meta(), user_event("one")])
        self.load()
        write_rollout(self.home, [meta(), user_event("one"), user_event("two")])
        with mock.patch.object(codex, "scan_rollout", side_effect=PermissionError):
            self.assertEqual(self.load()[0][SID1]["n_user"], 1)
        self.assertEqual(self.load()[0][SID1]["n_user"], 2)

    def test_the_later_rollout_wins_whatever_the_file_times_and_the_compression_say(self):
        write_rollout(self.home, [meta(), user_event("before revert")], mtime=5000)
        late = write_rollout(self.home, [meta(), user_event("after revert")], rid=RID, stamp="2026-12-01T11-00-00",
                             sub="archived_sessions", mtime=1000)
        self.assertEqual(self.load()[0][SID1]["path"], late)
        os.rename(late, late + ".zst")
        with mock.patch.object(codex, "zstd", object()):  # it can be read, so it still wins
            self.assertEqual(codex.discover([self.home])[SID1]["path"], late + ".zst")

    def test_without_zstd_a_compressed_copy_does_not_hide_a_readable_one(self):
        path = write_rollout(self.home, [meta(), user_event("one")])
        os.rename(path, path + ".zst")
        plain = write_rollout(self.home, [meta(), user_event("one")], sub="archived_sessions")
        with mock.patch.object(codex, "zstd", None):
            self.assertEqual(self.load()[0][SID1]["path"], plain)

    def test_a_cache_of_another_version_is_not_used(self):
        write_rollout(self.home, [meta(), user_event("one")])
        self.load()
        with mock.patch.object(codex, "CACHE_VERSION", "other"):
            self.assertEqual(self.load()[1], 1)

    def test_a_cache_that_cannot_be_written_costs_nothing(self):
        write_rollout(self.home, [meta(), user_event("one")])
        with mock.patch.object(codex, "_write_bytes", side_effect=PermissionError):
            self.assertEqual(self.load()[0][SID1]["first"], "one")

    @unittest.skipIf(sys.version_info < (3, 14), "zstd is in the standard library since 3.14")
    def test_compressed_rollout_is_read_and_the_plain_copy_wins(self):
        from compression import zstd
        plain = write_rollout(self.home, [meta(), user_event("packed")])
        with open(plain, "rb") as f:
            data = f.read()
        os.remove(plain)
        with open(plain + ".zst", "wb") as f:
            f.write(zstd.compress(data))
        self.assertEqual(self.load()[0][SID1]["first"], "packed")
        self.assertEqual(codex.read_transcript(plain + ".zst")["items"][0]["text"], "packed")
        write_rollout(self.home, [meta(), user_event("plain")], mtime=1000)
        self.assertEqual(self.load()[0][SID1]["first"], "plain")


class Scan(Base):
    def test_facts_of_a_session(self):
        s = self.one([
            meta(git={"branch": "feature", "commit_hash": "abc"}, cwd="\\\\?\\D:\\proj"),
            raw_user("# AGENTS.md instructions for D:\\proj\n\n<INSTRUCTIONS>\nx\n</INSTRUCTIONS>"),
            turn(), raw_user("hello"), user_event("hello"),
            answer("hi", ts="2026-12-01T10:00:09.000Z"),
            turn(model="gpt-5.6-luna", cwd="D:\\elsewhere"), user_event("more"), answer("a"), answer("b"),
        ])
        self.assertEqual((s["source"], s["id"], s["first"], s["texts"]), ("codex", SID1, "hello", ["hello", "more"]))
        self.assertEqual((s["cwd"], s["last_cwd"], s["cwds"]), ("D:\\proj", "D:\\elsewhere", ["D:\\proj", "D:\\elsewhere"]))
        self.assertEqual((s["branch"], s["version"], s["permission"]), ("feature", "0.150.0", "on-request"))
        self.assertEqual((s["n_user"], s["n_assistant"]), (2, 3))
        self.assertEqual(s["models"], [["gpt-5.6-luna", 2], ["gpt-5.5", 1]])
        self.assertEqual(s["last_ms"] - s["first_ms"], 9000)

    def test_a_fork_with_copied_history_keeps_its_own_facts(self):
        s = self.one([meta(cwd="D:\\fork", git={"branch": "mine"}, forked_from_id=SID2),
                      meta(SID2, cwd="D:\\parent", git={"branch": "theirs"}), user_event("copied"), user_event("own")])
        self.assertEqual((s["cwd"], s["cwds"], s["branch"], s["n_user"]), ("D:\\fork", ["D:\\fork"], "mine", 2))

    def test_a_model_that_never_answered_is_still_named(self):
        self.assertEqual(self.one([meta(), turn(), user_event("x")])["models"], [["gpt-5.5", 0]])

    def test_app_label_follows_the_source(self):
        for kw, label in (
            ({}, "Codex CLI"), ({"source": "exec", "originator": "codex_exec"}, "Codex exec"),
            ({"source": "vscode", "originator": "codex_vscode"}, "Codex VS Code"),
            ({"source": "vscode", "originator": "Codex Desktop"}, "Codex App"),
            ({"source": "vscode", "originator": "t3code_desktop"}, "T3 · Codex"),
            ({"source": {"custom": "x"}, "originator": "something"}, "Codex"),
        ):
            with self.subTest(label):
                self.assertEqual(self.one([meta(**kw), user_event(label)])["entrypoints"], [label])

    def test_tokens_are_deltas_and_a_repeated_total_counts_once(self):
        a, b = usage(1000, 400, 50, write=100), usage(1500, 1000, 70)
        both = usage(2500, 1400, 120, write=100)
        s = self.one([meta(), turn(), tokens(a, a), tokens(a, a), turn(model="gpt-5.6-luna"), tokens(both, b)])
        self.assertEqual(s["tok"], {"in": 1000, "cache_read": 1400, "cache_write": 100, "out": 120})
        self.assertEqual(s["tok_by_model"]["gpt-5.5"], {"in": 500, "cache_read": 400, "cache_write": 100, "out": 50})
        self.assertEqual(s["out_tokens"], 120)
        self.assertEqual((s["ctx_tokens"], s["ctx_window"]), (1570, 258400))
        self.assertEqual(s["ctx_kinds"], {"in": 500, "cache_read": 1000, "cache_write": 0, "out": 70})

    def test_only_totals_give_deltas_by_subtraction(self):
        s = self.one([meta(), turn(), tokens(usage(1000, 0, 50)), tokens(usage(1800, 600, 90))])
        self.assertEqual(s["tok"], {"in": 1200, "cache_read": 600, "cache_write": 0, "out": 90})

    def test_a_counter_that_starts_again_and_cache_above_input_give_no_negative_tokens(self):
        s = self.one([meta(), turn(), tokens(usage(1000, 0, 50)), tokens(usage(100, 300, 60))])
        self.assertEqual(s["tok"], {"in": 1000, "cache_read": 300, "cache_write": 0, "out": 60})
        s = self.one([meta(), turn(), tokens(usage(100, 300, 5), usage(100, 300, 5))])
        self.assertEqual(s["tok"], {"in": 0, "cache_read": 300, "cache_write": 0, "out": 5})

    def test_an_empty_last_usage_does_not_wipe_the_context(self):
        s = self.one([meta(), turn(), tokens(usage(1000, 0, 50), usage(1000, 0, 50)), tokens(usage(1001, 0, 50), usage(0, 0, 0))])
        self.assertEqual(s["ctx_tokens"], 1050)

    def test_long_messages_and_long_sessions_are_cut_for_the_index(self):
        s = self.one([meta(), *(user_event("x" * 5000) for _ in range(300))])
        self.assertEqual(({len(t) for t in s["texts"]}, s["n_user"]), ({codex.MAX_TEXT}, 300))
        self.assertLess(sum(map(len, s["texts"])), codex.MAX_TEXTS_TOTAL + codex.MAX_TEXT)

    def test_a_granular_approval_policy_is_named(self):
        s = self.one([meta(), turn(), turn(approval_policy={"granular": {"rules": True}}), user_event("x")])
        self.assertEqual(s["permission"], "granular")

    def test_odd_lines_cost_only_themselves(self):
        s = self.one([meta(), b"[1, 2]\n", b"{broken\n", b"\xff\xfe\n", rec("event_msg", "text"), rec("turn_context", {"cwd": 5, "model": []}),
                      rec("event_msg", {"type": "token_count", "info": None}),
                      rec("event_msg", {"type": "token_count", "info": {"last_token_usage": {"input_tokens": "x"}}}),
                      rec("event_msg", {"type": "user_message", "message": {"a": 1}}),
                      rec("response_item", {"type": "message", "role": "assistant", "content": [None, {"text": 7}]}),
                      rec("response_item", {"type": "function_call", "name": None, "arguments": 3}), user_event("good")])
        self.assertEqual((s["texts"], s["cwds"]), (["good"], ["D:\\proj"]))

    def test_name_given_in_codex_is_the_title_and_the_last_one_wins(self):
        with open(os.path.join(self.home, "session_index.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"id": SID1, "thread_name": "Old", "updated_at": "x"}) + "\n{torn\n")
            f.write(json.dumps({"id": SID1, "thread_name": "New", "updated_at": "y"}) + "\n")
        self.assertEqual(self.one([meta(), user_event("x")])["custom_title"], "New")


class Account(Base):
    def test_email_of_the_login_and_nothing_secret(self):
        write_auth(self.home)
        s = self.one([meta(creator_account_id="acc-1"), user_event("x")])
        self.assertEqual((s["email"], s["account_src"]), ("me@example.com", "auth.json"))
        self.assertNotIn("SECRET", json.dumps(s))
        with open(self.cache, encoding="utf-8") as f:
            cached = f.read()
        self.assertNotIn("SECRET", cached)
        self.assertNotIn("me@example.com", cached)

    def test_session_of_another_account_does_not_get_this_email(self):
        write_auth(self.home, account="acc-2")
        s = self.one([meta(creator_account_id="acc-1"), user_event("x")])
        self.assertEqual((s["email"], s["codex_account"]), (None, "acc-1"))

    def test_files_nested_too_deep_do_not_cost_the_list(self):
        for name in ("auth.json", "session_index.jsonl"):
            with open(os.path.join(self.home, name), "w") as f:
                f.write("[" * 200000)
        self.assertEqual((codex.login(self.home), codex.thread_names(self.home)), ((None, None), {}))

    def test_another_login_is_named_and_the_same_or_an_unknown_one_is_not(self):
        s = self.one([meta(creator_account_id="acc-1"), user_event("x")])
        self.assertIsNone(codex.other_login(s))  # nobody is signed in: nothing to compare with
        write_auth(self.home, account="acc-1")
        self.assertIsNone(codex.other_login(s))
        write_auth(self.home, email="new@example.com", account="acc-2")  # read at the moment of asking, not from the row
        self.assertEqual(codex.other_login(s), "new@example.com")
        self.assertIsNone(codex.other_login(dict(s, codex_account=None)))

    def test_no_login_or_an_unreadable_one_is_no_email(self):
        for body in (None, "{", "[]", '{"tokens": null, "OPENAI_API_KEY": "SECRET"}', '{"tokens": {"id_token": "a.b"}}'):
            with self.subTest(body):
                if body is not None:
                    with open(os.path.join(self.home, "auth.json"), "w") as f:
                        f.write(body)
                self.assertIsNone(self.one([meta(), user_event("x")])["email"])


class Transcript(Base):
    def items(self, records, **kw):
        return [(i["role"], i["text"]) for i in codex.read_transcript(write_rollout(self.home, records), **kw)["items"]]

    def test_messages_and_tool_calls_in_order(self):
        def item(**p):
            return rec("response_item", p)
        self.assertEqual(self.items([
            meta(), raw_user("<environment_context>\nx\n</environment_context>"), turn(), raw_user("fix it"), user_event("fix it"),
            item(type="reasoning", summary=[{"type": "summary_text", "text": "secret thoughts"}]),
            item(type="function_call", name="shell", arguments=json.dumps({"command": ["powershell.exe", "-Command", "git status"]})),
            item(type="function_call_output", call_id="1", output="tool output"),
            item(type="function_call", name="exec_command", arguments='{"cmd": "ls\\n-la"}'),
            item(type="function_call", name="spawn", arguments="not json"),
            item(type="custom_tool_call", name="apply_patch", input="*** Begin Patch\n*** Update File: a.py\n@@\n*** Add File: b.py\n+x"),
            item(type="local_shell_call", action={"type": "exec", "command": ["bash", "-lc", "make"]}),
            item(type="web_search_call", action={"type": "search", "query": "how"}),
            rec("event_msg", {"type": "agent_message", "message": "done"}), answer("done"),
        ]), [("user", "fix it"),
             ("tool", "shell: git status\nexec_command: ls -la\nspawn\napply_patch: a.py, b.py\nshell: make\nweb_search: how"),
             ("assistant", "done")])

    def test_paginated_history_names_the_person_in_completed_items(self):
        done = rec("event_msg", {"type": "item_completed", "item": {
            "type": "UserMessage", "id": "1", "content": [{"type": "text", "text": "look"}, {"type": "image", "image_url": "x"}]}})
        self.assertEqual(self.items([meta(history_mode="paginated"), raw_user("context in a form nobody knows"), raw_user("look"), done, answer("ok")]),
                         [("user", "look"), ("assistant", "ok")])

    def test_without_events_the_raw_messages_are_used_less_the_injected_ones(self):
        self.assertEqual(self.items([
            meta(), raw_user("# AGENTS.md instructions for D:\\p\n\n<INSTRUCTIONS>..."),
            raw_user("<environment_context>\nx\n</environment_context>"), raw_user("<b>bold</b>"), answer("ok"),
        ]), [("user", "<b>bold</b>"), ("assistant", "ok")])

    def test_context_added_by_the_ide_is_cut(self):
        self.assertEqual(self.items([meta(), user_event("# Context from my IDE setup:\n\n## Open tabs:\n- a.py\n\n## My request for Codex:\nrename it\n")]),
                         [("user", "rename it")])

    def test_a_message_that_only_mentions_the_ide_marker_is_kept_whole(self):
        for text in ("the header `## My request for Codex:` is cut, why?", "keep this\n## My request for Codex:\nand this"):
            self.assertEqual(self.items([meta(), user_event(text)]), [("user", text)])

    def test_compaction_summary_is_marked_and_an_empty_one_is_not_shown(self):
        self.assertEqual(self.items([meta(), user_event("a"), rec("compacted", {"message": "so far"}), rec("compacted", {"message": ""})]),
                         [("user", "a"), ("summary", "so far")])

    def test_a_forked_or_reverted_thread_shows_the_beginning_it_inherits(self):
        head = [meta(), user_event("beginning"), answer("kept")]
        base = write_rollout(self.home, head + [user_event("taken back")], mtime=1000)
        end = sum(len(json.dumps(r, ensure_ascii=False).encode()) + 1 for r in head)
        path = write_rollout(self.home, [
            meta(cwd="D:\\new", history_base={"thread_id": SID1, "end_ordinal_exclusive": 3, "end_byte_offset": end}),
            user_event("instead")], rid=RID, stamp="2026-12-01T11-00-00", mtime=2000)
        self.assertEqual([i["text"] for i in codex.read_transcript(path)["items"]], ["beginning", "kept", "instead"])
        s = self.load()[0][SID1]
        self.assertEqual((s["path"], s["first"], s["cwd"]), (path, "beginning", "D:\\new"))
        os.remove(base)  # the beginning is gone: what is left is still shown
        self.assertEqual([i["text"] for i in codex.read_transcript(path)["items"]], ["instead"])

    def base_and_fork(self, **kw):
        """A thread and a fork of it that names the thread's file as its beginning; the two paths."""
        records = [meta(), user_event("beginning")]
        base = write_rollout(self.home, records, **kw)
        fork = write_rollout(self.home, [meta(SID2, history_base={"thread_id": SID1, "end_byte_offset": os.path.getsize(base)}),
                                         user_event("own")], sid=SID2)
        return base, fork

    def test_a_beginning_that_was_busy_is_read_again_next_time(self):
        base, _ = self.base_and_fork()
        real = codex._open

        def busy(path):
            if path == base:
                raise PermissionError(path)
            return real(path)
        with mock.patch.object(codex, "_open", busy):
            self.assertEqual(self.load()[0][SID2]["texts"], ["own"])
        rows, _ = self.load()
        self.assertEqual(rows[SID2]["texts"], ["beginning", "own"])
        self.assertEqual(self.load()[1], 0)
        self.assertNotIn("lost", rows[SID2])  # a note for the cache, not a fact of the session

    def test_a_beginning_that_was_missing_is_read_when_it_is_back_and_costs_nothing_until_then(self):
        base, _ = self.base_and_fork(sub="archived_sessions")
        os.rename(base, base + ".away")
        self.assertEqual(self.load()[0][SID2]["texts"], ["own"])
        self.assertEqual(self.load()[1], 0)
        os.rename(base + ".away", base)
        self.assertEqual(self.load()[0][SID2]["texts"], ["beginning", "own"])

    @unittest.skipIf(sys.version_info < (3, 14), "zstd is in the standard library since 3.14")
    def test_a_compressed_beginning_is_read_and_a_damaged_one_costs_only_itself(self):
        from compression import zstd
        base, fork = self.base_and_fork()
        with open(base, "rb") as f:
            packed = zstd.compress(f.read())
        os.remove(base)
        for data, texts in ((packed, ["beginning", "own"]), (packed[:-6], ["own"]), (b"not zstd at all", ["own"])):
            with self.subTest(len(data)):
                with open(base + ".zst", "wb") as f:
                    f.write(data)
                if os.path.exists(self.cache):
                    os.remove(self.cache)
                self.assertEqual(self.load()[0][SID2]["texts"][-len(texts):], texts)
                self.assertEqual(codex.read_transcript(fork)["items"][-1]["text"], "own")

    def test_two_histories_that_point_at_each_other_end(self):
        a = write_rollout(self.home, [meta(history_base={"thread_id": SID2, "end_byte_offset": 10**6}), user_event("a")])
        write_rollout(self.home, [meta(SID2, history_base={"thread_id": SID1, "end_byte_offset": 10**6}), user_event("b")], sid=SID2)
        self.assertEqual([i["text"] for i in codex.read_transcript(a)["items"]], ["b", "a"])

    def test_a_history_that_points_at_itself_ends(self):
        self.assertEqual(self.items([meta(history_base={"thread_id": SID1, "end_byte_offset": 10**6}), user_event("x")]), [("user", "x")])

    def test_paging_search_hit_and_outline(self):
        path = write_rollout(self.home, [meta()] + [r for k in range(5) for r in (user_event(f"q{k}"), answer(f"a{k}"))])
        t = codex.read_transcript(path, limit=2)
        self.assertEqual((t["total"], t["start"], [i["text"] for i in t["items"]]), (10, 8, ["q4", "a4"]))
        self.assertEqual([o["text"] for o in t["outline"]], ["q0", "q1", "q2", "q3", "q4"])
        t = codex.read_transcript(path, limit=2, terms=["a1"])
        self.assertEqual((t["hit"], t["start"]), (3, 3))
        self.assertEqual(codex.read_transcript(path, before=2, limit=2)["items"][0]["text"], "q0")

    def test_search_needs_every_word_and_ignores_tool_calls(self):
        path = write_rollout(self.home, [meta(), user_event("find the needle"), answer("in a haystack"),
                                         rec("response_item", {"type": "function_call", "name": "shell", "arguments": '{"command": "hidden"}'})])
        rows = {SID1: {"path": path, "id": SID1}}
        self.assertEqual(codex.search_all(rows, ["needle", "haystack"]), {SID1: "You: find the needle"})
        self.assertEqual(codex.search_all(rows, ["haystack"]), {SID1: "Codex: in a haystack"})
        self.assertEqual(codex.search_all(rows, ["needle", "hidden"]), {})
        self.assertEqual(codex.search_all({SID1: {"path": path + "x", "id": SID1}}, ["needle"]), {})

    def test_search_goes_through_the_worker_processes_and_survives_a_broken_pool(self):
        path = write_rollout(self.home, [meta(), user_event("find the needle")])
        rows = {SID1: {"path": path, "id": SID1}, SID2: {"path": path + "x", "id": SID2}}

        class Pool:
            calls = 0

            def map(self, fn, *args, chunksize=1):
                Pool.calls += 1
                fn, args = pickle.loads(pickle.dumps((fn, args)))  # what goes to another process must survive this
                return map(fn, *args)
        self.assertEqual(codex.search_all(rows, ["needle"], Pool()), {SID1: "You: find the needle"})
        self.assertEqual(Pool.calls, 1)
        broken = mock.Mock(map=mock.Mock(side_effect=RuntimeError))
        self.assertEqual(codex.search_all(rows, ["needle"], broken), {SID1: "You: find the needle"})


if __name__ == "__main__":
    unittest.main()
