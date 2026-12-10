import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import overlay, processes, servers  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Contracts.tmux_session import Tmux, TmuxError  # noqa: E402
from Host.folders import Folders, window_name  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.servers import BLOCKED_RETRY, RESTART_BACKOFF, STOP_GRACE, Servers  # noqa: E402
from Host.sessions import ENDED_WAIT, Sessions  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402


def process_exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# The host names its Mac in what it says (Host.access.where): here it's "the mini", whatever Mac runs the tests.
_NAMED = mock.patch("Host.access.machine", return_value={"name": "the mini", "model": "Mac mini"})


# What a folder says while the registration of its last server, ended unseen, runs out (Servers._exited): not an error.
WAITING = "Waiting for the old Remote Control registration to expire (about 3 minutes)."
# What Claude Code 2.1.332 prints, and exits 69, when Claude's service still holds that registration.
REFUSED = ("Error: This folder is already served by a terminal `claude remote-control` on this device. Stop it "
           "first.\nPane is dead (status 69, Sat Nov 28 22:11:05 2026)")


def setUpModule():
    _NAMED.start()


def tearDownModule():
    _NAMED.stop()


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")

class ServersTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        overlay.write_rc_settings(self.cfg)
        self.tmux = HostTmux(self.cfg)
        self.tmux.ensure_server()
        self.plans = Plans(self.db, self.cfg, self.tmux)
        self.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        self.plans.refresh()
        self.folders = Folders(self.db, self.cfg)
        self.path = self.cfg.test_tmp / "projects" / "pathlete"
        self.path.mkdir(parents=True)
        self.folders.add(str(self.path))
        self.servers = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)

    def wait(self, condition, timeout=15.0):
        def check():
            self.servers.check()
            return condition()
        return host_fakes.wait_until(check, timeout=timeout)

    def row(self, name):
        return next(r for r in self.servers.states() if r["name"] == name)

    def state(self, name):
        return self.row(name)["state"]

    def detail(self, name):
        return self.row(name)["detail"]

    def window(self, name):
        return self.servers.window(self.folders.get(name))

    def events(self):
        return [e for e in self.db.events_after(0, 100000) if e["type"] == "folder.state"]

    def test_a_server_serves_its_folder_after_enabling_remote_control_once(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(self.servers.states()[0]["url"], "https://claude.ai/code?environment=env_fakepathlete")
        (call,) = host_fakes.calls(self.cfg, "rc-server")
        self.assertEqual(call["argv"][:2], ["remote-control", "--spawn"])
        self.assertIn("--no-create-session-in-dir", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--permission-mode") + 1], "bypassPermissions")
        self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        self.assertEqual(call["cwd"], str(self.path))
        self.assertEqual(self.window("pathlete"), window_name("pathlete", str(self.path)))
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), 1)

    def test_claudes_service_is_reached_once_a_server_serves_or_is_turned_away(self):   # E5 (hunt 2A §6)
        self.assertEqual(self.servers.reached(), 0.0)  # no server looked after: nothing can say otherwise
        host_fakes.set_mode(self.cfg, rc_never_connects=True)  # no network: the server never gets an answer
        self.servers.start_all("a")
        for _ in range(10):
            self.servers.check()
            time.sleep(0.05)
        self.assertEqual((self.state("pathlete"), self.servers.reached()), ("starting", None))
        self.servers.stop_all()
        host_fakes.set_mode(self.cfg)  # the network is back
        before = time.time()
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertGreaterEqual(self.servers.reached(), before)
        # Turned away because the Claude app serves the folder: the service answered all the same.
        self.servers.stop_all()
        host_fakes.set_mode(self.cfg, rc_served_by_app=["pathlete"])
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "blocked")
        self.assertIsNotNone(self.servers.reached())

    def test_a_server_that_has_connected_a_chat_is_serving_too(self):
        host_fakes.set_mode(self.cfg, rc_connected=True)
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(self.row("pathlete")["url"], "https://claude.ai/code?environment=env_fakepathlete")

    def test_argv_is_the_server_command_for_the_folder(self):
        folder = self.folders.get("pathlete")
        argv = self.servers.argv(folder, "a")
        self.assertEqual(argv[argv.index("remote-control"):],
                         ["remote-control", "--spawn", "same-dir", "--permission-mode", "bypassPermissions",
                          "--settings", str(self.cfg.rc_settings), "--remote-control-session-name-prefix",
                          "pathlete", "--no-create-session-in-dir"])
        self.assertIn(f"CLAUDE_CONFIG_DIR={self.cfg.plan_dir('a')}", argv)

    def test_state_changes_are_emitted_as_events(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        folders = [e["data"]["folder"] for e in self.events()]
        self.assertEqual([f["state"] for f in folders], ["starting", "serving"])
        self.assertEqual(folders[-1]["url"], "https://claude.ai/code?environment=env_fakepathlete")

    def test_a_folder_the_claude_app_serves_is_blocked_and_retried_slowly(self):
        host_fakes.set_mode(self.cfg, rc_served_by_app=["pathlete"])
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "blocked")
        # The mini's own Claude app, not the one on the MacBook or the phone, and what happens once it lets go.
        self.assertEqual(self.detail("pathlete"), "The Claude app on the mini serves pathlete. Turn Remote Control off "
                                                  "for it there, and Relay serves it again within 5 minutes.")
        starts = len(host_fakes.calls(self.cfg, "rc-start"))
        self.servers.check(now=time.time() + 60)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts)
        host_fakes.set_mode(self.cfg)
        self.servers.check(now=time.time() + BLOCKED_RETRY + 1)
        self.wait(lambda: self.state("pathlete") == "serving")

    def test_a_server_that_exits_comes_back_with_backoff(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        (call,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(call["pid"], signal.SIGKILL)
        host_fakes.wait_until(lambda: self.tmux.pane_dead(self.window("pathlete")))
        now = time.time()
        self.servers.check(now=now)
        self.assertEqual(self.state("pathlete"), "error")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), 1)
        self.servers.check(now=now + RESTART_BACKOFF[0] / 2)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), 1)
        self.servers.check(now=now + RESTART_BACKOFF[0] + 0.1)
        self.assertEqual(self.state("pathlete"), "starting")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), 2)

    def test_a_tmux_server_that_went_away_is_started_again_with_the_servers(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()  # it crashed, or was killed
        self.servers.check(now=time.time() + RESTART_BACKOFF[0] + 0.1)
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")), ("starting", ""))
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), 2)

    def test_a_server_started_again_reads_only_its_own_screen(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")  # its first run asked to enable Remote Control
        os.kill(host_fakes.calls(self.cfg, "rc-server")[-1]["pid"], signal.SIGKILL)
        host_fakes.wait_until(lambda: self.tmux.pane_dead(self.window("pathlete")))
        now = time.time()
        self.servers.check(now=now)
        host_fakes.set_mode(self.cfg, rc_ready_after=3.0)  # the next run takes a while to connect
        self.servers.check(now=now + RESTART_BACKOFF[0] + 0.1)
        host_fakes.wait_until(lambda: len(host_fakes.calls(self.cfg, "rc-server")) == 2)
        # Nothing of the last run is left in the window: not its question, not its Ready line or its link.
        screen = self.tmux.capture(self.window("pathlete"), lines=200)
        self.assertNotIn("Enable Remote Control", screen)
        self.assertNotIn("Ready", screen)
        self.servers.check()
        self.assertEqual((self.state("pathlete"), self.row("pathlete")["url"]), ("starting", None))
        self.wait(lambda: self.state("pathlete") == "serving")

    def test_a_server_is_serving_by_its_screen_now_not_its_scrollback(self):
        host_fakes.set_mode(self.cfg, rc_drops_after=0.5)
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        host_fakes.wait_until(lambda: "Reconnecting" in self.tmux.capture(self.window("pathlete")))
        again = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)  # a restarted host takes it over
        again.start_all("a")
        again.check()
        self.assertEqual(again.states()[0]["state"], "starting")

    def refusing(self, name):
        """Whether the server's screen says, as Claude Code 2.1.330 does, that it starts no chat: its settings file
        changed after it started, and it keeps the file's hash from its start."""
        return "has changed since Remote Control started" in self.tmux.capture(self.window(name), lines=0, join=True)

    def refuse_a_chat(self, name):
        """A chat asked for from Claude's apps, with the settings file changed since the server started, as a chat in
        bypass mode could change it: the server refuses it."""
        self.cfg.rc_settings.write_bytes(self.cfg.rc_settings.read_bytes() + b"\n")
        host_fakes.ask_for_chat(self.cfg, name)
        host_fakes.wait_until(lambda: self.refusing(name))

    def test_a_server_that_refused_a_chat_is_named_until_relays_bytes_are_back(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(self.servers.refusing(), [])
        self.refuse_a_chat("pathlete")
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.servers.check()
        self.assertIn("pathlete", logged.output[0])
        self.assertEqual(self.servers.refusing(), ["pathlete"])
        self.servers.check()
        self.assertEqual(self.servers.refusing(), ["pathlete"])  # until Relay puts its bytes back, or it starts again
        self.servers.written_back()  # it started on Relay's bytes, which are back
        self.assertEqual(self.servers.refusing(), [])
        self.servers.check()  # the refusal still on its screen is the one Relay settled
        self.assertEqual(self.servers.refusing(), [])
        host_fakes.ask_for_chat(self.cfg, "pathlete")  # the file still differs: it refuses again
        host_fakes.wait_until(lambda: self.tmux.capture(self.window("pathlete"), lines=0, join=True).count(
            "has changed since Remote Control started") == 2)
        with self.assertLogs("relay.host", "WARNING"):
            self.servers.check()
        self.assertEqual(self.servers.refusing(), ["pathlete"])

    def test_a_server_waiting_to_start_again_says_it_takes_no_new_chats(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.refuse_a_chat("pathlete")
        with self.assertLogs("relay.host", "WARNING"):
            self.servers.check()
        self.servers.restart_pending(["pathlete"])
        for _ in range(2):  # it stays so while its screen still says Ready
            self.assertEqual((self.state("pathlete"), self.row("pathlete")["url"], self.detail("pathlete")),
                             ("starting", None, "Its settings changed, so new chats here fail until Relay starts it "
                                            "again, once no reply is under way."))
            self.servers.check()
        self.assertEqual(self.servers.refusing(), ["pathlete"])

    def test_a_folder_removed_while_its_server_refused_never_comes_back(self):
        # Its row goes before anything that settles refusals looks again: nothing names it, marks it or posts its
        # state, or the app would show a removed folder again.
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.refuse_a_chat("pathlete")
        with self.assertLogs("relay.host", "WARNING"):
            self.servers.check()
        self.folders.remove("pathlete")
        posted = len(self.events())
        self.assertEqual(self.servers.refusing(), [])
        self.servers.restart_pending(["pathlete"])
        self.assertEqual(self.servers.stuck(["pathlete"]), [])
        self.assertEqual(len(self.events()), posted)

    def test_a_refusal_that_scrolled_away_is_never_read_again(self):
        host_fakes.set_mode(self.cfg, rc_drops_after=3.0)  # a hundred lines follow the refusal
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.refuse_a_chat("pathlete")
        host_fakes.wait_until(lambda: "Reconnecting" in self.tmux.capture(self.window("pathlete"), lines=0))
        self.assertIn("has changed since Remote Control started", self.tmux.capture(self.window("pathlete")))
        self.servers.check()
        self.assertEqual(self.servers.refusing(), [])

    def test_a_server_that_keeps_exiting_waits_longer_each_time(self):
        self.servers.start_all("a")
        for delay in RESTART_BACKOFF[:2]:
            self.wait(lambda: self.state("pathlete") == "serving")
            os.kill(host_fakes.calls(self.cfg, "rc-server")[-1]["pid"], signal.SIGKILL)
            host_fakes.wait_until(lambda: self.tmux.pane_dead(self.window("pathlete")))
            now = time.time()
            self.servers.check(now=now)
            starts = len(host_fakes.calls(self.cfg, "rc-start"))
            self.servers.check(now=now + delay - 0.5)
            self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts)
            self.servers.check(now=now + delay + 0.1)
            self.assertEqual(self.state("pathlete"), "starting")

    def test_the_folder_is_trusted_for_the_plan_before_the_server_starts(self):
        self.servers.start_all("a")
        config = json.loads((self.cfg.plan_dir("a") / ".claude.json").read_text())
        self.assertTrue(config["projects"][str(self.path)]["hasTrustDialogAccepted"])

    def old_server(self, config=None, window=None):
        """A `claude remote-control` already serving the folder: in a window of Relay's own tmux, or on its own."""
        config = config or self.cfg.plan_dir("a")
        Path(config).mkdir(parents=True, exist_ok=True)
        (Path(config) / "rc-enabled").touch()
        argv = self.servers.argv(self.folders.get("pathlete"), "a")
        argv = [a if not a.startswith("CLAUDE_CONFIG_DIR=") else f"CLAUDE_CONFIG_DIR={config}" for a in argv]
        if window:
            pid = self.tmux.start(window, argv, self.path)
        else:
            process = subprocess.Popen(argv, cwd=str(self.path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            self.addCleanup(lambda: (process.kill(), process.wait()))
            pid = process.pid
        host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "rc-server"))
        return pid

    def test_a_folder_served_by_relays_old_server_waits_for_it_to_exit(self):
        pid = self.old_server(window="stray")
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        self.servers.start_all("a")
        self.wait(lambda: self.tmux.pane_dead(self.window("pathlete")))
        starts = len(host_fakes.calls(self.cfg, "rc-start"))
        self.servers.check(now=time.time() + 1000)
        self.assertEqual(self.state("pathlete"), "starting")
        self.assertIn("Waiting", self.detail("pathlete"))
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts)
        self.tmux.kill_window("stray")
        host_fakes.wait_until(lambda: not process_exists(pid))
        host_fakes.set_mode(self.cfg)
        self.servers.check(now=time.time())
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts + 1)

    def test_a_folder_served_by_another_terminal_is_blocked_and_retried_slowly(self):
        self.old_server(config=self.cfg.test_tmp / "elsewhere")
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "blocked")
        self.assertEqual(self.detail("pathlete"), "Another claude remote-control on the mini serves pathlete. Stop "
                                                  "it, and Relay serves it again within 5 minutes.")
        starts = len(host_fakes.calls(self.cfg, "rc-start"))
        self.servers.check(now=time.time() + 60)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts)
        self.servers.check(now=time.time() + BLOCKED_RETRY + 1)
        host_fakes.wait_until(lambda: len(host_fakes.calls(self.cfg, "rc-start")) == starts + 1)

    def test_a_folder_whose_last_server_died_is_still_registered_with_claude_not_served_elsewhere(self):   # G6
        # After kill -9 of a server, 2.1.332 refused every start for about three minutes as "already served by a
        # terminal claude remote-control on this device", though nothing on the mini served the folder: Claude's
        # service still had the dead server's registration, and served the folder again once it expired.
        registered = WAITING
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        (server,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(server["pid"], signal.SIGKILL)
        self.wait(lambda: len(host_fakes.calls(self.cfg, "rc-start")) == 2 and self.detail("pathlete"))  # refused
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")), ("starting", registered))
        host_fakes.set_mode(self.cfg)  # it expires
        self.servers.check(now=time.time() + 300)
        self.wait(lambda: self.state("pathlete") == "serving")
        # A folder whose server didn't die is served elsewhere, or Relay can't tell: none of that is said for it.
        self.servers.stop_all()
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        self.servers.start_all("a")
        self.wait(lambda: self.tmux.pane_dead(self.window("pathlete")) and self.state("pathlete") == "error")
        self.assertEqual(self.detail("pathlete"), "Remote Control exited with status 69. Relay will start it again.")

    def test_the_registration_copy_runs_out(self):   # G fix round, review Minor 4
        # A folder whose server served and is then refused as served by a terminal, with nothing on the mini serving
        # it, reads as that server's registration at first. Refused so for longer than a registration lasts, it's
        # an error again: something else is wrong.
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        folder, record = self.folders.get("pathlete"), self.servers._records["pathlete"]
        now = time.time()
        with mock.patch.object(self.servers, "_holder", return_value=None):
            self.servers._exited(folder, record, REFUSED, now, [])
            self.assertEqual(self.state("pathlete"), "starting")
            for later in (60, 300, servers.REGISTERED_FOR + 1):
                self.servers._exited(folder, record, REFUSED, now + later, [])
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")),
                         ("error", "Remote Control exited with status 69. Relay will start it again."))

    def new_host(self):
        """A host that starts afresh: it remembers nothing of the servers before it but what the store keeps."""
        return Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)

    def after_a_restart(self):
        """A server serves, and then everything on the mini goes at once, the host with it, so no one stopped the
        server: Claude's service still holds its registration (REFUSED to any start for about three minutes). The
        host that starts afterwards, which is what this gives."""
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        (server,) = host_fakes.calls(self.cfg, "rc-server")
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()
        host_fakes.wait_until(lambda: not process_exists(server["pid"]))
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        self.tmux.ensure_server()
        return self.new_host()

    def refused_at_start(self, host):
        """The host starts its servers, and the folder's is refused: the time Relay saw that."""
        self.servers = host
        host.start_all("a")
        host_fakes.wait_until(lambda: self.tmux.pane_dead(self.window("pathlete")))
        now = time.time()
        host.check(now=now)
        return now

    def test_a_host_that_starts_after_the_mini_restarted_waits_out_the_old_registration(self):   # 2026-12-10
        # The mini restarted and every server was killed unseen: the host's first servers exit 69 at once, and four
        # folders showed "Error" for three minutes, though nothing was wrong that Relay could mend but wait.
        now = self.refused_at_start(self.after_a_restart())
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")), ("starting", WAITING))
        # It's tried again every 20 seconds, not after 1, 5, 30 and 120, so it serves within seconds of the expiry.
        for attempt in range(2, 6):
            starts = len(host_fakes.calls(self.cfg, "rc-start"))
            self.servers.check(now=now + 19)
            self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts, f"attempt {attempt} came early")
            now += 21
            self.servers.check(now=now)
            host_fakes.wait_until(lambda: len(host_fakes.calls(self.cfg, "rc-start")) == starts + 1)
            host_fakes.wait_until(lambda: self.tmux.pane_dead(self.window("pathlete")))
            self.servers.check(now=now)
            self.assertEqual((self.state("pathlete"), self.detail("pathlete")), ("starting", WAITING))
        host_fakes.set_mode(self.cfg)  # the registration expires
        self.servers.check(now=now + 21)
        self.wait(lambda: self.state("pathlete") == "serving")

    def test_a_host_that_starts_again_before_the_old_registration_expired_still_waits(self):   # 2026-12-10 09:01:18
        # The first host after the restart went down within seconds and started again: what its servers were refused
        # for is still the registration of the servers before the restart.
        self.refused_at_start(self.after_a_restart())
        self.refused_at_start(self.new_host())
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")), ("starting", WAITING))

    def test_a_refusal_after_relay_stopped_the_server_is_an_error_not_a_registration(self):
        # Stopped by Relay, the server gave its registration up: a refusal now is some other terminal's.
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertEqual(self.servers.stop_all(), [])
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        self.refused_at_start(self.new_host())
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")),
                         ("error", "Remote Control exited with status 69. Relay will start it again."))

    def test_after_a_restart_only_a_refusal_as_served_by_a_terminal_waits_for_a_registration(self):
        self.refused_at_start(self.after_a_restart())
        folder, record, now = self.folders.get("pathlete"), self.servers._records["pathlete"], time.time()
        with mock.patch.object(self.servers, "_holder", return_value=None):
            # Any other exit is a failure Relay can't mend by waiting.
            self.servers._exited(folder, record, "Pane is dead (status 1, Sat Nov 28 22:11:05 2026)", now, [])
            self.assertEqual((self.state("pathlete"), self.detail("pathlete")),
                             ("error", "Remote Control exited with status 1. Relay will start it again."))
            # The Claude app on the mini serving the folder is the user's to turn off, whatever the restart.
            self.servers._exited(folder, record, "This folder is already served by the Claude app.\n"
                                 "Pane is dead (status 69, Sat Nov 28 22:11:05 2026)", now, [])
            self.assertEqual(self.state("pathlete"), "blocked")
            self.assertIn("The Claude app on the mini serves pathlete.", self.detail("pathlete"))

    def test_a_registration_that_outlasts_five_minutes_is_an_error(self):
        self.refused_at_start(self.after_a_restart())
        folder, record, now = self.folders.get("pathlete"), self.servers._records["pathlete"], time.time()
        with mock.patch.object(self.servers, "_holder", return_value=None):
            self.servers._exited(folder, record, REFUSED, now + 240, [])
            self.assertEqual(self.state("pathlete"), "starting")  # the service keeps it about three minutes
            self.servers._exited(folder, record, REFUSED, now + 360, [])
        self.assertEqual((self.state("pathlete"), self.detail("pathlete")),
                         ("error", "Remote Control exited with status 69. Relay will start it again."))

    def test_a_failing_start_backs_off_instead_of_retrying_every_check(self):
        with mock.patch.object(self.tmux, "open", side_effect=TmuxError("no such binary")) as opened, \
                self.assertLogs("relay.host", "WARNING") as logged:
            self.servers.start_all("a")
            now = time.time()
            self.assertEqual(self.state("pathlete"), "error")
            self.servers.check(now=now + RESTART_BACKOFF[0] / 2)
            self.assertEqual(opened.call_count, 1)
            self.servers.check(now=now + RESTART_BACKOFF[0] + 0.1)
            self.assertEqual(opened.call_count, 2)
            self.servers.check(now=now + RESTART_BACKOFF[0] + 0.2)
            self.assertEqual(opened.call_count, 2)
        self.assertEqual([line for line in logged.output if "couldn't start the server" in line],
                         ["WARNING:relay.host:couldn't start the server for pathlete: no such binary"] * 2)

    def test_a_missing_folder_is_an_error_not_a_loop(self):
        self.path.rmdir()
        self.servers.start_all("a")
        self.assertEqual(self.state("pathlete"), "error")
        self.assertIn("Folder not found", self.detail("pathlete"))
        for step in range(3):
            self.servers.check(now=time.time() + 1000 * (step + 1))
        self.assertEqual(host_fakes.calls(self.cfg, "rc-start"), [])
        self.path.mkdir()
        self.servers.check(now=time.time())
        self.wait(lambda: self.state("pathlete") == "serving")

    def test_a_folder_with_a_hash_in_its_name_is_served_once_and_in_that_folder(self):
        # tmux reads formats in a window's name and start folder: #S is its session's name, so C#Sharp would read as
        # Crelayharp, a folder that isn't there, and tmux would start the server in the home folder instead.
        folder = self.cfg.test_tmp / "projects" / "C#Sharp"
        folder.mkdir()
        self.folders.add(str(folder))
        starts = lambda: [c for c in host_fakes.calls(self.cfg, "rc-start") if "C#Sharp" in c["argv"]]
        self.servers.start_all("a")
        host_fakes.wait_until(starts)
        self.assertEqual(starts()[0]["cwd"], str(folder))
        self.wait(lambda: self.state("C#Sharp") == "serving")
        for _ in range(3):
            self.servers.check()
        self.assertEqual(len(starts()), 1)
        self.assertIn(self.window("C#Sharp"), self.tmux.windows())
        self.assertNotIn("#", self.window("C#Sharp"))
        self.assertEqual(self.servers.stop_all(), [])
        self.assertEqual([w for w in self.tmux.windows() if w.startswith("rc-")], [])

    def test_a_server_never_starts_outside_its_folder(self):
        # The folder went between Relay's look and the start: tmux alone would start the server in the home folder.
        gone = self.cfg.test_tmp / "projects" / "gone"
        self.tmux.open("rc-gone", self.servers.argv(self.folders.get("pathlete"), "a"), gone)
        host_fakes.wait_until(lambda: self.tmux.pane_dead("rc-gone") or host_fakes.calls(self.cfg, "rc-start"))
        self.assertEqual(host_fakes.calls(self.cfg, "rc-start"), [])
        host_fakes.wait_until(lambda: self.tmux.pane_dead("rc-gone"))

    def test_a_folder_its_server_cant_start_in_is_an_error(self):
        gone = self.cfg.test_tmp / "projects" / "gone"
        gone.mkdir()
        self.folders.add(str(gone))
        gone.rmdir()
        with mock.patch.object(Path, "is_dir", lambda path: True):  # it goes between Relay's look and the start
            self.servers.start_all("a")
        self.wait(lambda: self.state("gone") == "error")
        self.assertEqual(self.detail("gone"), "Remote Control exited with status 1. Relay will start it again.")
        self.assertEqual([c for c in host_fakes.calls(self.cfg, "rc-start") if "gone" in c["argv"]], [])
        self.servers.check(now=time.time() + RESTART_BACKOFF[0] + 0.1)  # tried again: it isn't there
        self.assertEqual(self.detail("gone"), f"Folder not found: {gone}")

    def test_a_folder_with_no_window_of_its_own_never_stops_the_others(self):
        # A folder an older host added after a rollback, while this one runs: its row names no window. Its server
        # runs where that host would run it, rc-<name>, and every folder after it is still looked after.
        other = self.cfg.test_tmp / "projects" / "gleam"  # before pathlete, as folders are looked at by name
        other.mkdir()
        self.db.conn().execute("INSERT INTO folders(name, path, spawn, added) VALUES ('gleam', ?, 'same-dir', 1.0)",
                               (str(other),))
        self.servers.start_all("a")
        self.wait(lambda: (self.state("gleam"), self.state("pathlete")) == ("serving", "serving"))
        self.assertIn("rc-gleam", self.tmux.windows())
        self.assertEqual(self.servers.stop_all(), [])
        self.assertEqual([w for w in self.tmux.windows() if w.startswith("rc-")], [])

    def test_a_server_a_host_before_this_one_named_after_its_folder_is_kept(self):
        # A host from before folders' windows had names of their own ran each folder's server in rc-<name>.
        cfg = host_fakes.make_host(self)
        folder = cfg.test_tmp / "projects" / "relay"
        folder.mkdir(parents=True)
        old = sqlite3.connect(str(cfg.db_path))
        old.execute("CREATE TABLE folders(name TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, "
                    "spawn TEXT NOT NULL DEFAULT 'same-dir', added REAL)")
        old.execute("INSERT INTO folders VALUES ('relay', ?, 'same-dir', 1.0)", (str(folder),))
        old.commit()
        old.close()
        db = HostDB(cfg.db_path)  # the new host opens the old store
        tmux = HostTmux(cfg)
        tmux.ensure_server()
        plans = Plans(db, cfg, tmux)
        plans.add("a", "Plan A")
        host_fakes.sign_in(cfg, "a")
        (cfg.plan_dir("a") / "rc-enabled").touch()
        folders = Folders(db, cfg)
        servers = Servers(db, cfg, tmux, plans, folders)
        tmux.start("rc-relay", servers.argv(folders.get("relay"), "a"), folder)  # the old host's server
        host_fakes.wait_until(lambda: host_fakes.calls(cfg, "rc-server"))
        servers.start_all("a")
        host_fakes.wait_until(lambda: (servers.check(), servers.states()[0]["state"] == "serving")[1])
        self.assertEqual(len(host_fakes.calls(cfg, "rc-start")), 1)  # taken over, not started again
        self.assertEqual(servers.stop_all(), [])
        self.assertNotIn("rc-relay", tmux.windows())

    def test_stop_all_waits_for_each_server_to_exit(self):
        other = self.cfg.test_tmp / "projects" / "relay"
        other.mkdir()
        self.folders.add(str(other))
        self.servers.start_all("a")
        self.wait(lambda: {self.state("pathlete"), self.state("relay")} == {"serving"})
        self.assertEqual(self.servers.stop_all(), [])
        self.assertEqual([n for n in self.tmux.windows() if n.startswith("rc-")], [])
        self.assertEqual({r["state"] for r in self.servers.states()}, {"stopped"})
        self.servers.check(now=time.time() + 1000)
        self.assertEqual({r["state"] for r in self.servers.states()}, {"stopped"})

    def test_a_stopping_server_has_longer_than_it_gives_its_own_chats(self):
        # Claude Code 2.1.330's server gives its chats 30 s to end when it's stopped, then archives them.
        self.assertGreaterEqual(STOP_GRACE, 40)
        host_fakes.set_mode(self.cfg, rc_stop_after=1.5)
        self.servers.stop_grace = 3.0
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.assertTrue(self.servers.stop("pathlete"))
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)  # it ended by itself, nothing killed it

    def test_a_server_has_stopped_only_once_its_chats_have(self):
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None)  # a chat that won't end
        self.servers.stop_grace = 1.0
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        chat = host_fakes.chat_pid(timeline)
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertTrue(self.servers.stop("pathlete"))
        self.assertIn("so Relay ends them", logged.output[0])
        self.assertFalse(process_exists(chat))  # it was ended before the stop counted

    def test_a_servers_chats_are_found_whatever_the_macs_language(self):
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None)
        self.servers.stop_grace = 1.0
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        chat = host_fakes.chat_pid(timeline)
        with mock.patch.dict(os.environ, {"LC_ALL": "ja_JP.UTF-8", "LANG": "ja_JP.UTF-8"}):  # ps starts: 火 11/24
            with self.assertLogs("relay.host", "WARNING"):
                self.assertTrue(self.servers.stop("pathlete"))
        self.assertFalse(process_exists(chat))

    def test_a_servers_chats_are_found_whatever_letters_claudes_path_has(self):
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, folder=self.cfg.test_tmp / "café")
        self.servers.stop_grace = 1.0
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        chat = host_fakes.chat_pid(timeline)
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertTrue(self.servers.stop("pathlete"))
        self.assertIn("so Relay ends them", logged.output[0])
        self.assertFalse(process_exists(chat))  # it was ended before the stop counted

    def test_a_servers_chats_are_found_by_the_claude_it_started_with(self):
        # A newer Claude Code was pinned since the server started (Host.updater): its chats run the one it started
        # with, from Relay's own folder, whose path has a space in it.
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, folder=self.cfg.test_tmp / "Application Support")
        self.servers.stop_grace = 1.0
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        chat = host_fakes.chat_pid(timeline)
        self.cfg.claude_bin = str(host_fakes.write_fake_claude(self.cfg.test_tmp / "pinned since"))
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertTrue(self.servers.stop("pathlete"))
        self.assertIn("so Relay ends them", logged.output[0])
        self.assertFalse(process_exists(chat))  # it was ended before the stop counted

    def test_a_servers_chat_is_found_by_its_sdk_url_whatever_binary_it_runs(self):   # final review I3
        # A chat a server starts may not name the binary at all, only --sdk-url (hunt 1B §6): it's the server's all
        # the same, and has ended before the server counts as stopped.
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, name=host_fakes.SDK_CHAT)
        self.addCleanup(host_fakes.end_chats, timeline)
        self.servers.stop_grace = 1.0
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        chat = host_fakes.chat_pid(timeline)
        self.assertNotIn(self.cfg.claude_bin, processes.command(chat))
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertTrue(self.servers.stop("pathlete"))
        self.assertIn("so Relay ends them", logged.output[0])
        self.assertFalse(process_exists(chat))  # it was ended before the stop counted

    def test_what_a_server_that_died_left_running_is_ended_before_its_chats_come_back(self):   # final review I3
        # A server that crashes can leave its chats running, out of any pane of Relay's. What it ran, as Relay last
        # saw it, is kept with the folder's record of losing its server, through a restart of the host.
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, name=host_fakes.SDK_CHAT)
        self.addCleanup(host_fakes.end_chats, timeline)
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        orphan = host_fakes.chat_pid(timeline)
        for _ in range(3):
            self.servers.check()  # each look notes what the server runs
        (server,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(server["pid"], signal.SIGKILL)  # it crashes, and its chat runs on without it
        self.wait(lambda: len(host_fakes.calls(self.cfg, "rc-server")) == 2 and self.state("pathlete") == "serving",
                  timeout=20)
        self.assertTrue(process_exists(orphan))
        again = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)  # the host starts again in the wait
        again.stop_grace = 1.0
        again.start_all("a")
        due = {str(self.path): time.time()}
        with mock.patch.object(servers, "END_WAIT", 0.5), self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(again.left_over(due), due)
        self.assertIn("ended unseen and left a program running, so Relay ends it", logged.output[0])
        self.assertFalse(process_exists(orphan))
        self.assertEqual(again.left_over(due), due)  # nothing is left of it, and it isn't looked for again
        # A server that dies with nothing left behind holds nothing up, and a stop of the folders ends what one left.
        (_, second) = host_fakes.calls(self.cfg, "rc-server")
        chats = lambda: [json.loads(line)["pid"] for line in timeline.read_text().splitlines()
                         if json.loads(line)["kind"] == "chat"]
        for _ in range(3):
            again.check()
        os.kill(second["pid"], signal.SIGKILL)
        host_fakes.wait_until(lambda: (again.check(), self.tmux.pane_dead(self.window("pathlete")))[1])
        again.check()
        with mock.patch.object(servers, "END_WAIT", 0.5), self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(again.stop_all(), [])
        self.assertTrue(any("ended unseen and left" in line for line in logged.output), logged.output)
        self.assertEqual([pid for pid in chats() if process_exists(pid)], [])

    def test_a_chat_an_earlier_server_left_running_is_left_to_come_back_once_its_told_to_end(self):   # review I1, G1
        # Told to end, Claude Code says "other" (E1). While the folder's server serves on, a chat of its own that says
        # so was ended by it: as one archived in Claude's apps is, or as a stopping server ends its chats before it
        # exits. It's noted, and rests once that server has clearly served on (Sessions.rest_ended). A chat that
        # started before that server did was an earlier server's, which a crash left running and Relay ends
        # (left_over): it stays as it was, for its folder's chats to come back (Sessions.revive).
        ingest, config = Ingest(self.db, self.cfg), str(self.cfg.plan_dir("a"))

        def hook(sid, event, t, **data):
            record = {"t": t, "event": event, "relay": None, "config": config,
                      "data": dict(session_id=sid, hook_event_name=event, **data)}
            with open(self.cfg.spool / f"{sid}.jsonl", "a") as stream:
                stream.write(json.dumps(record) + "\n")
        hook("left-behind", "SessionStart", time.time() - 60, cwd=str(self.path), source="startup")
        hook("left-behind", "UserPromptSubmit", time.time() - 50, prompt="Ship it")
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        hook("archived", "SessionStart", time.time(), cwd=str(self.path), source="startup")
        ingest.poll()
        for sid in ("left-behind", "archived"):
            hook(sid, "SessionEnd", time.time(), reason="other")
        ingest.poll()
        rows = lambda: [self.db.get("sessions", sid) for sid in ("left-behind", "archived")]
        self.assertEqual([(row["state"], row["ended"] is not None) for row in rows()],
                         [("running", False), ("idle", True)])
        chats = Sessions(self.db, self.cfg, self.tmux, self.plans)
        self.assertEqual(chats.rest_ended(), [])  # its server might be stopping
        self.assertEqual(chats.rest_ended(now=time.time() + ENDED_WAIT), ["archived"])
        self.assertEqual([(row["state"], row["ended"]) for row in rows()], [("running", None), ("parked", None)])

    def test_host_log_says_what_each_server_did_and_why(self):   # G4
        with self.assertLogs("relay.host", "INFO") as logged:
            self.servers.start_all("a")
            self.wait(lambda: self.state("pathlete") == "serving")
            host_fakes.set_mode(self.cfg, rc_served_by_app=["pathlete"])
            (server,) = host_fakes.calls(self.cfg, "rc-server")
            os.kill(server["pid"], signal.SIGTERM)  # it exits on its own, and is started again, and is refused
            self.wait(lambda: self.state("pathlete") == "blocked")
        said = "\n".join(logged.output)
        for line in ("started the server for pathlete under plan a",
                     "the server for pathlete serves https://claude.ai/code?environment=env_fakepathlete",
                     "the server for pathlete exited with status 0, so Relay starts it again in 1 second",
                     "the server for pathlete exited with status 69",
                     "pathlete is blocked: the Claude app on the mini serves it"):
            with self.subTest(line=line):
                self.assertIn(line, said)

    def served_by_another_terminal(self, tool, script):
        """The folder's server exits as already served by a terminal, while `tool` runs the script: Relay can't tell
        whose server holds the folder, and never takes that for nobody's. It waits rather than starting over it."""
        self.old_server(config=self.cfg.test_tmp / "elsewhere")
        host_fakes.set_mode(self.cfg, rc_served_by_terminal=["pathlete"])
        path = host_fakes.tool(self, tool, script) + ":" + os.environ["PATH"]
        with mock.patch.dict(os.environ, {"PATH": path}), mock.patch.object(processes, "TIMEOUT", 0.5), \
                self.assertLogs("relay.host", "WARNING"):
            self.servers.start_all("a")
            self.wait(lambda: self.tmux.pane_dead(self.window("pathlete")))
            self.servers.check()
            self.assertEqual((self.state("pathlete"), self.detail("pathlete")), (
                "blocked", "Another claude remote-control on the mini serves pathlete, and Relay couldn't tell "
                           "whose. Relay will try again."))
        return len(host_fakes.calls(self.cfg, "rc-start"))

    def test_a_folders_server_whose_working_folder_cant_be_read_is_waited_for(self):
        starts = self.served_by_another_terminal("lsof", "sleep 5")  # lsof hangs
        self.servers.check(now=time.time() + 60)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts)
        self.servers.check(now=time.time() + BLOCKED_RETRY + 1)
        host_fakes.wait_until(lambda: len(host_fakes.calls(self.cfg, "rc-start")) == starts + 1)

    def test_a_folders_server_that_cant_be_looked_for_is_waited_for(self):
        self.served_by_another_terminal("ps", "echo 'ps: sysctl: Operation timed out' >&2\nexit 1")

    def test_a_server_isnt_stopped_while_the_minis_programs_cant_be_listed(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        with mock.patch.dict(os.environ, {"PATH": host_fakes.failing_ps(self) + ":" + os.environ["PATH"]}):
            with self.assertLogs("relay.host", "WARNING"):
                self.assertFalse(self.servers.stop("pathlete"))  # its chats couldn't be watched to their end
        self.assertTrue(self.tmux.alive(self.window("pathlete")))  # so it was never told to stop, and serves on
        self.assertEqual(host_fakes.calls(self.cfg, "rc-stop"), [])

    def test_a_server_whose_chats_cant_be_listed_once_its_stopping_counts_as_stuck(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        self.servers.stop_grace = 1.0
        family, path = self.servers._family, os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", path)

        def listed_then_failing(window):
            found = family(window)
            os.environ["PATH"] = host_fakes.failing_ps(self) + ":" + path  # ps fails from here on
            return found
        with mock.patch.object(self.servers, "_family", side_effect=listed_then_failing), \
                self.assertLogs("relay.host", "WARNING"):
            self.assertFalse(self.servers.stop("pathlete"))

    def test_stop_all_stops_servers_a_host_before_this_one_started(self):
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "serving")
        again = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)  # a restarted host, or the CLI
        self.assertEqual(again.stop_all(), [])
        self.assertEqual([n for n in self.tmux.windows() if n.startswith("rc-")], [])
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)

    def test_a_single_folder_starts_and_stops_on_its_own(self):
        other = self.cfg.test_tmp / "projects" / "relay"
        other.mkdir()
        self.folders.add(str(other))
        self.servers.start_all("a")
        self.wait(lambda: {self.state("pathlete"), self.state("relay")} == {"serving"})
        self.assertTrue(self.servers.stop("relay"))
        self.assertEqual(self.state("relay"), "stopped")
        self.assertEqual(self.state("pathlete"), "serving")
        self.assertNotIn(self.window("relay"), self.tmux.windows())
        self.folders.remove("relay")
        self.assertEqual([r["name"] for r in self.servers.states()], ["pathlete"])
        self.assertEqual(self.servers.stop("nothing-here"), True)

    def test_start_serves_a_folder_added_after_the_servers_began(self):
        self.servers.start_all("a")
        other = self.cfg.test_tmp / "projects" / "relay"
        other.mkdir()
        self.folders.add(str(other))
        self.servers.start("relay")
        self.assertEqual(self.state("relay"), "starting")
        self.wait(lambda: self.state("relay") == "serving")

    def test_start_with_no_plan_serves_nothing(self):
        self.servers.start("pathlete")
        self.assertEqual(self.state("pathlete"), "stopped")
        self.assertEqual(host_fakes.calls(self.cfg, "rc-start"), [])

    def test_a_folder_is_due_once_its_server_has_served_for_the_grace(self):
        # Due: its chats from before this server started ended with an earlier one, and come back, unless they
        # reported starting since (a server started again brings back its own first).
        before = time.time()
        self.servers.start_all("a")
        self.assertEqual(self.servers.ended(grace=0.0, unserved=600.0), {})  # still starting
        self.wait(lambda: self.state("pathlete") == "serving")
        now = time.time()
        self.assertEqual(self.servers.ended(grace=60.0, unserved=600.0, now=now), {})
        (start,) = self.servers.ended(grace=60.0, unserved=600.0, now=now + 61).values()
        self.assertTrue(before <= start <= now)
        self.assertEqual(list(self.servers.ended(grace=60.0, unserved=600.0, now=now + 61)), [str(self.path)])
        # A host started again takes the server over: it keeps the program's start, and the time it has served.
        again = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)
        again.start_all("a")
        again.check()
        self.assertEqual(again.states()[0]["state"], "serving")
        (kept,) = again.ended(grace=0.5, unserved=600.0, now=time.time() + 0.5).values()
        self.assertAlmostEqual(kept, start, delta=1.5)  # ps gives a program's start in whole seconds
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), 1)
        # Stopped, nothing is known of it: nothing is due.
        self.assertTrue(again.stop("pathlete"))
        self.assertEqual(again.ended(grace=0.0, unserved=0.0), {})

    def test_a_folder_that_doesnt_serve_is_due_after_a_while_and_after_a_restart(self):
        host_fakes.set_mode(self.cfg, rc_served_by_app=["pathlete"])
        self.servers.start_all("a")
        self.wait(lambda: self.state("pathlete") == "blocked")
        now = time.time()
        self.assertEqual(self.servers.ended(grace=0.0, unserved=600.0, now=now), {})
        # No server runs there, so every chat it had is due.
        self.assertEqual(self.servers.ended(grace=0.0, unserved=600.0, now=now + 601), {str(self.path): None})
        # A host started again counts from when the folder lost its server, not from its own start.
        again = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)
        again.start_all("a")
        host_fakes.wait_until(lambda: (again.check(), again.states()[0]["state"] == "blocked")[1])
        self.assertEqual(again.ended(grace=0.0, unserved=600.0, now=now + 601), {str(self.path): None})


class BlockedWordsTests(unittest.TestCase):
    def test_a_folder_another_server_serves_says_whose_when_relay_can_tell(self):
        self.assertEqual(servers._served_elsewhere("pathlete", True), (
            "Another claude remote-control on the mini serves pathlete. Stop it, and Relay serves it again within 5 "
            "minutes."))
        self.assertEqual(servers._served_elsewhere("pathlete", False), (
            "Another claude remote-control on the mini serves pathlete, and Relay couldn't tell whose. Relay will try "
            "again."))


if __name__ == "__main__":
    unittest.main()
