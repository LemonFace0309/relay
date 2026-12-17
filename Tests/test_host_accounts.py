"""A chat another account owns (Host.accounts): who owns a conversation, and who a plan is signed in as, read as Claude
Code keeps them; the copy Claude Code makes when it asks, answered as Relay answers it, against the fake claude in
real tmux with {"account_question": true}, as Claude Code 2.1.339 and later ask; and what Relay starts on it: a chat
whose account doesn't own it carries on in the copy (Sessions._launch), through a move too, and the release check's
move step makes the copy as a move does."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, accounts, overlay  # noqa: E402
from Host.accounts import (ASK_GRACE, ATTEMPTS, CopyFailed, account_of, copy_args, copy_needed,  # noqa: E402
                           make_copy, owner_of, transcript_in)
from Host.db import HostDB  # noqa: E402
from Host.folders import Folders  # noqa: E402
from Host.ingest import CONTINUE, Ingest  # noqa: E402
from Host.plans import Plans, claude_command  # noqa: E402
from Host.release_check import CheckResult, ReleaseCheck  # noqa: E402
from Host.servers import Servers  # noqa: E402
from Host.sessions import Sessions  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.transfer import Transfer  # noqa: E402

CHANGED = ("account-exit", "account-escape", "account-change-login")  # what Relay must never choose


def owner(account, org=None, **extra):
    return dict({"type": "session-owner", "accountUuid": account, "organizationUuid": org, "via": "login"}, **extra)


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = self.folder / "chat.jsonl"

    def write(self, *records):
        with open(self.path, "a") as stream:
            for record in records:
                stream.write((record if isinstance(record, str) else json.dumps(record)) + "\n")

    def test_a_conversations_owner_is_its_transcripts_last_owner_record(self):
        self.assertIsNone(owner_of(None))
        self.assertIsNone(owner_of(str(self.path)))  # no transcript yet
        asked = {"type": "user", "message": {"role": "user", "content": 'Read {"type": "session-owner"} for me'}}
        self.write(asked)
        self.assertIsNone(owner_of(str(self.path)))  # a conversation from before Claude Code kept its owner
        self.write(owner("acct-a", "org-a"), asked, owner("acct-b"), "not JSON", '{"type": "session-owner", "acc')
        self.assertEqual(owner_of(str(self.path)), ("acct-b", None))
        # Read from the end, a block at a time: one far back is found, across a block's edge.
        self.path.unlink()
        self.write(owner("acct-a", "org-a"))
        self.write(*[asked] * 9000)
        self.assertGreater(self.path.stat().st_size, 3 * 2 ** 18)
        self.assertEqual(owner_of(str(self.path)), ("acct-a", "org-a"))
        self.path.unlink()
        self.path.mkdir()  # one that can't be read says no owner
        self.assertIsNone(owner_of(str(self.path)))

    def test_a_plans_account_is_the_one_its_claude_json_names(self):
        config = self.folder / ".claude.json"
        self.assertIsNone(account_of(self.folder))
        for written in ("not JSON", "[]", json.dumps({"projects": {}}),
                        json.dumps({"oauthAccount": {"emailAddress": "x"}})):
            with self.subTest(written=written):
                config.write_text(written)
                self.assertIsNone(account_of(self.folder))
        config.write_text(json.dumps({"oauthAccount": {"accountUuid": "acct-a", "organizationUuid": "org-a",
                                                       "emailAddress": "a@example.com"}}))
        self.assertEqual(account_of(self.folder), ("acct-a", "org-a"))

    def test_a_copy_is_needed_only_where_the_plans_account_isnt_the_owner(self):
        self.write(owner("acct-a", "org-a"))
        config = self.folder / ".claude.json"
        account = lambda acct, org: config.write_text(json.dumps({"oauthAccount": {"accountUuid": acct,
                                                                                   "organizationUuid": org}}))
        account("acct-b", "org-b")
        self.assertIs(copy_needed(str(self.path), self.folder, moved=False), True)
        account("acct-a", "org-a")
        self.assertIs(copy_needed(str(self.path), self.folder, moved=True), False)
        account("acct-a", "org-z")  # the account in another organization
        self.assertIs(copy_needed(str(self.path), self.folder, moved=False), True)
        account("acct-a", None)  # an organization not said is no difference
        self.assertIs(copy_needed(str(self.path), self.folder, moved=True), False)
        config.unlink()  # the plan's account unread: a chat moved there likely needs one, not known to
        self.assertIsNone(copy_needed(str(self.path), self.folder, moved=True))
        self.assertIs(copy_needed(str(self.path), self.folder, moved=False), False)
        self.path.unlink()  # no owner recorded: Claude Code doesn't ask
        self.assertIs(copy_needed(str(self.path), self.folder, moved=True), False)

    def test_the_copys_program_runs_with_no_remote_control(self):
        args = copy_args("conversation", "copy")
        self.assertEqual(args[:5], ["--resume", "conversation", "--fork-session", "--session-id", "copy"])
        self.assertEqual(json.loads(args[args.index("--settings") + 1]), {"remoteControlAtStartup": False})
        self.assertNotIn("--remote-control", args)


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class CopyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan_id, label in (("a", "Plan A"), ("b", "Plan B")):
            self.plans.add(plan_id, label)
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}@example.com")
        self.project = self.cfg.test_tmp / "projects" / "gleam"
        self.project.mkdir(parents=True)
        host_fakes.set_mode(self.cfg, account_question=True)
        # A conversation plan a's account owns, as the fake records an owner: by the plan folder's name.
        self.chat = str(uuid.uuid4())
        self.original = host_fakes.transcript_of(self.cfg, self.chat, "a")
        with open(self.original, "a") as stream:
            stream.write(json.dumps({"type": "user", "message": {"role": "user", "content": "Remember plum"}}) + "\n")
            stream.write(json.dumps(owner("a")) + "\n")
        self.forks = []  # each fork's ID, as each program is started

    def make(self, limit=10.0, expected=True):
        plan_dir = self.cfg.plan_dir("b")

        def command(copy):
            self.forks.append(copy)
            return claude_command(self.cfg, plan_dir, copy_args(self.chat, copy))
        return make_copy(self.tmux, accounts.window(self.chat), command, plan_dir, self.project, limit, expected)

    def chose(self, *kinds):
        return [call["kind"] for call in host_fakes.calls(self.cfg) if call["kind"] in kinds]

    def test_claude_codes_question_is_answered_copy_then_continue(self):
        before = self.original.read_text()
        copy = self.make()
        self.assertEqual(self.forks, [copy])
        (copied,) = host_fakes.calls(self.cfg, "account-copied")
        self.assertEqual((copied["copy"], copied["original"]), (copy, self.chat))
        self.assertEqual(self.chose(*CHANGED, "account-input"), [])
        # The copy has the conversation, and plan b's account owns it; the original is as it was.
        path = transcript_in(self.cfg.plan_dir("b"), copy)
        self.assertIn("Remember plum", Path(path).read_text())
        self.assertEqual(owner_of(path)[0], "b")
        self.assertEqual(self.original.read_text(), before)
        # Its program has gone, and its window with it.
        self.assertIsNone(self.tmux.window(accounts.window(self.chat)))
        (program,) = host_fakes.calls(self.cfg, "session")
        self.assertFalse(host_fakes._runs(program["pid"]))
        self.assertNotIn("--remote-control", program["argv"])
        self.assertNotIn("RELAY_SESSION", program["env"])  # nothing of Relay's hears of it

    def test_copy_is_found_whichever_way_the_list_runs_and_without_a_second_question(self):
        for mode in ("copy_first", "no_confirm"):
            with self.subTest(mode=mode):
                host_fakes.set_mode(self.cfg, account_question=mode)
                copy = self.make()
                self.assertEqual(owner_of(transcript_in(self.cfg.plan_dir("b"), copy))[0], "b")
        self.assertEqual(len(host_fakes.calls(self.cfg, "account-copied")), 2)
        self.assertEqual(self.chose(*CHANGED), [])

    def test_nothing_is_copied_when_claude_code_doesnt_ask(self):
        host_fakes.set_mode(self.cfg, account_question="never")
        started = time.monotonic()
        self.assertIsNone(self.make(expected=False))  # the account wasn't known not to own it: it goes on as it is
        self.assertLess(time.monotonic() - started, ASK_GRACE + 5)
        self.assertEqual(len(self.forks), 1)
        self.assertEqual(host_fakes.calls(self.cfg, "account-copied"), [])
        # The fork its program made at its start, unasked, goes, and only it.
        self.assertIsNone(transcript_in(self.cfg.plan_dir("b"), self.forks[0]))
        self.assertTrue(self.original.exists())

    def test_a_question_that_waits_for_a_message_is_tried_again_and_then_fails(self):
        # Now and then 2.1.350 shows its box first and asks only once a message is sent, which Relay never does: when
        # the account is known not to own the chat, another program is started.
        host_fakes.set_mode(self.cfg, account_question="late_once")
        copy = self.make()
        self.assertEqual(len(self.forks), 2)
        self.assertEqual(self.forks[-1], copy)
        self.assertEqual(owner_of(transcript_in(self.cfg.plan_dir("b"), copy))[0], "b")
        self.assertIsNone(transcript_in(self.cfg.plan_dir("b"), self.forks[0]))
        host_fakes.set_mode(self.cfg, account_question="late")  # it never asks
        self.forks = []
        with self.assertRaises(CopyFailed) as raised:
            self.make(limit=30.0)
        self.assertEqual(str(raised.exception), f"Claude Code didn't ask about the account in {ATTEMPTS} tries, so it "
                                                "made no copy.")
        self.assertEqual(len(self.forks), ATTEMPTS)
        self.assertEqual([transcript_in(self.cfg.plan_dir("b"), fork) for fork in self.forks], [None] * ATTEMPTS)
        self.assertEqual(self.chose(*CHANGED), [])
        self.assertIsNone(self.tmux.window(accounts.window(self.chat)))

    def test_a_question_with_no_copy_fails_and_nothing_is_chosen(self):
        host_fakes.set_mode(self.cfg, account_question="no_copy")
        with self.assertRaises(CopyFailed) as raised:
            self.make()
        self.assertIn('asked "This session belongs to another account" with no Copy to choose', str(raised.exception))
        self.assertEqual(self.chose(*CHANGED), [])
        self.assertIsNone(self.tmux.window(accounts.window(self.chat)))

    def test_a_program_that_ends_or_never_gets_there_fails_within_its_limit(self):
        host_fakes.set_mode(self.cfg, session_exits="error: unknown option '--fork-session'")
        with self.assertRaises(CopyFailed) as raised:
            self.make()
        self.assertEqual(str(raised.exception), "Claude Code ended before it made the copy. Its screen ended: error: "
                                                "unknown option '--fork-session'")
        host_fakes.set_mode(self.cfg, no_prompt_box=True)  # nothing asked, and no box either
        started = time.monotonic()
        with self.assertRaises(CopyFailed) as raised:
            self.make(limit=2.0)
        self.assertLess(time.monotonic() - started, 2.0 + 12)  # its limit, then its stop
        self.assertTrue(str(raised.exception).startswith(
            "Claude Code didn't show Claude's prompt box or ask about the account within 2 seconds."))
        self.assertIsNone(self.tmux.window(accounts.window(self.chat)))

    def test_a_copy_window_a_host_left_is_cleared(self):
        self.tmux.ensure_server()
        self.tmux.open(accounts.window("left"), ["/bin/sleep", "60"], self.project)
        self.tmux.open("rc-gleam-0a1b2c", ["/bin/sleep", "60"], self.project)  # not a copy's: left alone
        self.assertEqual(accounts.clear(self.tmux), [])
        self.assertIsNone(self.tmux.window(accounts.window("left")))
        self.assertTrue(self.tmux.alive("rc-gleam-0a1b2c"))


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class CarryOverTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        overlay.write_rc_settings(self.cfg)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan_id, label in (("a", "Plan A"), ("b", "Plan B")):
            self.plans.add(plan_id, label)
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}@example.com")
        self.plans.refresh()
        self.ingest = Ingest(self.db, self.cfg)
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans, sync=self.ingest.poll)
        self.sessions.settle = 0.2
        self.transfer = Transfer(self.db, self.cfg, self.sessions, self.plans,
                                 servers=Servers(self.db, self.cfg, self.tmux, self.plans, Folders(self.db, self.cfg)),
                                 sync=self.ingest.poll)
        self.project = self.cfg.test_tmp / "projects" / "gleam"
        self.project.mkdir(parents=True)
        host_fakes.set_mode(self.cfg, account_question=True)

    def pump(self):
        self.ingest.poll()
        self.sessions.watch_remote()
        self.sessions.deliver()

    def wait(self, condition, message, timeout=20.0):
        def check():
            self.pump()
            return condition()
        return host_fakes.wait_until(check, timeout=timeout, interval=0.05, message=message)

    def chat_on_a(self, prompt=None):
        """A chat in a window of its own under plan a, whose account the fake records as its owner, once it's idle,
        and asked `prompt` there, as from Claude's apps."""
        sid = host_fakes.chat_window(self.sessions, self.project)
        self.wait(lambda: self.db.get("sessions", sid)["state"] == "idle", "the chat never started")
        if prompt:
            self.tmux.paste(sid, prompt)
            self.tmux.enter(sid)
            self.wait(lambda: self.db.get("sessions", sid)["state"] == "running", "its turn never began")
            self.wait(lambda: self.db.get("sessions", sid)["state"] == "idle", "its turn never ended")
        return sid

    def programs(self, sid, count=None):
        """The programs Relay started for the chat, the copy's among them, in order, waiting until there are `count`
        of them: a program the host has just started writes its line a moment later."""
        found = lambda: [call for call in host_fakes.calls(self.cfg, "session")
                         if call["session"] == sid or call["env"].get("RELAY_SESSION") == sid]
        if count is not None:
            host_fakes.wait_until(lambda: len(found()) >= count, message=f"{sid} had fewer than {count} programs")
        return found()

    def test_a_chat_started_under_an_account_that_doesnt_own_it_carries_on_in_a_copy(self):
        sid = self.chat_on_a("Remember plum")
        self.assertTrue(self.sessions.stop(sid))
        self.plans.set_current("b")
        self.sessions.resume(sid)
        row = self.db.get("sessions", sid)
        copy = Path(row["transcript"]).stem
        self.assertNotEqual(copy, sid)
        self.assertEqual(Path(row["transcript"]).parent, self.cfg.plan_dir("b") / "projects" / "fake-project")
        first, copied_by, started = self.programs(sid, 3)
        self.assertEqual(copied_by["argv"], copy_args(sid, copy))
        self.assertEqual(copied_by["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
        self.assertEqual(started["argv"][:2], ["--resume", copy])  # the chat itself starts on the copy
        self.assertEqual((started["env"]["RELAY_SESSION"], started["env"]["CLAUDE_CONFIG_DIR"]),
                         (sid, str(self.cfg.plan_dir("b"))))
        self.assertEqual([call["kind"] for call in host_fakes.calls(self.cfg) if call["kind"].startswith("account-")],
                         ["account-copied"])
        self.assertIsNone(self.tmux.window(accounts.window(sid)))
        # Nothing is asked of the chat itself: it's at Claude's prompt with Remote Control on, and remembers.
        self.wait(lambda: self.db.get("sessions", sid)["rc_pending"] is None, "Remote Control never came on")
        self.wait(lambda: self.db.get("sessions", sid)["state"] == "idle", "the chat never got to its prompt")
        self.tmux.paste(sid, "What was the word?")
        self.tmux.enter(sid)
        self.wait(lambda: "You said before: Remember plum" in Path(row["transcript"]).read_text(),
                  "the copy didn't remember the conversation")
        self.assertEqual(owner_of(row["transcript"])[0], "b")
        # Started again on the same plan, it's the account's own: no copy.
        self.assertTrue(self.sessions.stop(sid))
        self.sessions.resume(sid)
        self.assertEqual(self.db.get("sessions", sid)["transcript"], row["transcript"])
        self.assertEqual(self.programs(sid, 4)[-1]["argv"][:2], ["--resume", copy])
        self.assertEqual(len([c for c in self.programs(sid) if "--fork-session" in c["argv"]]), 1)

    def test_a_chat_whose_account_owns_it_on_the_other_plan_isnt_copied(self):
        for plan_id in ("a", "b"):  # one account signed in in both plans' folders
            host_fakes.own_account(self.cfg, plan_id, "acct-1")
        sid = self.chat_on_a()
        self.assertTrue(self.sessions.stop(sid))
        self.plans.set_current("b")
        self.sessions.resume(sid)
        self.assertEqual(self.programs(sid, 2)[-1]["argv"][:2], ["--resume", sid])
        self.assertEqual([c for c in self.programs(sid) if "--fork-session" in c["argv"]], [])

    def test_a_chat_claude_code_wont_copy_doesnt_start_and_says_why(self):
        sid = self.chat_on_a()
        self.assertTrue(self.sessions.stop(sid))
        host_fakes.set_mode(self.cfg, account_question="no_copy")
        self.plans.set_current("b")
        with self.assertRaises(HostError) as raised:
            self.sessions.resume(sid)
        self.assertEqual(str(raised.exception), (
            "Claude Code didn't copy it to Plan B's account: Claude Code asked \"This session belongs to another "
            "account\" with no Copy to choose. Its screen ended: enter to confirm · esc to exit"))
        self.assertFalse(self.tmux.alive(sid))
        self.assertIsNone(self.tmux.window(accounts.window(sid)))
        self.assertEqual(Path(self.db.get("sessions", sid)["transcript"]).stem, sid)
        self.assertEqual([call["kind"] for call in host_fakes.calls(self.cfg) if call["kind"] in CHANGED], [])

    def test_a_move_to_another_account_carries_each_chat_on_in_a_copy_and_its_cut_turn_with_it(self):
        host_fakes.set_mode(self.cfg, account_question=True, hold_turn=True)
        idle, busy = self.chat_on_a(), self.chat_on_a()
        self.tmux.paste(busy, "Fix the coupon bug")  # from Charles's phone
        self.tmux.enter(busy)
        self.wait(lambda: self.db.get("sessions", busy)["state"] == "running", "the busy chat never began its turn")
        result = self.transfer.run("b")
        self.assertEqual((result["phase"], sorted(result["moved"]), result["failed"]), ("done", sorted([idle, busy]),
                                                                                         []))
        for sid in (idle, busy):
            with self.subTest(sid=sid):
                transcript = self.db.get("sessions", sid)["transcript"]
                copy = Path(transcript).stem
                self.assertNotEqual(copy, sid)
                self.assertEqual(owner_of(transcript)[0], "b")
                self.assertEqual(self.programs(sid, 3)[-1]["argv"][:2], ["--resume", copy])
        # The turn the move cut off carries on in the copy, as in the chat it came from.
        self.wait(lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                           if c["env"].get("RELAY_SESSION") == busy][-1:] == [CONTINUE],
                  "the continue message never reached the copy")
        notice = [e["data"] for e in self.db.events_after(0, 100000) if e["type"] == "notice"][-1]
        self.assertEqual(notice, {"text": "Moved to Plan B", "level": "info"})

    def test_the_host_clears_a_copy_it_left_as_it_starts(self):
        self.tmux.ensure_server()
        self.tmux.open(accounts.window("left"), ["/bin/sleep", "60"], self.project)
        self.assertEqual(self.sessions.clear_copies(), [])
        self.assertIsNone(self.tmux.window(accounts.window("left")))


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class ReleaseCheckCopyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan_id, label in (("a", "A"), ("b", "B")):
            self.plans.add(plan_id, label)
            host_fakes.sign_in(self.cfg, plan_id)
        self.plans.refresh()
        self.release = self.cfg.claude_bin  # the release on trial is the fake; Relay's pinned claude isn't there
        self.cfg.claude_bin = str(self.cfg.test_tmp / "pinned" / "claude")

    def run_check(self, timeout=10.0, **mode):
        host_fakes.set_mode(self.cfg, end_on_term="other", **mode)
        check = ReleaseCheck(self.cfg, self.tmux, self.plans, timeout=timeout)
        check.settle = 0.2
        return check.run(self.release, "a")

    def left(self):
        """What the check left of its chats: transcripts, and the folders Claude Code keeps beside them."""
        return sorted(path.name for path in (self.cfg.shared_home / "projects").glob("*/*") if path.name != "memory")

    def test_a_release_that_asks_passes_once_the_chat_is_copied_and_moves_from_the_copy(self):
        self.assertEqual(self.run_check(account_question=True),
                         CheckResult(True, None, "The server, chat, move and usage steps passed."))
        chat = host_fakes.calls(self.cfg, "session")[0]["session"]
        (copied,) = host_fakes.calls(self.cfg, "account-copied")
        self.assertEqual(copied["original"], chat)
        fork, moved = [c for c in host_fakes.calls(self.cfg, "session") if "--resume" in c["argv"]]
        self.assertEqual(fork["argv"], copy_args(chat, copied["copy"]))
        self.assertEqual(moved["argv"][:2], ["--resume", copied["copy"]])
        self.assertEqual(moved["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
        self.assertEqual(self.left(), [])  # the copy goes with the chat, folders and all
        self.assertEqual([name for name in self.tmux.windows() if name.startswith("check-")], [])

    def test_a_release_that_doesnt_ask_passes_without_a_copy(self):
        self.assertTrue(self.run_check(account_question="never").passed)
        moved = [c for c in host_fakes.calls(self.cfg, "session") if "--resume" in c["argv"]][-1]
        self.assertEqual(moved["argv"][:2], ["--resume", host_fakes.calls(self.cfg, "session")[0]["session"]])
        self.assertEqual(self.left(), [])

    def test_a_release_whose_question_relay_cant_answer_fails_at_move(self):
        self.assertEqual(self.run_check(account_question="no_copy"), CheckResult(False, "move", (
            "Claude Code didn't copy the chat to B's account: Claude Code asked \"This session belongs to another "
            "account\" with no Copy to choose. Its screen ended: enter to confirm · esc to exit")))
        self.assertEqual([call["kind"] for call in host_fakes.calls(self.cfg) if call["kind"] in CHANGED], [])
        self.assertEqual(self.left(), [])

    def test_a_copy_window_that_wont_close_is_relays_own_trouble(self):
        stuck = accounts.Stuck("what ran in check-copy wouldn't stop")
        with mock.patch.object(accounts, "make_copy", side_effect=stuck):
            result = self.run_check(account_question=True)
        self.assertEqual(result, CheckResult(False, None, "Relay couldn't run the check, as a program it started "
                                                          "wouldn't stop."))


if __name__ == "__main__":
    unittest.main()
