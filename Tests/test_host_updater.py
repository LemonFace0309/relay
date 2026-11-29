"""Claude Code updates (Host.updater): Relay pins its own copy of Claude Code, tries each newer release with the release
test, pins one that passes and starts everything again on it once no turn is under way, keeps only what it may need on
disk, and says how each look went. Claude's release server and the release test are fakes here (Tests/host_fakes.py):
the test itself has its own suite, Tests/test_host_release_check.py."""
import contextlib
import http.client
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, daemon, processes, releases, transcripts  # noqa: E402
from Host.config import HostConfig  # noqa: E402
from Host.daemon import HostApp  # noqa: E402
from Host.db import HostDB, set_state  # noqa: E402
from Host.plans import Plans, claude_command  # noqa: E402
from Host.release_check import CheckResult  # noqa: E402
from Host.sessions import chat_args  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.updater import CHECK_SECONDS, RETRIES, RETRY_SECONDS, Updater  # noqa: E402

FAILED = CheckResult(False, "chat", "The chat didn't reply within 60 seconds.")
COULDNT = CheckResult(False, None, "Relay couldn't run the check, as its tmux server didn't answer.")
RELAUNCHED = {"id": "tr_test", "target": "a", "phase": "done", "moved": [], "failed": []}


def look(version, at, result, candidate=None, step=None, detail=None):
    """The claude object of GET /v1/state."""
    return {"version": version, "candidate": candidate, "checkedAt": at, "result": result, "step": step,
            "detail": detail}


class UpdaterTests(unittest.TestCase):
    """The updater alone, with plan a current and Claude Code 2.1.332 pinned at the host's first start."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.plans = Plans(self.db, self.cfg)
        self.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        self.plans.refresh()
        self.server = host_fakes.ReleaseServer(self.cfg, "2.1.340")
        self.check = host_fakes.FakeCheck()
        self.transfer = mock.Mock()
        self.transfer.relaunch.return_value = RELAUNCHED
        self.updater = Updater(self.db, self.cfg, self.plans, self.transfer, self.check, fetch=self.server)
        self.installed = host_fakes.install_claude(self.cfg, "2.1.332")  # what the mini's installer runs today
        self.cfg.claude_bin = str(self.installed)
        self.updater.adopt()

    def binary(self, version):
        return str(self.cfg.releases / version / "claude")

    def pinned(self):
        """The pinned binary, its version, and what every launch runs."""
        return self.db.setting("claude_bin"), self.db.setting("claude_version"), self.cfg.claude()

    def kept(self):
        return releases.kept(self.cfg.releases)

    def statuses(self):
        return [e["data"]["claude"] for e in self.db.events_after(0, 100000) if e["type"] == "claude.status"]

    def limit(self, plan_id):
        self.db.upsert("plans", {"id": plan_id, "usage": host_fakes.full_until(time.time() + 3600)})

    def test_the_first_start_pins_the_claude_in_use_in_relays_own_folder(self):
        # Copied out of the installer's folder, which deletes old versions, and checked by --version.
        self.assertEqual(self.pinned(), (self.binary("2.1.332"), "2.1.332", self.binary("2.1.332")))
        self.assertEqual(Path(self.binary("2.1.332")).read_bytes(), self.installed.read_bytes())
        self.assertEqual(self.installed.read_bytes(), host_fakes.release_build(self.cfg, "2.1.332"))  # left as it was
        self.assertFalse(self.updater.rollout_pending())  # what runs already is the same Claude Code
        self.assertEqual(self.statuses(), [look("2.1.332", None, None)])
        # The installer moving on changes nothing for Relay: the pin holds at the next start.
        self.cfg.claude_bin = str(host_fakes.install_claude(self.cfg, "2.1.336"))
        Updater(self.db, self.cfg, self.plans, self.transfer, self.check, fetch=self.server).adopt()
        self.assertEqual(self.pinned()[1:], ("2.1.332", self.binary("2.1.332")))
        self.assertEqual(len(self.statuses()), 1)
        # A pin whose file has gone is replaced by the Claude Code found then.
        shutil.rmtree(self.cfg.releases / "2.1.332")
        self.cfg.claude_bin = str(self.cfg.test_tmp / "installed" / "versions" / "2.1.336")
        with self.assertLogs("relay.host", "WARNING"):
            Updater(self.db, self.cfg, self.plans, self.transfer, self.check, fetch=self.server).adopt()
        self.assertEqual(self.pinned(), (self.binary("2.1.336"), "2.1.336", self.binary("2.1.336")))

    def test_a_failed_release_is_reported_and_not_pinned(self):
        self.check.results = [FAILED]
        now = time.time()
        status = self.updater.tick(now)
        self.assertEqual(status, look("2.1.332", now, "failed", "2.1.340", "chat",
                                      "The chat didn't reply within 60 seconds."))
        self.assertEqual(self.check.runs, [(self.binary("2.1.340"), "a")])  # under the current plan
        self.assertEqual(self.pinned(), (self.binary("2.1.332"), "2.1.332", self.binary("2.1.332")))
        self.assertFalse(self.updater.rollout_pending())
        self.assertEqual(self.kept(), ["2.1.332"])  # the release that failed doesn't stay on disk
        self.assertEqual(self.statuses()[-1], status)
        self.assertEqual(self.updater.status(), status)
        # It's tried again only once a newer release is out: its report stands meanwhile.
        self.assertIsNone(self.updater.tick(now + CHECK_SECONDS - 1))
        later = self.updater.tick(now + CHECK_SECONDS)
        self.assertEqual(later, dict(status, checkedAt=now + CHECK_SECONDS))
        self.assertEqual(len(self.check.runs), 1)
        self.server.latest = "2.1.341"
        self.assertEqual(self.updater.tick(now + 2 * CHECK_SECONDS)["result"], "passed")
        self.assertEqual(self.check.runs[-1], (self.binary("2.1.341"), "a"))

    def test_a_newer_release_that_passes_is_pinned(self):
        now = time.time()
        status = self.updater.tick(now)
        self.assertEqual(status, look("2.1.340", now, "passed", "2.1.340", detail=host_fakes.PASSED))
        self.assertEqual(self.pinned(), (self.binary("2.1.340"), "2.1.340", self.binary("2.1.340")))
        self.assertTrue(self.updater.rollout_pending())
        self.assertEqual(self.statuses()[-1], status)
        self.assertEqual(len(self.statuses()), 2)  # the pin and how the look went, in one event
        # The next look finds nothing newer.
        self.assertEqual(self.updater.tick(now + CHECK_SECONDS), look("2.1.340", now + CHECK_SECONDS, "current"))
        self.assertEqual(len(self.check.runs), 1)

    def test_no_check_while_the_current_plan_is_limited(self):
        self.limit("a")
        self.assertIsNone(self.updater.tick())
        with self.assertRaises(HostError) as refused:
            self.updater.check_now()
        self.assertEqual(str(refused.exception), "Plan A has no room for Relay's checks right now. Try again once it "
                                                 "has.")
        self.db.upsert("plans", {"id": "a", "usage": None})
        host_fakes.sign_in(self.cfg, "a", loggedIn=False)  # nor while it's signed out
        self.plans.refresh()
        self.assertIsNone(self.updater.tick())
        self.assertEqual((self.server.fetched, self.check.runs, self.updater.status()["checkedAt"]), ([], [], None))
        # Once it has room the check comes at the next look, without waiting six hours for it.
        host_fakes.sign_in(self.cfg, "a")
        self.plans.refresh()
        self.assertEqual(self.updater.tick()["result"], "passed")
        self.assertEqual(self.check.runs, [(self.binary("2.1.340"), "a")])

    def another_plan(self, plan_id="b", **auth):
        """Another plan, signed in as `auth` says, which the release test's move step would go to if it had room."""
        self.plans.add(plan_id, f"Plan {plan_id.upper()}")
        host_fakes.sign_in(self.cfg, plan_id, **auth)
        self.plans.refresh()

    def held_for_the_move(self, detail):
        """The look waits for a plan the move step can go to: it tries nothing, pins nothing, and says why."""
        now = time.time()
        self.assertEqual(self.updater.tick(now), look("2.1.332", now, "error", "2.1.340", detail=detail))
        self.assertEqual((self.check.runs, self.kept(), self.pinned()[1]), ([], ["2.1.332"], "2.1.332"))
        # By hand too: Charles is told the same, and nothing is pinned that skipped its move.
        self.assertEqual(self.updater.check_now(now)["detail"], detail)
        self.assertEqual((self.check.runs, self.pinned()[1]), ([], "2.1.332"))
        return now

    def test_another_plan_thats_limited_holds_the_check_until_its_limit_resets(self):
        # The move step can't run without a plan with room, which says nothing of the release: it waits.
        self.another_plan()
        self.limit("b")
        now = self.held_for_the_move("Relay tests each new Claude Code with a move to another plan, so it tests "
                                     "2.1.340 once Plan B's limit resets.")
        self.db.upsert("plans", {"id": "b", "usage": None})
        self.assertEqual(self.updater.tick(now + RETRY_SECONDS)["result"], "passed")
        self.assertEqual(self.check.runs, [(self.binary("2.1.340"), "a")])

    def test_another_plan_signed_out_or_past_its_sign_in_holds_the_check_until_charles_signs_in(self):
        for auth in ({"loggedIn": False}, {"loginExpiresAt": "2026-01-01T00:00:00.000Z"}):
            with self.subTest(auth=auth):
                self.setUp()
                self.another_plan(**auth)
                self.held_for_the_move("Relay tests each new Claude Code with a move to another plan. Sign in to "
                                       "Plan B again, and the next look tests 2.1.340.")

    def test_each_plan_without_room_is_named_with_what_to_do(self):
        self.another_plan("b")
        self.limit("b")
        self.another_plan("c")
        self.limit("c")
        self.another_plan("d", loggedIn=False)
        self.held_for_the_move("Relay tests each new Claude Code with a move to another plan, so it tests 2.1.340 "
                               "once Plan B's or Plan C's limit resets, or once you sign in to Plan D again.")

    def test_a_plan_that_loses_its_room_while_the_release_downloads_holds_the_check(self):
        # The download can take minutes, and the check's move step finds its plan only when the test starts.
        self.another_plan()
        fetch = self.server

        def fetch_while_b_runs_out(url, *args, **kwargs):
            if url.endswith(f"/{releases.PLATFORM}/claude"):
                self.limit("b")
            return fetch(url, *args, **kwargs)
        self.updater.fetch = fetch_while_b_runs_out
        now = time.time()
        self.assertEqual(self.updater.tick(now), look("2.1.332", now, "error", "2.1.340", detail=(
            "Relay tests each new Claude Code with a move to another plan, so it tests 2.1.340 once Plan B's limit "
            "resets.")))
        self.assertEqual((self.check.runs, self.pinned()[1]), ([], "2.1.332"))
        self.assertEqual(self.kept(), ["2.1.332", "2.1.340"])  # downloaded, and kept for the next try

    def test_a_single_plan_has_no_move_to_test_and_passes_without_it(self):
        self.assertEqual(self.updater.tick()["result"], "passed")
        self.assertEqual((self.check.runs, self.pinned()[1]), ([(self.binary("2.1.340"), "a")], "2.1.340"))

    def test_never_downgrades(self):
        now = time.time()
        for n, latest in enumerate(("2.1.330", "2.1.332")):
            self.server.latest = latest
            at = now + n * CHECK_SECONDS
            self.assertEqual(self.updater.tick(at), look("2.1.332", at, "current"))
        self.server.latest = "2.1.330"
        self.assertEqual(self.updater.check_now(now + 2 * CHECK_SECONDS)["result"], "current")  # nor by hand
        self.assertEqual(self.server.fetched, [f"{releases.BASE}/latest"] * 3)  # nothing downloaded
        self.assertEqual(self.check.runs, [])
        self.assertEqual(self.pinned()[1:], ("2.1.332", self.binary("2.1.332")))

    def test_use_switches_back_to_a_kept_version(self):
        now = time.time()
        self.updater.tick(now)  # 2.1.340 passes and is pinned
        self.updater.roll_out()
        self.assertEqual(self.pinned()[1], "2.1.340")
        self.updater.use("2.1.332")
        self.assertEqual(self.pinned(), (self.binary("2.1.332"), "2.1.332", self.binary("2.1.332")))
        self.assertTrue(self.updater.rollout_pending())  # the folders start again on it once no turn is under way
        self.assertEqual(self.kept(), ["2.1.332", "2.1.340"])  # the one it went back from stays, to go forward again
        self.assertEqual(self.statuses()[-1]["version"], "2.1.332")
        # The next look leaves it there: 2.1.340 has had its check, and isn't taken up again on its own.
        self.assertEqual(self.updater.tick(now + CHECK_SECONDS)["version"], "2.1.332")
        self.assertEqual(len(self.check.runs), 1)
        # A version Relay doesn't keep is refused, and nothing changes.
        for version in ("2.1.200", "../installed/versions/2.1.332"):
            with self.subTest(version=version), self.assertRaises(HostError) as refused:
                self.updater.use(version)
            self.assertEqual(str(refused.exception),
                             f"Relay doesn't keep Claude Code {version}. It keeps 2.1.332 and 2.1.340.")
        self.assertEqual(self.pinned()[1], "2.1.332")
        self.updater.use("2.1.340")  # and forward again
        self.assertEqual(self.pinned(), (self.binary("2.1.340"), "2.1.340", self.binary("2.1.340")))

    def test_a_release_charles_went_back_from_stays_held_whatever_the_looks_since_find(self):
        now = time.time()
        self.updater.tick(now)  # 2.1.340 passes and is pinned
        self.updater.roll_out()
        self.assertEqual(self.updater.tick(now + CHECK_SECONDS)["result"], "current")  # the next look finds no newer
        self.updater.use("2.1.332")  # Charles goes back by hand
        self.updater.roll_out()
        held = look("2.1.332", now + 2 * CHECK_SECONDS, "held", "2.1.340",
                    detail="You went back from it by hand, so Relay waits for a newer release.")
        self.assertEqual(self.updater.tick(now + 2 * CHECK_SECONDS), held)
        # A look that couldn't reach the release server between them doesn't undo it either.
        self.server.fails = {"/latest": HostError("Couldn't reach Claude's release server.")}
        self.assertEqual(self.updater.tick(now + 3 * CHECK_SECONDS)["result"], "error")
        self.server.fails = {}
        self.assertEqual(self.updater.tick(now + 3 * CHECK_SECONDS + RETRY_SECONDS)["result"], "held")
        self.assertEqual((len(self.check.runs), self.pinned()[1]), (1, "2.1.332"))
        self.assertFalse(self.updater.rollout_pending())
        # Going forward to it again by hand ends the hold, and a newer release is tried as any other.
        self.updater.use("2.1.340")
        self.server.latest = "2.1.341"
        self.assertEqual(self.updater.tick(now + 4 * CHECK_SECONDS + RETRY_SECONDS)["result"], "passed")
        self.assertEqual(len(self.check.runs), 2)

    def test_going_back_by_hand_says_so_at_once_and_going_forward_again_too(self):
        # The panel words the status: right after `claude use` back it says the release is held, not that it passed.
        now = time.time()
        self.assertEqual(self.updater.tick(now)["result"], "passed")
        self.updater.use("2.1.332")
        held = look("2.1.332", now, "held", "2.1.340",
                    detail="You went back from it by hand, so Relay waits for a newer release.")
        self.assertEqual((self.updater.status(), self.statuses()[-1]), (held, held))
        self.assertEqual(self.updater.due(), now + CHECK_SECONDS)  # when Relay last looked stays as it was
        # Forward again to the release the last look found: nothing newer is out.
        self.updater.use("2.1.340")
        self.assertEqual((self.updater.status(), self.statuses()[-1]), (look("2.1.340", now, "current"),) * 2)

    def test_a_failed_release_isnt_tried_again_after_a_look_that_couldnt_run(self):
        self.check.results = [FAILED]  # and a pass, if it were run again
        now = time.time()
        failed = self.updater.tick(now)
        self.server.fails = {"/latest": HostError("Couldn't reach Claude's release server.")}
        self.assertEqual(self.updater.tick(now + CHECK_SECONDS)["result"], "error")
        self.server.fails = {}
        self.assertEqual(self.updater.tick(now + CHECK_SECONDS + RETRY_SECONDS),
                         dict(failed, checkedAt=now + CHECK_SECONDS + RETRY_SECONDS))
        self.assertEqual(len(self.check.runs), 1)
        self.assertEqual(self.server.fetched.count(f"{releases.BASE}/2.1.340/{releases.PLATFORM}/claude"), 1)
        self.assertEqual(self.pinned()[1], "2.1.332")
        # By hand, it's tried again: Charles asked.
        self.assertEqual(self.updater.check_now()["result"], "passed")

    def test_only_the_current_and_previous_versions_stay_on_disk(self):
        now = time.time()
        for n, version in enumerate(("2.1.340", "2.1.341", "2.1.342")):
            self.server.latest = version
            self.assertEqual(self.updater.tick(now + n * CHECK_SECONDS)["version"], version)
        self.assertEqual(self.kept(), ["2.1.341", "2.1.342"])
        self.assertTrue(self.installed.exists())  # Claude Code's own install is never touched

    def test_a_version_a_program_still_runs_stays_on_disk(self):
        # A server starts each chat from its own file, so a version stays while anything runs it: a server that
        # wouldn't stop, say. Claude Code's installer keeps the same rule.
        now = time.time()
        self.updater.tick(now)  # 2.1.340, with 2.1.332 before it
        running = subprocess.Popen(["/bin/bash", "-c", 'exec -a "$0" /bin/sleep 60', self.binary("2.1.332")])
        self.addCleanup(lambda: (running.kill(), running.wait()))
        self.server.latest = "2.1.341"
        self.updater.tick(now + CHECK_SECONDS)
        self.assertEqual(self.kept(), ["2.1.332", "2.1.340", "2.1.341"])
        running.kill()
        running.wait()
        self.server.latest = "2.1.342"
        self.updater.tick(now + 2 * CHECK_SECONDS)
        self.assertEqual(self.kept(), ["2.1.341", "2.1.342"])

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_a_version_a_chat_window_still_runs_stays_on_disk(self):   # Ruling 35
        # A release starts only the servers again: a chat window runs on, on the Claude Code it started with, until
        # its next resume, so that version stays while the window runs.
        now = time.time()
        self.updater.tick(now)  # 2.1.340, with 2.1.332 before it
        old = Path(self.binary("2.1.332"))
        old.write_text('#!/bin/bash\nexec -a "$0" /bin/sleep 60\n')  # a native claude's arguments name its own file
        tmux = HostTmux(self.cfg)
        window = claude_command(self.cfg, self.cfg.plan_dir("a"), chat_args("chat-1", self.cfg.rc_settings),
                                extra_env={"RELAY_SESSION": "chat-1"}, binary=str(old))  # as Sessions._launch starts one
        pid = tmux.open("chat-1", window, self.cfg.test_tmp)
        host_fakes.wait_until(lambda: str(old) in processes.command(pid))
        for n, version in enumerate(("2.1.341", "2.1.342"), start=1):
            self.server.latest = version
            self.updater.tick(now + n * CHECK_SECONDS)
        self.assertEqual(self.kept(), ["2.1.332", "2.1.341", "2.1.342"])  # the window's, the one before, the pin
        self.assertTrue(tmux.stop("chat-1"))
        self.server.latest = "2.1.343"
        self.updater.tick(now + 3 * CHECK_SECONDS)
        self.assertEqual(self.kept(), ["2.1.342", "2.1.343"])

    def test_a_check_relay_couldnt_run_is_tried_again_sooner_but_not_forever(self):
        self.check.results = [COULDNT] * (RETRIES + 1)
        now = time.time()
        self.assertEqual(self.updater.tick(now), look("2.1.332", now, "error", "2.1.340", detail=COULDNT.detail))
        at = now
        for _ in range(RETRIES - 1):
            self.assertIsNone(self.updater.tick(at + RETRY_SECONDS - 1))
            at += RETRY_SECONDS
            self.assertEqual(self.updater.tick(at)["result"], "error")
        self.assertEqual(len(self.check.runs), RETRIES)
        # That's as often as it's tried: after that, it waits for the next look, six hours on.
        self.assertIsNone(self.updater.tick(at + RETRY_SECONDS))
        self.assertIsNone(self.updater.tick(at + CHECK_SECONDS - 1))
        self.assertEqual(self.updater.tick(at + CHECK_SECONDS)["result"], "error")
        self.assertEqual(len(self.check.runs), RETRIES + 1)
        # Downloaded once, kept for the tries, and nothing pinned until a check passes.
        self.assertEqual(self.server.fetched.count(f"{releases.BASE}/2.1.340/{releases.PLATFORM}/claude"), 1)
        self.assertEqual(self.pinned()[1], "2.1.332")
        status = self.updater.tick(at + 2 * CHECK_SECONDS)
        self.assertEqual((status["result"], status["version"]), ("passed", "2.1.340"))

    def test_anything_the_release_server_raises_is_a_check_that_couldnt_run_said_plainly(self):
        # The panel shows `detail` as it is: a HostError says what happened itself, anything else gets a plain
        # sentence, and the log keeps the error as it was.
        now = time.time()
        unreadable = "Claude's release server's answer was cut short or unreadable."
        reading = [(HostError("Couldn't reach Claude's release server."), "Couldn't reach Claude's release server."),
                   (http.client.IncompleteRead(b"2.1"), unreadable),
                   (ValueError("invalid literal for int() with base 10: 'x'"), unreadable)]
        for n, (error, said) in enumerate(reading):
            with self.subTest(error=error):
                self.server.fails = {"/latest": error}
                at = now + n * CHECK_SECONDS
                with self.assertLogs("relay.host", "WARNING") if said == unreadable else contextlib.nullcontext() as \
                        logged:
                    self.assertEqual(self.updater.tick(at), look("2.1.332", at, "error", detail=(
                        f"Relay couldn't look for a new Claude Code: {said}")))
                if logged:
                    self.assertIn(type(error).__name__, logged.output[0])
        # A download cut short, or one that doesn't match Claude's checksum, leaves nothing behind.
        self.server.fails = {"/claude": http.client.IncompleteRead(b"#!")}
        at = now + len(reading) * CHECK_SECONDS
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.updater.tick(at), look("2.1.332", at, "error", "2.1.340", detail=(
                f"Relay couldn't download Claude Code 2.1.340: {unreadable}")))
        self.assertIn("IncompleteRead(2 bytes read)", logged.output[0])
        self.assertEqual((self.check.runs, self.kept(), self.pinned()[1]), ([], ["2.1.332"], "2.1.332"))
        # A disk that won't take the download says so.
        self.server.fails = {}
        at += CHECK_SECONDS
        with mock.patch.object(releases.os, "replace", side_effect=OSError(28, "No space left on device")), \
                self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.updater.tick(at)["detail"],
                             "Relay couldn't download Claude Code 2.1.340: The mini's disk wouldn't take it.")
        self.assertIn("No space left on device", logged.output[0])
        # So does a fault in the check itself, which run() never meant to raise.
        at += CHECK_SECONDS
        with mock.patch.object(self.check, "run", side_effect=KeyError("plan")), \
                self.assertLogs("relay.host", "ERROR"):
            self.assertEqual(self.updater.tick(at)["detail"],
                             "Relay couldn't run the check. Relay Host's log says why.")
        # An error deleting old versions after a pass doesn't undo it: it's logged, and tried again with the next.
        at += CHECK_SECONDS
        with mock.patch.object(releases, "prune", side_effect=OSError(66, "Directory not empty")), \
                self.assertLogs("relay.host", "WARNING") as logged:
            status = self.updater.tick(at)
        self.assertEqual((status["result"], status["version"]), ("passed", "2.1.340"))
        self.assertIn("Directory not empty", logged.output[0])

    def test_a_check_by_hand_tries_the_latest_release_whatever_the_last_look_found(self):
        self.check.results = [CheckResult(False, "usage", "/usage didn't show the weekly window with a reset time.")]
        self.updater.tick()
        status = self.updater.check_now()  # as `python3 -m Host claude check` does, for the live check
        self.assertEqual((status["result"], status["version"], len(self.check.runs)), ("passed", "2.1.340", 2))
        # The release in use is tried as it is: nothing is downloaded, and nothing changes.
        self.updater.roll_out()
        fetched = len(self.server.fetched)
        status = self.updater.check_now()
        self.assertEqual((status["result"], status["candidate"], status["version"]), ("passed", "2.1.340", "2.1.340"))
        self.assertEqual(self.server.fetched[fetched:], [f"{releases.BASE}/latest"])
        self.assertEqual(self.check.runs[-1], (self.binary("2.1.340"), "a"))
        self.assertFalse(self.updater.rollout_pending())


class DaemonTests(unittest.TestCase):
    """The daemon's side: the pin from its start, its looks off its loop, and the restart that rolls a pin out, which
    a settings change shares (HostApp.settle_restarts)."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.app = HostApp(self.cfg)
        self.app.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        self.app.plans.refresh()
        self.server = host_fakes.ReleaseServer(self.cfg, "2.1.340")
        self.app.updater.fetch = self.server
        self.app.updater.check = host_fakes.FakeCheck()
        self.cfg.claude_bin = str(host_fakes.install_claude(self.cfg, "2.1.332"))
        self.app.updater.adopt()
        self.pinned = str(self.cfg.releases / "2.1.340" / "claude")

    def busy(self):
        """A chat of a folder's server, its turn under way."""
        self.app.db.upsert("sessions", {"id": "busy", "plan": "a", "state": "running", "remote": "server",
                                        "cwd": str(self.cfg.projects_root), "created": time.time(),
                                        "updated": time.time(), "last_activity": time.time()})

    def test_a_newer_release_that_passes_is_pinned_and_servers_relaunch(self):
        self.busy()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            self.assertEqual(self.app.updater.tick()["result"], "passed")
            self.assertEqual((self.app.db.setting("claude_bin"), self.app.db.setting("claude_version")),
                             (self.pinned, "2.1.340"))
            self.assertEqual(self.cfg.claude(), self.pinned)  # every launch from now on
            for _ in range(2):
                self.app.settle_restarts()
            relaunch.assert_not_called()  # a chat is mid-turn
            set_state(self.app.db, "busy", "idle")
            self.app.settle_restarts()
            # The servers, their chats carried, and the version, for the notice.
            relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")
            self.app.settle_restarts()
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")  # once: they run it now

    def test_a_release_waits_for_the_turns_under_way_however_long_they_take(self):   # Ruling 35
        # The release before keeps working meanwhile: nothing is cut for a new one, at a moment nobody chose.
        self.busy()
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            for later in (0, daemon.RESTART_WAIT, 24 * 3600):
                self.app.settle_restarts(now + later)
            relaunch.assert_not_called()
            set_state(self.app.db, "busy", "idle")
            self.app.settle_restarts(now + 24 * 3600 + 1)
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")

    def test_a_release_waits_for_background_work_that_ends_within_twelve_hours(self):   # G5, fix round 1
        # A chat at rest with a shell Claude started in the background: its server's restart would cut the shell.
        transcript = self.cfg.test_tmp / "building.jsonl"
        started = time.time() - 60
        self.app.db.upsert("sessions", {"id": "building", "plan": "a", "state": "idle", "remote": "server",
                                        "cwd": str(self.cfg.projects_root), "created": started, "updated": started,
                                        "last_activity": started, "last_start": started,
                                        "transcript": str(transcript)})
        host_fakes.run_in_background(transcript, "b8x2k4")
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            for later in (0, daemon.RESTART_WAIT, 12 * 3600 - 1):
                self.app.settle_restarts(now + later)
            relaunch.assert_not_called()
            host_fakes.background_done(transcript, "b8x2k4")
            self.app.settle_restarts(now + 12 * 3600 - 1)
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")

    def test_a_release_waits_for_agents_started_before_the_transcripts_last_4_mb(self):   # restart-background
        # The reel chat: 20 agents started, its transcript 14 MB long, and the restart counted only those named in
        # its last 4 MB. It waits for every agent its server's program still runs.
        transcript = self.cfg.test_tmp / "reels.jsonl"
        started = time.time() - 60
        self.app.db.upsert("sessions", {"id": "reels", "plan": "a", "state": "idle", "remote": "server",
                                        "cwd": str(self.cfg.projects_root), "created": started, "updated": started,
                                        "last_activity": started, "last_start": started,
                                        "transcript": str(transcript)})
        host_fakes.run_in_background(transcript, "a71a32e2b6", agent=True)
        host_fakes.ordinary_turns(transcript, transcripts.TRANSCRIPT_TAIL + 64 * 1024)
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                self.assertLogs("relay.host", "INFO") as logged:
            for later in (0, daemon.RESTART_WAIT, 12 * 3600 - 1):
                self.app.settle_restarts(now + later)
            relaunch.assert_not_called()
            host_fakes.background_done(transcript, "a71a32e2b6")
            self.app.settle_restarts(now + 12 * 3600 - 1)
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")
        self.assertIn("INFO:relay.host:Claude Code 2.1.340 waits to go out until no turn or background work is under "
                      "way in: reels", logged.output)

    def reels(self) -> Path:
        """A chat its folder's server runs, at rest, its program running an agent Claude started in the background:
        its transcript."""
        transcript = self.cfg.test_tmp / "reels.jsonl"
        started = time.time() - 60
        self.app.db.upsert("sessions", {"id": "reels", "plan": "a", "state": "idle", "remote": "server",
                                        "cwd": str(self.cfg.projects_root), "created": started, "updated": started,
                                        "last_activity": started, "last_start": started,
                                        "transcript": str(transcript)})
        host_fakes.run_in_background(transcript, "a71a32e2b6", agent=True)
        return transcript

    def test_a_turn_under_way_holds_a_release_past_its_wait_for_background_work(self):   # fix round 1, Ruling 35
        # A release never cuts a turn, however long background work elsewhere has held it too. Once the turn ends,
        # the background work alone has held it past its twelve hours, so it goes at once, cutting that work.
        self.reels()
        self.busy()
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                self.assertLogs("relay.host", "INFO"):
            for later in (0, 12 * 3600, 24 * 3600):
                self.app.settle_restarts(now + later)
            relaunch.assert_not_called()
            set_state(self.app.db, "busy", "idle")
            self.app.settle_restarts(now + 24 * 3600 + 1)
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")

    def test_a_release_going_out_over_background_work_says_so_once(self):   # fix round 1
        # Relay Host's log names the chats whose work it stops, and tried again after a relaunch that failed, it
        # doesn't say so again.
        self.reels()
        self.app.updater.tick()
        now = time.time()
        refused = HostError("A transfer is already running.", 409)
        with mock.patch.object(self.app.transfer, "relaunch", side_effect=[refused, RELAUNCHED]) as relaunch, \
                self.assertLogs("relay.host", "WARNING") as logged:
            for later in (0, 12 * 3600, 12 * 3600 + daemon.RESTART_RETRY):
                self.app.settle_restarts(now + later)
        self.assertEqual(relaunch.call_count, 2)
        self.assertEqual([line for line in logged.output if "goes out now" in line], [
            "WARNING:relay.host:Claude Code 2.1.340 waited 12 hours for the background work in reels, so it goes out "
            "now and stops it"])

    def test_a_settings_restart_still_waits_half_an_hour_at_most_for_background_work(self):   # fix round 1
        # Its own wait is unchanged by a release's twelve hours: RESTART_WAIT from when the servers first refused,
        # whatever runs, and the one relaunch takes the pinned release with it.
        self.reels()
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.servers, "refusing", return_value=["relay"]), \
                mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                self.assertLogs("relay.host", "WARNING"):
            self.app.settle_restarts(now)
            self.app.settle_restarts(now + daemon.RESTART_WAIT - 1)
            relaunch.assert_not_called()
            self.app.settle_restarts(now + daemon.RESTART_WAIT)
        relaunch.assert_called_once_with(reason="update", servers_only=False, version="2.1.340")

    def test_a_release_waits_only_for_the_servers_chats_and_says_once_which(self):   # G fix round, review Minor 3
        # A release restarts the servers alone (Ruling 35): a chat window's turn and background work run on, on the
        # release before, so they hold nothing up. Relay Host's log says once which chats it waits for.
        transcript = self.cfg.test_tmp / "watching.jsonl"
        started = time.time() - 60
        self.app.db.upsert("sessions", {"id": "watching", "plan": "a", "state": "running", "remote": "window",
                                        "cwd": str(self.cfg.projects_root), "created": started, "updated": started,
                                        "last_activity": started, "launched": started, "transcript": str(transcript)})
        host_fakes.begin_turn(transcript, "Watch the build")
        host_fakes.run_in_background(transcript, "b-watch")
        self.busy()
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                self.assertLogs("relay.host", "INFO") as logged:
            for later in (0, 60, 120):
                self.app.settle_restarts(now + later)
            relaunch.assert_not_called()
            set_state(self.app.db, "busy", "idle")
            self.app.settle_restarts(now + 180)
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")
        waits = [line for line in logged.output if "waits to go out" in line]
        self.assertEqual(waits, ["INFO:relay.host:Claude Code 2.1.340 waits to go out until no turn or background work "
                                 "is under way in: busy"])

    def test_a_settings_restart_waits_so_long_and_no_longer_and_takes_a_release_with_it(self):
        # Servers that refuse chats take no new ones meanwhile, so their restart still waits RESTART_WAIT at most, and
        # that one relaunch starts every server and chat window again, on the new release too.
        self.busy()
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.servers, "refusing", return_value=["relay"]), \
                mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                self.assertLogs("relay.host", "WARNING") as logged:
            self.app.settle_restarts(now)
            self.app.settle_restarts(now + daemon.RESTART_WAIT - 1)
            relaunch.assert_not_called()
            self.app.settle_restarts(now + daemon.RESTART_WAIT)
        relaunch.assert_called_once_with(reason="update", servers_only=False, version="2.1.340")
        self.assertTrue(any("still under way" in line for line in logged.output), logged.output)
        self.assertFalse(self.app.updater.rollout_pending())

    def test_a_settings_restart_that_comes_due_while_a_release_waits_gets_its_own_wait(self):   # re-review, Minor 2
        # The release waits for the turn however long. Servers that start refusing chats two hours in get the turn
        # RESTART_WAIT from when they first refused, not from when the release came due.
        self.busy()
        self.app.updater.tick()  # 2.1.340 pinned, waiting to go out
        now = time.time()
        refused = now + 2 * 3600
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            self.app.settle_restarts(now)
            self.app.settle_restarts(refused - 1)
            with mock.patch.object(self.app.servers, "refusing", return_value=["relay"]), \
                    self.assertLogs("relay.host", "WARNING") as logged:
                self.app.settle_restarts(refused)  # first seen now
                self.app.settle_restarts(refused + daemon.RESTART_WAIT - 1)
                relaunch.assert_not_called()
                self.app.settle_restarts(refused + daemon.RESTART_WAIT)
        relaunch.assert_called_once_with(reason="update", servers_only=False, version="2.1.340")
        self.assertTrue(any("still under way after 30 minutes" in line for line in logged.output), logged.output)

    def test_a_relaunch_for_a_release_that_couldnt_start_is_tried_again(self):
        self.app.updater.tick()
        now = time.time()
        refused = HostError("A transfer is already running.", 409)
        with mock.patch.object(self.app.transfer, "relaunch", side_effect=[refused, RELAUNCHED]) as relaunch, \
                self.assertLogs("relay.host", "WARNING"):
            self.app.settle_restarts(now)
            self.assertTrue(self.app.updater.rollout_pending())
            self.app.settle_restarts(now + 1)  # not before the retry is due
            self.assertEqual(relaunch.call_count, 1)
            self.app.settle_restarts(now + daemon.RESTART_RETRY)
        self.assertEqual(relaunch.call_count, 2)
        self.assertFalse(self.app.updater.rollout_pending())

    def test_a_settings_restart_and_a_release_share_one_relaunch(self):
        self.app.updater.tick()
        with mock.patch.object(self.app.servers, "refusing", return_value=["relay"]), \
                mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                self.assertLogs("relay.host", "WARNING"):
            self.app.settle_restarts()
        # The release's reason, and every chat window too, as the settings need: one relaunch serves both.
        relaunch.assert_called_once_with(reason="update", servers_only=False, version="2.1.340")
        self.assertFalse(self.app.updater.rollout_pending())

    def test_a_release_that_cant_go_out_doesnt_hold_up_a_settings_restart(self):
        # The pinned file has gone, so nothing starts again on it: the usage windows stay as they are, and the
        # servers that refuse chats still start again for their settings, in the same round.
        self.app.updater.tick()
        os.unlink(self.pinned)
        with mock.patch.object(self.app.servers, "refusing", return_value=["relay"]), \
                mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                mock.patch.object(self.app.usage, "close_windows") as close_windows, \
                self.assertLogs("relay.host", "WARNING"):
            self.app.settle_restarts()
        relaunch.assert_called_once_with(reason="settings")
        close_windows.assert_not_called()
        self.assertFalse(self.app.updater.rollout_pending())

    def test_a_new_settings_file_at_the_hosts_start_and_a_release_share_one_relaunch(self):
        # The host starts again, after a deploy that changed rc-settings.json, before a pin had gone out.
        self.app.updater.tick()
        restarted = HostApp(self.cfg)
        with mock.patch.object(restarted.servers, "running", return_value=["rc-relay"]), \
                mock.patch.object(restarted.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            restarted.keep_settings()
            restarted.settle_restarts()
        relaunch.assert_called_once_with(reason="update", servers_only=False, version="2.1.340")
        self.assertFalse(restarted.updater.rollout_pending())

    def plan_b(self):
        self.app.plans.add("b", "Plan B")
        host_fakes.sign_in(self.cfg, "b")
        self.app.plans.refresh()

    def test_a_move_by_hand_during_the_wait_rolls_the_release_out_itself(self):
        # Each relaunch is a gap in which the mini's own Claude app can take a folder: a move started everything on
        # the new release already, so no relaunch follows it.
        self.plan_b()
        self.app.updater.tick()  # 2.1.340 is pinned, and waits to go out
        self.assertEqual(self.app.transfer.run("b")["phase"], "done")  # Charles moves everything meanwhile
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch, \
                mock.patch.object(self.app.usage, "close_windows") as close_windows:
            self.app.settle_restarts()
        relaunch.assert_not_called()
        close_windows.assert_called_once_with()  # a move doesn't start the idle /usage claudes again
        self.assertFalse(self.app.updater.rollout_pending())

    def test_a_move_rolls_a_release_out_whatever_it_left_as_it_was(self):   # Ruling 35
        # A chat already on the plan the move goes to stays as it is, on the release before, as a chat window does
        # until its next resume: the move started the servers on the new one, which is all a release's restart does.
        self.plan_b()
        self.app.updater.tick()
        self.app.db.upsert("sessions", {"id": "on-b", "plan": "b", "state": "idle", "remote": "server",
                                        "cwd": str(self.cfg.projects_root), "created": time.time(),
                                        "updated": time.time(), "last_activity": time.time() - 2 * 86400})
        self.assertEqual(self.app.transfer.run("b")["phase"], "done")
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            self.app.settle_restarts()
        relaunch.assert_not_called()
        self.assertFalse(self.app.updater.rollout_pending())

    def test_only_a_move_that_started_the_servers_on_the_new_release_rolls_it_out(self):
        self.plan_b()
        self.assertEqual(self.app.transfer.run("b")["phase"], "done")  # before the pin: it ran the release before
        self.app.updater.tick()
        now = time.time()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            self.app.settle_restarts(now)
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.340")
        # A command pins a newer one, and a move runs in the daemon before it has taken the pin up: on the old one.
        cfg = HostConfig(self.cfg.root, socket=self.cfg.socket, claude_bin=self.cfg.claude_bin,
                         projects_root=self.cfg.projects_root, launch_agents=self.cfg.launch_agents)
        db = HostDB(cfg.db_path)
        self.server.latest = "2.1.341"
        command = Updater(db, cfg, Plans(db, cfg), mock.Mock(), host_fakes.FakeCheck(), fetch=self.server)
        self.assertEqual(command.check_now()["version"], "2.1.341")
        self.assertEqual(self.app.transfer.run("a")["phase"], "done")
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            self.app.settle_restarts(now + daemon.RESTART_RETRY)  # the restarts' spacing, from the first
        relaunch.assert_called_once_with(reason="update", servers_only=True, version="2.1.341")

    def command(self):
        """A command's app, as cli._app builds it, with a config of its own, Claude's release server and a fake test."""
        cfg = HostConfig(self.cfg.root, socket=self.cfg.socket, claude_bin=self.cfg.claude_bin,
                         projects_root=self.cfg.projects_root, launch_agents=self.cfg.launch_agents)
        command = HostApp(cfg, command=True)
        command.updater.fetch = self.server
        command.updater.check = host_fakes.FakeCheck()
        return command

    def test_a_pin_a_command_made_and_a_commands_move_rolled_out_reaches_the_daemon(self):
        # `claude check`, then `transfer b`, both from a terminal, before the daemon's next look at its restarts.
        self.plan_b()
        command = self.command()
        self.assertEqual(command.updater.check_now()["version"], "2.1.340")
        self.assertEqual(command.transfer.run("b")["phase"], "done")
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED) as relaunch:
            self.app.settle_restarts()
        relaunch.assert_not_called()  # the move started everything on it
        self.assertEqual(self.cfg.claude(), self.pinned)  # and the daemon launches it from now on

    def test_a_pin_from_the_command_line_reaches_the_daemon_before_its_relaunch(self):
        # `python3 -m Host claude check` runs in a process of its own, with a config of its own.
        cfg = HostConfig(self.cfg.root, socket=self.cfg.socket, claude_bin=self.cfg.claude_bin,
                         projects_root=self.cfg.projects_root, launch_agents=self.cfg.launch_agents)
        db = HostDB(cfg.db_path)
        command = Updater(db, cfg, Plans(db, cfg), mock.Mock(), host_fakes.FakeCheck(), fetch=self.server)
        self.assertEqual(command.check_now()["version"], "2.1.340")
        self.assertNotEqual(self.cfg.claude(), self.pinned)
        ran = []
        with mock.patch.object(self.app.transfer, "relaunch",
                               side_effect=lambda **kwargs: (ran.append(self.cfg.claude()), RELAUNCHED)[1]):
            self.app.settle_restarts()
        self.assertEqual(ran, [self.pinned])
        self.assertEqual(self.cfg.claude(), self.pinned)

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_a_release_starts_the_usage_windows_again(self):
        # Each plan's idle claude for /usage outlives any relaunch: it's closed, and the next reading starts it on
        # the new release.
        self.app.tmux.ensure_server()
        self.app.tmux.open("usage-a", ["/bin/sleep", "60"], self.cfg.host)
        self.app.updater.tick()
        with mock.patch.object(self.app.transfer, "relaunch", return_value=RELAUNCHED):
            self.app.settle_restarts()
        self.assertIsNone(self.app.tmux.window("usage-a"))

    def test_the_pinned_claude_is_every_launchs_from_the_host_start(self):
        pinned = self.cfg.claude()
        self.cfg.claude_bin = "/opt/elsewhere/claude"  # as RELAY_CLAUDE_BIN names it, in a command or the agent
        HostApp(self.cfg)
        self.assertEqual(self.cfg.claude(), pinned)
        # A pin whose file has gone isn't used: the host's start pins what it finds then (adopt).
        os.unlink(pinned)
        self.cfg.claude_bin = "/opt/elsewhere/claude"
        HostApp(self.cfg)
        self.assertEqual(self.cfg.claude(), "/opt/elsewhere/claude")

    def test_the_daemon_looks_for_releases_off_its_loop(self):
        looking, done = threading.Event(), threading.Event()

        def slow_look(now=None):
            looking.set()
            done.wait(10)
        self.app._last.update(check=float("inf"), usage=float("inf"), update=float("-inf"))
        with mock.patch.object(self.app.updater, "tick", side_effect=slow_look) as tick:
            began = time.monotonic()
            self.app.tick()
            self.assertLess(time.monotonic() - began, 1.0)
            self.assertTrue(looking.wait(5))
            self.app._last["update"] = float("-inf")
            self.app.tick()  # the look still runs: no second one starts
            done.set()
            self.app._updating.join(5)
            self.app.tick()  # nor is it asked again before UPDATE_SECONDS
        self.assertEqual(tick.call_count, 1)

    def test_the_daemon_reads_the_sign_ins_once_its_api_is_up(self):   # /simplify D9
        began = []
        startup = lambda refresh=True: began.append(("startup", refresh))
        with mock.patch.object(self.app, "startup", side_effect=startup), mock.patch.object(self.app, "clear_checks"), \
                mock.patch.object(self.app, "start_api", side_effect=lambda: began.append("api")), \
                mock.patch.object(self.app.plans, "refresh", side_effect=lambda: began.append("sign-ins")), \
                mock.patch.object(self.app, "loop", side_effect=lambda: began.append("loop")):
            self.app.serve_forever()
        self.assertEqual(began, [("startup", False), "api", "sign-ins", "loop"])

    def test_the_daemon_ends_what_a_check_left_off_its_loop_when_it_starts(self):
        clearing, done = threading.Event(), threading.Event()

        def slow_clear():
            clearing.set()
            done.wait(10)
            return True
        with mock.patch.object(self.app.check, "clear", side_effect=slow_clear) as clear:
            began = time.monotonic()
            self.app.clear_checks()
            self.assertLess(time.monotonic() - began, 1.0)
            self.assertTrue(clearing.wait(5))
            done.set()
        clear.assert_called_once_with()
        with mock.patch.object(self.app, "startup"), mock.patch.object(self.app, "start_api"), \
                mock.patch.object(self.app, "loop"), mock.patch.object(self.app, "clear_checks") as clears:
            self.app.serve_forever()
        clears.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
