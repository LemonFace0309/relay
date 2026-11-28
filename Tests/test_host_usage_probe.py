from datetime import date, datetime
import json
from pathlib import Path
import shutil
import sys
import threading
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.tmux_session import Tmux  # noqa: E402
from Host import usage_probe  # noqa: E402
from Host import ingest as ingest_module  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402

FIXTURE = ROOT / "Tests" / "fixtures" / "usage-2.1.330.txt"
NEW_YORK = ZoneInfo("America/New_York")


class ParseTests(unittest.TestCase):
    def test_the_usage_panel_reads_the_weekly_window(self):
        now = datetime(2026, 11, 26, 7, 0, tzinfo=NEW_YORK).timestamp()
        usage = usage_probe.parse_usage(FIXTURE.read_text(), now)
        self.assertEqual(usage["sevenDay"], {"usedPercentage": 42.0,
                                             "resetsAt": datetime(2026, 11, 26, 14, 0, tzinfo=NEW_YORK).timestamp()})
        self.assertIsNone(usage["fiveHour"])
        self.assertEqual(usage["observedAt"], now)

    def test_a_session_window_and_a_reset_in_the_next_year(self):
        screen = ("  Current session\n  ███ 12% used\n  Resets 7:30pm (America/New_York)\n\n"
                  "  Current week (all models)\n  █ 3% used\n  Resets Jan 2 at 9am (America/New_York)\n")
        now = datetime(2026, 12, 31, 20, 0, tzinfo=NEW_YORK).timestamp()
        usage = usage_probe.parse_usage(screen, now)
        self.assertEqual(usage["fiveHour"]["usedPercentage"], 12.0)  # 7:30pm already passed today, so tomorrow
        self.assertEqual(datetime.fromtimestamp(usage["fiveHour"]["resetsAt"], NEW_YORK).date(), date(2027, 1, 1))
        self.assertEqual(datetime.fromtimestamp(usage["sevenDay"]["resetsAt"], NEW_YORK).year, 2027)

    def test_unreadable_screens_change_nothing(self):
        self.assertIsNone(usage_probe.parse_usage("Loading…", 0.0))


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.tmux = HostTmux(self.cfg)
        self.tmux.ensure_server()
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan_id in ("a", "b", "c"):
            self.plans.add(plan_id, plan_id.upper())
        host_fakes.sign_in(self.cfg, "a")
        host_fakes.sign_in(self.cfg, "b")
        host_fakes.sign_in(self.cfg, "c", loggedIn=False)
        self.plans.refresh()
        self.probe = usage_probe.UsageProbe(self.db, self.cfg, self.tmux, self.plans)
        self.probe.settle = 0.2
        self.now = datetime(2026, 11, 26, 7, 0, tzinfo=NEW_YORK).timestamp()

    def test_the_probe_reads_each_signed_in_plan_on_its_own_schedule(self):
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])  # c is signed out
        for plan_id in ("a", "b"):
            usage = self.db.get("plans", plan_id)["usage"]
            self.assertEqual(usage["sevenDay"]["usedPercentage"], 42.0)
            self.assertIsNone(usage["fiveHour"])
        self.assertIsNone(self.db.get("plans", "c").get("usage"))
        events = [e for e in self.db.events_after(0) if e["type"] == "plan.usage"]
        self.assertEqual(sorted(e["data"]["plan"] for e in events), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 2)
        self.assertEqual(self.probe.tick(self.now + 600), [])
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 2)
        # Half an hour on, the same windows are read again through the same idle claude. Their numbers are the same,
        # and each reading is announced all the same, with its time, so a screen says how fresh it is (E6).
        later = self.now + usage_probe.USAGE_SECONDS + 1
        self.assertEqual(self.probe.tick(later), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "idle")), 2)
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 4)
        events = [e["data"] for e in self.db.events_after(0) if e["type"] == "plan.usage"]
        self.assertEqual([(e["plan"], e["usage"]["observedAt"]) for e in events[2:]], [("a", later), ("b", later)])
        self.assertEqual([e["usage"]["sevenDay"] for e in events[2:]], [e["usage"]["sevenDay"] for e in events[:2]])

    def test_a_tmux_server_that_went_away_is_started_again_for_the_next_reading(self):
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()  # it crashed, or was killed
        self.assertEqual(self.probe.tick(self.now + usage_probe.USAGE_SECONDS + 1), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 4)

    def test_a_limit_already_noted_survives_a_reading(self):
        self.db.upsert("plans", {"id": "a", "usage": {"fiveHour": None, "sevenDay": None, "observedAt": 1.0,
                                                       "limitedUntil": self.now + 3600}})
        self.probe.tick(self.now)
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual(usage["limitedUntil"], self.now + 3600)
        self.assertEqual(usage["sevenDay"]["usedPercentage"], 42.0)

    def test_a_limit_noted_while_a_reading_is_stored_is_kept(self):   # final review: E6's _store
        # A chat's StopFailure says the plan hit its limit at the moment the probe has read the plan's row and not
        # yet written its reading back.
        read, noted = self.db.get, []
        ingest = Ingest(HostDB(self.cfg.db_path), self.cfg)  # its own connection, as the daemon's loop has

        def mark_limited():  # as Ingest.poll handles a StopFailure: in its one transaction
            with ingest.db.transaction():
                ingest._mark_limited("a", self.now)

        def get(table, row_id):
            row = read(table, row_id)
            if table == "plans" and not noted:
                noted.append(threading.Thread(target=mark_limited))
                noted[0].start()
                noted[0].join(0.5)  # it waits for the probe's write, when the two are one
            return row
        with mock.patch.object(self.db, "get", side_effect=get):
            self.probe._store("a", {"fiveHour": None, "sevenDay": {"usedPercentage": 42.0, "resetsAt": None},
                                    "observedAt": self.now}, self.now)
        noted[0].join()
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["sevenDay"]["usedPercentage"], usage["limitedUntil"]),
                         (42.0, self.now + ingest_module.LIMIT_FALLBACK))

    def test_a_panel_that_never_shows_keeps_the_old_numbers_and_retries_soon(self):
        old = {"fiveHour": None, "sevenDay": {"usedPercentage": 5.0, "resetsAt": None}, "observedAt": 1.0}
        self.db.upsert("plans", {"id": "a", "usage": old})
        self.plans.tmux.ensure_server()
        self.probe.panel_wait = 0.5
        self.probe._panel = lambda name, before: None
        self.assertEqual(self.probe.tick(self.now), [])
        self.assertEqual(self.db.get("plans", "a")["usage"], old)
        self.probe._panel = lambda name, before: "x % used"  # unreadable, too
        self.assertEqual(self.probe.tick(self.now + usage_probe.RETRY_SECONDS + 1), [])
        self.assertEqual(self.db.get("plans", "a")["usage"], old)

    def test_a_window_that_never_answers_is_started_again_after_two_failures(self):
        host_fakes.set_mode(self.cfg, usage_silent=True)
        self.probe.panel_wait = 0.5
        self.assertEqual(self.probe.tick(self.now), [])
        self.assertTrue(self.tmux.alive("usage-a"))
        later = self.now + usage_probe.RETRY_SECONDS + 1
        self.assertEqual(self.probe.tick(later), [])
        self.assertFalse(self.tmux.alive("usage-a"))  # wedged: recycled
        host_fakes.set_mode(self.cfg)
        self.assertEqual(self.probe.tick(later + usage_probe.RETRY_SECONDS + 1), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "idle")), 4)  # each plan: the first claude and the one after recycling

    def test_a_reading_is_the_panel_drawn_for_this_usage_not_the_numbers_it_last_knew(self):
        # Claude Code 2.1.330 draws the numbers it last knew at once, under "Refreshing usage…", then the ones it
        # fetched.
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        self.assertEqual(self.db.get("plans", "a")["usage"]["sevenDay"]["usedPercentage"], 42.0)

    def test_a_panel_that_couldnt_refresh_is_no_reading(self):
        old = {"fiveHour": None, "sevenDay": {"usedPercentage": 5.0, "resetsAt": None}, "observedAt": 1.0}
        self.db.upsert("plans", {"id": "a", "usage": old})
        host_fakes.set_mode(self.cfg, usage_stale=True)
        self.assertEqual(self.probe.tick(self.now), [])
        self.assertEqual(self.db.get("plans", "a")["usage"], old)

    def test_the_probes_claude_never_turns_remote_control_on(self):
        # The shared settings can turn Remote Control on for every interactive claude: each usage window would be a
        # session in that account's Claude apps.
        (self.cfg.shared_home / "settings.json").write_text(json.dumps({"remoteControlAtStartup": True}))
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        self.assertEqual(host_fakes.calls(self.cfg, "remote-control-on"), [])

    def test_nothing_is_typed_into_a_window_that_isnt_at_claudes_prompt(self):
        self.probe.start_wait = 0.5
        later = self.now
        for shown in ({"no_prompt": True}, {"first_run_dialog": True}):  # nothing drawn, or a question asked
            with self.subTest(shown=shown):
                host_fakes.set_mode(self.cfg, **shown)
                for _ in range(usage_probe.FAILURE_LIMIT - 1):
                    later += usage_probe.RETRY_SECONDS + 1
                    self.assertEqual(self.probe.tick(later), [])
                    self.assertTrue(self.tmux.alive("usage-a"))
                later += usage_probe.RETRY_SECONDS + 1
                self.assertEqual(self.probe.tick(later), [])
                self.assertFalse(self.tmux.alive("usage-a"))  # a failed start, again and again: started anew
        self.assertEqual((host_fakes.calls(self.cfg, "enter"), host_fakes.calls(self.cfg, "dialog-answered")), ([], []))
        host_fakes.set_mode(self.cfg)
        self.assertEqual(self.probe.tick(later + usage_probe.RETRY_SECONDS + 1), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
