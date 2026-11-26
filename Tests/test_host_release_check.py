"""The release test (Host.release_check), run against the fake claude in real tmux: a release that does everything
Relay relies on passes, and one that fails at a step is reported at that step, with what didn't happen there."""
import glob
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.release_check import NAME, RECALL, STOP, CheckResult, ReleaseCheck, unread  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.transcripts import reply_blocks  # noqa: E402
from Host.usage_probe import SETTINGS as IDLE_SETTINGS  # noqa: E402

SHORT = 3.0  # the step limit for a check meant to fail partway


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class ReadingTests(unittest.TestCase):
    def test_a_reply_is_what_claude_wrote_after_the_prompt_until_something_else_was_asked(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "transcript.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "Remember this word: plum"}},
                 {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "Noted."}]}},
                 {"type": "assistant", "message": {"content": [{"type": "text", "text": "OK"}]}},
                 {"type": "user", "message": {"role": "user", "content": "What was the word?"}},
                 {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}},
                 {"type": "user", "message": {"content": [{"type": "tool_result", "content": "refused"}]}},
                 {"type": "user", "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}},
                 {"type": "assistant", "message": {"content": [{"type": "text", "text": "after the stop"}]}}]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        self.assertEqual([b["type"] for b in reply_blocks(str(path), "Remember this word: plum")], ["thinking", "text"])
        # A tool's result is part of the reply; the stop mark ends it.
        self.assertEqual([b["type"] for b in reply_blocks(str(path), "What was the word?")], ["tool_use"])
        self.assertEqual(reply_blocks(str(path), "Never asked"), [])

    def test_usage_reads_every_window_the_status_line_reported(self):
        weekly = {"usedPercentage": 42.0, "resetsAt": 1795773600.0}
        reported = {"fiveHour": None, "sevenDay": {"usedPercentage": 0.0, "resetsAt": None}}
        self.assertEqual(unread(reported, {"fiveHour": None, "sevenDay": weekly}), [])
        self.assertEqual(unread(reported, {"fiveHour": None, "sevenDay": dict(weekly, resetsAt=None)}), ["sevenDay"])
        self.assertEqual(unread(reported, None), ["sevenDay"])
        both = dict(reported, fiveHour={"usedPercentage": 3.0, "resetsAt": None})
        self.assertEqual(unread(both, {"fiveHour": None, "sevenDay": weekly}), ["fiveHour"])


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class ReleaseCheckTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        self.plans.add("a", "A")
        host_fakes.sign_in(self.cfg, "a")
        self.plans.refresh()
        # The release on trial is the fake. Relay's pinned claude isn't there at all, so a launch that took it
        # instead of the release would fail.
        self.release = self.cfg.claude_bin
        self.cfg.claude_bin = str(self.cfg.test_tmp / "pinned" / "claude")

    def second_plan(self, **auth):
        self.plans.add("b", "B")
        host_fakes.sign_in(self.cfg, "b", **auth)
        self.refresh("b")

    def refresh(self, plan_id: str) -> None:
        """Read the plan's sign-in as Relay does, through the fake: the pinned claude isn't there."""
        pinned, self.cfg.claude_bin = self.cfg.claude_bin, self.release
        try:
            self.plans.refresh(plan_id)
        finally:
            self.cfg.claude_bin = pinned

    def run_check(self, timeout: float = 10.0) -> CheckResult:
        check = ReleaseCheck(self.cfg, self.tmux, self.plans, timeout=timeout)
        check.settle = 0.2
        return check.run(self.release, "a")

    def check_windows(self) -> list:
        return [name for name in self.tmux.windows() if name.startswith("check-")]

    def transcripts(self) -> list:
        return glob.glob(str(self.cfg.shared_home / "projects" / "*" / "*.jsonl"))

    def test_a_good_build_passes_every_step(self):
        self.second_plan()
        self.assertEqual(self.run_check(), CheckResult(True, None, "The server, chat, move and usage steps passed."))
        check_root, settings = str(self.cfg.check_root), str(self.cfg.check_root / "release-check" / "settings.json")
        plan_a, plan_b = str(self.cfg.plan_dir("a")), str(self.cfg.plan_dir("b"))
        (server,) = host_fakes.calls(self.cfg, "rc-start")
        self.assertEqual(server["argv"], ["remote-control", "--spawn", "same-dir", "--permission-mode",
                                          "bypassPermissions", "--settings", settings,
                                          "--remote-control-session-name-prefix", NAME, "--no-create-session-in-dir"])
        self.assertEqual((server["cwd"], server["env"]["CLAUDE_CONFIG_DIR"]), (check_root, plan_a))
        chat, moved = host_fakes.calls(self.cfg, "session")
        sid = chat["session"]
        self.assertEqual(chat["argv"], ["--session-id", sid, "--remote-control", "--name", NAME, "--model", "haiku",
                                        "--permission-mode", "bypassPermissions", "--settings", settings])
        self.assertEqual(moved["argv"], ["--resume", sid] + chat["argv"][2:])
        self.assertEqual([(c["cwd"], c["env"]["CLAUDE_CONFIG_DIR"]) for c in (chat, moved)],
                         [(check_root, plan_a), (check_root, plan_b)])
        (idle,) = host_fakes.calls(self.cfg, "idle")
        self.assertEqual((idle["argv"], idle["cwd"], idle["env"]["CLAUDE_CONFIG_DIR"]),
                         (["--settings", IDLE_SETTINGS], check_root, plan_a))
        # A word to remember, a turn stopped once its reply had begun, then the word asked for after the move.
        remember, stop, recall = (c["text"] for c in host_fakes.calls(self.cfg, "prompt"))
        word = remember.split(": ")[1].split(".")[0]
        self.assertEqual((stop, recall), (STOP, RECALL))
        self.assertNotIn(word, recall)
        self.assertEqual([c["pid"] for c in host_fakes.calls(self.cfg, "escape")].count(chat["pid"]), 1)
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 1)
        # Never Relay's: the check's settings have no hooks, and nothing reached Relay's spool.
        written = json.loads(Path(settings).read_text())
        self.assertEqual(set(written), {"statusLine", "skipDangerousModePermissionPrompt", "autoContinueAtUsageLimit"})
        self.assertEqual(list(self.cfg.spool.iterdir()), [])
        # No chat of the check's stays in the resume lists, and no window of its stays open.
        self.assertEqual(self.transcripts(), [])
        self.assertEqual(self.check_windows(), [])

    def test_a_server_that_never_connects_fails_at_server(self):
        host_fakes.set_mode(self.cfg, rc_never_connects=True)
        started = time.monotonic()
        self.assertEqual(self.run_check(timeout=2.0),
                         CheckResult(False, "server", "The server didn't connect within 2 seconds."))
        self.assertLess(time.monotonic() - started, 10.0)  # its limit, then its stop
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)  # Ctrl-C, as Relay stops its servers
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])  # no step after it was tried

    def test_a_server_that_exits_is_quoted(self):
        host_fakes.set_mode(self.cfg, rc_served_by_app=["check"])
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "server", (
            "The server stopped before it served. Its screen ended: Error: This folder is already served by the "
            "Claude app on this device. Turn Remote Control off for it there first.")))

    def test_a_chat_without_usage_fails_at_chat(self):
        host_fakes.set_mode(self.cfg, no_statusline=True)
        self.assertEqual(self.run_check(timeout=SHORT),
                         CheckResult(False, "chat", "The chat's status line didn't report usage within 3 seconds."))

    def test_the_move_step_is_skipped_with_one_plan(self):
        self.assertEqual(self.run_check(), CheckResult(True, None, (
            "The server, chat and usage steps passed. The move wasn't tried: no other plan is signed in with room.")))
        self.assertEqual([c for c in host_fakes.calls(self.cfg, "session") if "--resume" in c["argv"]], [])

    def test_the_move_goes_only_to_a_plan_a_move_would_take(self):
        check = ReleaseCheck(self.cfg, self.tmux, self.plans)
        self.second_plan()
        self.assertEqual(check._other_plan("a")["id"], "b")
        self.plans.cool("b")  # a move to it failed a minute ago: a move by hand still takes it
        self.assertEqual(check._other_plan("a")["id"], "b")
        limited = {"fiveHour": {"usedPercentage": 100.0, "resetsAt": time.time() + 3600}, "sevenDay": None,
                   "observedAt": time.time()}
        for case, auth, usage in (("signed out", {"loggedIn": False}, None),
                                  ("expired", {"loginExpiresAt": "2026-01-01T00:00:00.000Z"}, None),
                                  ("limited", {}, limited)):
            with self.subTest(case):
                host_fakes.sign_in(self.cfg, "b", **auth)
                self.db.upsert("plans", {"id": "b", "usage": usage, "cooldown_until": None})
                self.refresh("b")
                self.assertEqual(self.plans.get("b")["auth"]["loggedIn"], case != "signed out")
                self.assertIsNone(check._other_plan("a"))

    def test_the_check_leaves_no_windows_behind(self):
        # A window a check that died left, its program still running.
        self.cfg.check_root.mkdir(parents=True, exist_ok=True)
        self.tmux.open("check-chat", ["/bin/sleep", "600"], self.cfg.check_root)
        left = self.tmux.pane_pid("check-chat")
        self.second_plan()
        self.assertTrue(self.run_check().passed)
        host_fakes.set_mode(self.cfg, no_statusline=True)
        self.assertEqual(self.run_check(timeout=SHORT).step, "chat")  # and one that fails partway
        self.assertEqual(self.check_windows(), [])
        started = [c["pid"] for c in host_fakes.calls(self.cfg) if c["kind"] in ("rc-start", "session", "idle")]
        self.assertEqual(len(started), 6)
        self.assertEqual([pid for pid in started + [left] if not gone(pid)], [])
        self.assertEqual(self.transcripts(), [])

    # What Relay reads of Claude Code 2.1.330, which a release could change

    def test_nothing_is_typed_into_a_chat_whose_prompt_box_never_shows(self):
        host_fakes.set_mode(self.cfg, no_prompt_box=True)
        result = self.run_check(timeout=SHORT)
        self.assertEqual((result.passed, result.step), (False, "chat"))
        self.assertTrue(result.detail.startswith("The chat didn't show Claude's prompt box within 3 seconds."))
        self.assertEqual(host_fakes.calls(self.cfg, "prompt"), [])

    def test_a_chat_counts_as_remote_only_once_its_transcript_says_it_is_active(self):
        host_fakes.set_mode(self.cfg, rc_said="Remote Control failed to connect")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat didn't record Remote Control as active within 3 seconds. Claude Code recorded: Remote Control "
            "failed to connect")))
        self.assertEqual(host_fakes.calls(self.cfg, "prompt"), [])

    def test_a_stop_mark_in_another_form_fails_at_chat(self):
        host_fakes.set_mode(self.cfg, stop_mark="[Turn stopped]")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Escape didn't leave Claude Code's stop mark in the transcript within 3 seconds.")))
        self.assertEqual(len(host_fakes.calls(self.cfg, "escape")), 1)  # once, after its reply began

    def test_a_turn_is_stopped_only_while_the_footer_says_it_runs(self):
        host_fakes.set_mode(self.cfg, quiet_footer=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Claude's footer didn't say the chat's second turn was under way, so it wasn't stopped.")))
        self.assertEqual(host_fakes.calls(self.cfg, "escape"), [])

    def test_a_resumed_chat_needs_its_own_remote_control_record(self):
        # The transcript it resumes already records Remote Control as active, from the chat before the move.
        self.second_plan()
        host_fakes.set_mode(self.cfg, rc_inactive_on_resume=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "move", (
            "The chat resumed under B didn't record Remote Control as active within 3 seconds.")))

    # The spec's steps

    def test_a_chat_that_forgets_what_it_was_told_fails_at_move(self):
        self.second_plan()
        projects = self.cfg.plan_dir("b") / "projects"
        projects.unlink()
        projects.mkdir()  # plan b keeps conversations of its own, so the resumed chat has nothing to go on
        result = self.run_check(timeout=SHORT)
        self.assertEqual((result.passed, result.step), (False, "move"))
        self.assertTrue(result.detail.startswith("The chat resumed under B didn't remember the word it was told."))
        self.assertEqual(glob.glob(str(projects / "*" / "*.jsonl")), [])  # its transcript there goes too

    def test_a_usage_panel_that_cant_refresh_fails_at_usage(self):
        host_fakes.set_mode(self.cfg, usage_stale=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "usage", (
            "/usage didn't show fresh numbers for the plan within 3 seconds.")))


if __name__ == "__main__":
    unittest.main()
