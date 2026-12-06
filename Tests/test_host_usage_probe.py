from datetime import date, datetime
import json
from pathlib import Path
import re
import shutil
import sys
import threading
import unittest
from unittest import mock
import uuid
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.tmux_session import Tmux  # noqa: E402
from Host import processes, usage_probe  # noqa: E402
from Host import ingest as ingest_module  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans, claude_command  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402

FIXTURE = ROOT / "Tests" / "fixtures" / "usage-2.1.330.txt"
NEW_YORK = ZoneInfo("America/New_York")
# Two plans' /usage on the mini on 29 November 2026, Claude Code 2.1.332, as Charles's brief gives them: its blank
# lines dropped. The client plan's session window has nothing to say when it resets.
CLIENT = """\
  Current session
                                                     0% used
  Current week (all models)
  ████████████████████████████████████████████████   96% used
  Resets Nov 29 at 3:59pm (America/New_York)
  Current week (Fable)
  ██████                                             12% used
  Resets Nov 29 at 3:59pm (America/New_York)
"""
PERSONAL = """\
  Current week (all models)
  ███████████████████████████████████████████        86% used
  Resets Dec 3 at 2pm (America/New_York)
  Current week (Fable)
  █████████████████████████▌                         51% used
  Resets Dec 3 at 2pm (America/New_York)
"""
# What the panel goes on with below its limits, none of which is one: what's contributing to the usage, its skills,
# subagents and plugins by their share of it, the usage credits spent, and the session.
CONTRIBUTING = """\
  What's contributing to your usage?
  Approximate · sessions on this computer only
  Last 24h · shares overlap
  99%  Save max effort for hard tasks
  61%  Check which model "general-purpose" subagents use
  Skills                  % of usage
  superpowers:brainstorming       12%
  Subagents               % of usage
  general-purpose                 61%
  Plugins                 % of usage
  anthropic-skills                 1%
  Usage credits
  ████                                               10% used
  $20.00 / $200.00 spent · Resets Dec 1 (America/New_York)
  Session
  Total duration (wall):  9s
"""
SCREEN_DAY = datetime(2026, 11, 29, 6, 20, tzinfo=NEW_YORK).timestamp()  # when the panel said "resets 9h 39m"
NOV_29 = datetime(2026, 11, 29, 15, 59, tzinfo=NEW_YORK).timestamp()
DEC_3 = datetime(2026, 12, 3, 14, 0, tzinfo=NEW_YORK).timestamp()


def usage_windows(tmux) -> list:
    """The usage reader's windows open in Relay's tmux now."""
    return sorted(name for name in tmux.windows() if name.startswith("usage-"))


def drawn(screen: str) -> str:
    """The screen as Claude Code draws it: a blank line after each block, which the brief's captures dropped."""
    return screen.replace("(America/New_York)\n", "(America/New_York)\n\n").replace("% used\n  Current",
                                                                                    "% used\n\n  Current")


class ParseTests(unittest.TestCase):
    def test_the_usage_panel_reads_the_weekly_window(self):
        now = datetime(2026, 11, 26, 7, 0, tzinfo=NEW_YORK).timestamp()
        usage = usage_probe.parse_usage(FIXTURE.read_text(), now)
        two = datetime(2026, 11, 26, 14, 0, tzinfo=NEW_YORK).timestamp()
        self.assertEqual(usage["sevenDay"], {"usedPercentage": 42.0, "resetsAt": two})
        self.assertIsNone(usage["fiveHour"])
        self.assertEqual(usage["models"], {"Fable": {"usedPercentage": 30.0, "resetsAt": two}})
        self.assertEqual(usage["observedAt"], now)

    def test_each_models_week_is_read_beside_the_week_for_all_models(self):
        for shown in (CLIENT, drawn(CLIENT), drawn(CLIENT) + "\n" + drawn(CONTRIBUTING), CLIENT + CONTRIBUTING):
            with self.subTest(shown=shown):
                self.assertEqual(usage_probe.parse_usage(shown, SCREEN_DAY), {
                    "fiveHour": {"usedPercentage": 0.0, "resetsAt": None},
                    "sevenDay": {"usedPercentage": 96.0, "resetsAt": NOV_29},
                    "models": {"Fable": {"usedPercentage": 12.0, "resetsAt": NOV_29}},
                    "observedAt": SCREEN_DAY})
        for shown in (PERSONAL, drawn(PERSONAL)):
            with self.subTest(shown=shown):
                self.assertEqual(usage_probe.parse_usage(shown, SCREEN_DAY), {
                    "fiveHour": None,
                    "sevenDay": {"usedPercentage": 86.0, "resetsAt": DEC_3},
                    "models": {"Fable": {"usedPercentage": 51.0, "resetsAt": DEC_3}},
                    "observedAt": SCREEN_DAY})

    def test_a_panel_with_only_the_week_for_all_models_has_no_model_weeks(self):
        week = PERSONAL.split("  Current week (Fable)")[0]
        for shown in (week, drawn(week), drawn(week) + "\n" + drawn(CONTRIBUTING), week + CONTRIBUTING):
            with self.subTest(shown=shown):
                self.assertEqual(usage_probe.parse_usage(shown, SCREEN_DAY), {
                    "fiveHour": None, "sevenDay": {"usedPercentage": 86.0, "resetsAt": DEC_3}, "models": {},
                    "observedAt": SCREEN_DAY})

    def test_any_models_week_is_kept_under_the_name_the_panel_shows(self):
        # Claude Code 2.1.332 draws "Current week (Sonnet only)" on a Max plan, and "Current week (<name>)" for each
        # model the account has a weekly limit of its own for.
        screen = (CLIENT + "  Current week (Sonnet only)\n  ███ 7% used\n  Resets Dec 1 at 9am (America/New_York)\n"
                  "  CURRENT WEEK (ALL MODELS)\n  ██ 4% used\n  Resets Dec 6 at 3:59pm (America/New_York)\n")
        usage = usage_probe.parse_usage(screen, SCREEN_DAY)
        self.assertEqual(usage["models"], {
            "Fable": {"usedPercentage": 12.0, "resetsAt": NOV_29},
            "Sonnet only": {"usedPercentage": 7.0,
                            "resetsAt": datetime(2026, 12, 1, 9, 0, tzinfo=NEW_YORK).timestamp()}})
        # The week for all models is the sevenDay window, whatever its case, and where it's drawn twice the last wins.
        self.assertEqual(usage["sevenDay"], {"usedPercentage": 4.0,
                                             "resetsAt": datetime(2026, 12, 6, 15, 59, tzinfo=NEW_YORK).timestamp()})

    def test_the_tables_below_the_limits_are_never_read_as_one(self):
        # What's contributing and the tables by share have percentages, and the usage credits a "% used" and a
        # reset of their own: none of it is a limit, nor changes one, with the blank lines the panel draws or without.
        for shown in (drawn(PERSONAL) + "\n" + drawn(CONTRIBUTING), PERSONAL + CONTRIBUTING,
                      CONTRIBUTING + PERSONAL):
            with self.subTest(shown=shown):
                usage = usage_probe.parse_usage(shown, SCREEN_DAY)
                self.assertEqual((usage["sevenDay"], usage["models"]),
                                 ({"usedPercentage": 86.0, "resetsAt": DEC_3},
                                  {"Fable": {"usedPercentage": 51.0, "resetsAt": DEC_3}}))
        self.assertIsNone(usage_probe.parse_usage(CONTRIBUTING, SCREEN_DAY))
        # A model's week alone, with neither the session nor the week for all models, isn't a reading.
        self.assertIsNone(usage_probe.parse_usage(PERSONAL.split("2pm (America/New_York)\n", 1)[1], SCREEN_DAY))
        # Nor is a title that only quotes the panel's, in a narrow terminal's one-line form.
        narrow = "  Current week (Fable) · Resets Nov 29 at 3:59pm (America/New_York)\n  ██ 12% used\n"
        self.assertEqual(usage_probe.parse_usage(PERSONAL.split("  Current week (Fable)")[0] + narrow,
                                                 SCREEN_DAY)["models"], {})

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


class ScheduleTests(unittest.TestCase):
    def test_a_window_that_resets_before_the_next_reading_brings_it_forward(self):
        # Relay for Mac shows nothing for a window that has reset since its reading, until a reading shows the new one:
        # on 6 December a plan read at 3:53pm, whose week reset at 4, showed no week until its next reading at 4:08.
        self.assertEqual(usage_probe.AFTER_RESET, 180.0)
        usage = {"fiveHour": {"usedPercentage": 0.0, "resetsAt": None},
                 "sevenDay": {"usedPercentage": 95.0, "resetsAt": 1360.0},
                 "models": {"Fable": {"usedPercentage": 75.0, "resetsAt": 1360.0}}, "observedAt": 1000.0}
        self.assertEqual(usage_probe.next_reading(usage, 1000.0, 1900.0), 1360.0 + usage_probe.AFTER_RESET)
        # A reset after the reading that's due anyway changes nothing, nor does one that has passed, nor a window that
        # never said when it resets.
        self.assertEqual(usage_probe.next_reading(usage, 1000.0, 1300.0), 1300.0)
        self.assertEqual(usage_probe.next_reading(usage, 1400.0, 2300.0), 2300.0)
        # Any window's reset counts: the session's, and a model's own week.
        session = dict(usage, fiveHour={"usedPercentage": 4.0, "resetsAt": 1200.0})
        self.assertEqual(usage_probe.next_reading(session, 1000.0, 1900.0), 1200.0 + usage_probe.AFTER_RESET)
        fable = dict(usage, sevenDay=None, models={"Fable": {"usedPercentage": 75.0, "resetsAt": 1100.0}})
        self.assertEqual(usage_probe.next_reading(fable, 1000.0, 1900.0), 1100.0 + usage_probe.AFTER_RESET)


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
        two = datetime(2026, 11, 26, 14, 0, tzinfo=NEW_YORK).timestamp()
        for plan_id in ("a", "b"):
            usage = self.db.get("plans", plan_id)["usage"]
            self.assertEqual(usage["sevenDay"]["usedPercentage"], 42.0)
            self.assertIsNone(usage["fiveHour"])
            # Each model's own week is stored with them, and the screen's own reading says what decides a limit.
            self.assertEqual(usage["models"], {"Fable": {"usedPercentage": 30.0, "resetsAt": two}})
            self.assertEqual(usage["screen"], {"fiveHour": None, "sevenDay": usage["sevenDay"],
                                               "observedAt": self.now})
        self.assertIsNone(self.db.get("plans", "c").get("usage"))
        events = [e for e in self.db.events_after(0) if e["type"] == "plan.usage"]
        self.assertEqual(sorted(e["data"]["plan"] for e in events), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 2)
        self.assertEqual(self.probe.tick(self.now + 60), [])
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 2)
        # Once both are due, each plan is read again. Their numbers are the same, and each reading is announced all the
        # same, with its time, so a screen says how fresh it is (E6).
        later = self.now + usage_probe.OTHERS_SECONDS + 1
        self.assertEqual(self.probe.tick(later), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 4)
        events = [e["data"] for e in self.db.events_after(0) if e["type"] == "plan.usage"]
        self.assertEqual([(e["plan"], e["usage"]["observedAt"]) for e in events[2:]], [("a", later), ("b", later)])
        self.assertEqual([e["usage"]["sevenDay"] for e in events[2:]], [e["usage"]["sevenDay"] for e in events[:2]])

    def test_the_active_plan_is_read_every_five_minutes_and_the_others_every_fifteen(self):
        # Charles's active account can run twenty Fable subagents, which move its numbers several points in ten
        # minutes.
        self.assertEqual((usage_probe.ACTIVE_SECONDS, usage_probe.OTHERS_SECONDS), (300.0, 900.0))
        self.assertEqual(self.plans.current(), "a")
        read = {t: self.probe.tick(self.now + t) for t in (0, 299, 300, 599, 600, 899, 900)}
        self.assertEqual(read, {0: ["a", "b"], 299: [], 300: ["a"], 599: [], 600: ["a"], 899: [], 900: ["a", "b"]})

    def test_a_plan_that_becomes_the_active_one_is_read_at_the_next_tick(self):
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        self.plans.set_current("b")  # a move to it, from either Mac
        # b at once, though it was read five seconds ago, and every five minutes from then; a when it was due as the
        # active one, and every fifteen from then.
        read = {t: self.probe.tick(self.now + t) for t in (5, 300, 305, 604, 605, 905, 1199, 1200)}
        self.assertEqual(read, {5: ["b"], 300: ["a"], 305: ["b"], 604: [], 605: ["b"], 905: ["b"], 1199: [],
                                1200: ["a"]})

    def test_a_plan_whose_week_resets_before_its_next_reading_is_read_three_minutes_after_the_reset(self):
        # b, read at 1:50pm, isn't read again at 2:05 but three minutes after its week resets at 2.
        before = datetime(2026, 11, 26, 13, 50, tzinfo=NEW_YORK).timestamp()
        two = datetime(2026, 11, 26, 14, 0, tzinfo=NEW_YORK).timestamp()
        self.assertEqual(self.probe.tick(before), ["a", "b"])
        after = usage_probe.AFTER_RESET
        read = {t: "b" in self.probe.tick(two + t) for t in (0, after - 1, after)}
        self.assertEqual(read, {0: False, after - 1: False, after: True})

    def test_the_readers_claude_starts_with_no_hooks_no_mcp_server_and_a_session_of_its_own(self):
        # A claude starts every few minutes for a reading: nothing of the shared settings' hooks or MCP servers runs
        # for it, and the session it names is its own.
        self.assertEqual(json.loads(usage_probe.SETTINGS), {"remoteControlAtStartup": False, "disableAllHooks": True})
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        sessions = []
        for call in host_fakes.calls(self.cfg, "idle"):
            # --no-chrome: no "Claude in Chrome extension detected" dialog to fail a reading
            self.assertEqual(call["argv"][:5], ["--settings", usage_probe.SETTINGS, "--strict-mcp-config",
                                                "--no-chrome", "--session-id"])
            self.assertEqual(len(call["argv"]), 6)
            sessions.append(str(uuid.UUID(call["argv"][5])))
        self.assertEqual(len(set(sessions)), 2)

    def test_what_a_readers_claude_saves_of_its_session_is_removed_once_its_reading_is_done(self):
        # Claude Code 2.1.330 saves nothing of a session that only showed /usage, and its --no-session-persistence
        # refuses an interactive claude. A release that saved one would leave one a reading, every few minutes, in the
        # check folder's project: each is removed, by the session the reader named, and nothing else is.
        host_fakes.set_mode(self.cfg, usage_transcript=True)
        project = self.cfg.plan_dir("a") / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.cfg.check_root))
        project.mkdir(parents=True, exist_ok=True)
        other = project / f"{uuid.uuid4()}.jsonl"  # a chat of the release check's, say
        other.write_text("{}\n")
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        saved = [Path(call["path"]) for call in host_fakes.calls(self.cfg, "usage-transcript")]
        self.assertEqual(len(saved), 2)
        self.assertEqual([path.exists() for path in saved], [False, False])
        self.assertTrue(other.exists())

    def test_a_tmux_server_that_went_away_is_started_again_for_the_next_reading(self):
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()  # it crashed, or was killed
        self.assertEqual(self.probe.tick(self.now + usage_probe.OTHERS_SECONDS + 1), ["a", "b"])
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

    def test_a_reading_never_reuses_a_claude_from_an_earlier_reading(self):
        # A claude that has run since an earlier reading keeps showing the numbers it fetched then, even after a reset
        # mid-week: on 29 November plan c's read 44% of a week that a free reset on claude.ai had taken to 11%. So
        # one left from before, as Relay Host kept one for each plan until now, is never read.
        self.cfg.check_root.mkdir(parents=True, exist_ok=True)
        left = self.tmux.open("usage-a", claude_command(self.cfg, self.cfg.plan_dir("a"),
                                                         ["--settings", usage_probe.SETTINGS]), self.cfg.check_root)
        host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "idle"))
        self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        self.assertEqual(self.probe.tick(self.now + usage_probe.OTHERS_SECONDS + 1), ["a", "b"])
        started = [call["pid"] for call in host_fakes.calls(self.cfg, "idle")]
        asked = [call["pid"] for call in host_fakes.calls(self.cfg, "usage")]
        # Each /usage went to the claude started for its reading, a's and b's, then a's and b's again.
        self.assertEqual((started[0], asked), (left, started[1:]))
        self.assertEqual(len(set(asked)), 4)
        # None is left running once its reading is done, and the one from before is gone.
        self.assertEqual(usage_windows(self.tmux), [])
        host_fakes.wait_until(lambda: processes.gone(left), message="the claude left from before still runs")

    def test_a_claude_that_never_answers_is_closed_and_the_next_reading_starts_its_own(self):
        host_fakes.set_mode(self.cfg, usage_silent=True)
        self.probe.panel_wait = 0.5
        self.assertEqual(self.probe.tick(self.now), [])
        self.assertEqual(usage_windows(self.tmux), [])  # closed with its reading
        self.assertEqual(self.probe.tick(self.now + usage_probe.RETRY_SECONDS - 1), [])  # not asked again yet
        self.assertEqual(len(host_fakes.calls(self.cfg, "idle")), 2)
        host_fakes.set_mode(self.cfg)
        self.assertEqual(self.probe.tick(self.now + usage_probe.RETRY_SECONDS + 1), ["a", "b"])
        self.assertEqual(len(host_fakes.calls(self.cfg, "idle")), 4)  # each plan: a claude for each reading

    def test_a_claude_that_asks_about_claude_in_chrome_is_answered_escape_and_read(self):
        # Claude Code 2.1.332 asks this in place of its prompt as a claude starts, with the Claude in Chrome extension
        # installed. Escape keeps browser tools off, as they were, and the reading goes on.
        host_fakes.set_mode(self.cfg, chrome_dialog=True)
        with self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        self.assertEqual(self.db.get("plans", "a")["usage"]["sevenDay"]["usedPercentage"], 42.0)
        started = [call["pid"] for call in host_fakes.calls(self.cfg, "idle")]
        self.assertEqual([call["pid"] for call in host_fakes.calls(self.cfg, "chrome-escape")], started)  # once each
        self.assertEqual([call["draft"] for call in host_fakes.calls(self.cfg, "enter")], ["/usage", "/usage"])
        said = [line for line in logged.output if "Claude in Chrome" in line]
        self.assertEqual(len(said), 2, logged.output)  # once a plan
        self.assertIn("usage-a", said[0])

    def test_a_claude_still_asking_after_its_escape_is_no_reading_and_is_asked_again_later(self):
        host_fakes.set_mode(self.cfg, chrome_dialog="stays")
        self.probe.start_wait = 0.5
        self.assertEqual(self.probe.tick(self.now), [])
        self.assertEqual(len(host_fakes.calls(self.cfg, "chrome-escape")), 2)  # one each, however long it asks
        self.assertEqual((host_fakes.calls(self.cfg, "enter"), usage_windows(self.tmux)), ([], []))
        self.assertEqual(self.probe.tick(self.now + usage_probe.RETRY_SECONDS - 1), [])
        later = self.now + usage_probe.RETRY_SECONDS + 1
        self.assertEqual(self.probe.tick(later), [])
        self.assertEqual(len(host_fakes.calls(self.cfg, "chrome-escape")), 4)  # a claude of its own, asked again
        host_fakes.set_mode(self.cfg)
        self.assertEqual(self.probe.tick(later + usage_probe.RETRY_SECONDS + 1), ["a", "b"])

    def test_a_notice_claude_code_closes_itself_is_closed_with_escape_and_read(self):
        # Claude Code 2.1.334 starts with one in place of its prompt box, for about 60 seconds.
        host_fakes.set_mode(self.cfg, closing_notice=True)
        with self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.probe.tick(self.now), ["a", "b"])
        self.assertEqual(self.db.get("plans", "a")["usage"]["sevenDay"]["usedPercentage"], 42.0)
        started = [call["pid"] for call in host_fakes.calls(self.cfg, "idle")]
        self.assertEqual([call["pid"] for call in host_fakes.calls(self.cfg, "notice-escape")], started)  # once each
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])
        self.assertEqual([call["draft"] for call in host_fakes.calls(self.cfg, "enter")], ["/usage", "/usage"])
        said = [line for line in logged.output if "closes itself" in line]
        self.assertEqual(len(said), 2, logged.output)
        self.assertIn("usage-a", said[0])
        self.assertNotIn("Autocompact", "".join(logged.output))

    def test_an_escape_a_dialog_wasnt_taking_yet_is_pressed_again_and_read(self):
        for shown in ({"chrome_dialog": True}, {"closing_notice": True}):
            with self.subTest(shown=shown):
                host_fakes.set_mode(self.cfg, early_escape_lost=True, **shown)
                with mock.patch.object(usage_probe, "NOTICE_EVERY", 0.6):
                    self.assertEqual(self.probe.tick(self.now + (0 if "chrome_dialog" in shown else 10 ** 6)),
                                     ["a", "b"])
                self.assertGreaterEqual(len(host_fakes.calls(self.cfg, "escape-lost")), 1)
                self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_a_notice_that_stays_is_closed_every_few_seconds_at_most_and_is_no_reading(self):
        host_fakes.set_mode(self.cfg, closing_notice="stays")
        self.probe.start_wait = 0.8
        with mock.patch.object(usage_probe, "NOTICE_EVERY", 0.3):
            self.assertEqual(self.probe.tick(self.now), [])
        escapes = len(host_fakes.calls(self.cfg, "notice-escape"))
        self.assertTrue(4 <= escapes <= 8, escapes)  # two plans, each pressed about every 0.3 s for 0.8 s
        self.assertEqual((host_fakes.calls(self.cfg, "notice-enter"), host_fakes.calls(self.cfg, "enter")), ([], []))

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
                for _ in range(2):
                    later += usage_probe.RETRY_SECONDS + 1
                    self.assertEqual(self.probe.tick(later), [])
                    self.assertEqual(usage_windows(self.tmux), [])  # a failed start is closed, and the next is anew
        self.assertEqual(len(host_fakes.calls(self.cfg, "idle")), 8)
        for typed in ("enter", "escape", "dialog-answered", "chrome-escape"):
            self.assertEqual(host_fakes.calls(self.cfg, typed), [], typed)
        host_fakes.set_mode(self.cfg)
        self.assertEqual(self.probe.tick(later + usage_probe.RETRY_SECONDS + 1), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
