import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, db as hostdb, plans as hostplans  # noqa: E402

FUTURE = time.time() + 3600


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class PlansTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = hostdb.HostDB(self.cfg.db_path)
        self.plans = hostplans.Plans(self.db, self.cfg)

    def plan_events(self):
        return [e["data"]["plan"] for e in self.db.events_after(0, 10000) if e["type"] == "plan.status"]

    def test_add_creates_a_linked_profile(self):
        path = self.plans.add("a", "charles.liu0309")
        self.assertEqual(path, self.cfg.store_root / "profiles" / "a")
        for name in ("projects", "skills", "CLAUDE.md", "settings.json"):
            with self.subTest(name=name):
                self.assertTrue((path / name).is_symlink())
                self.assertEqual((path / name).resolve(), (self.cfg.shared_home / name).resolve())
        config = json.loads((path / ".claude.json").read_text())
        self.assertTrue(config["hasCompletedOnboarding"])
        # Claude Code 2.1.330 asks nothing at a resume once this is set, as when you choose not to be asked again:
        # "Resume this conversation?", and the offers shown with it, would take what Relay types.
        self.assertIs(config["resumeReturnDismissed"], True)
        row = self.db.get("plans", "a")
        self.assertEqual((row["label"], row["priority"], row["config"]), ("charles.liu0309", 0, str(path)))
        self.assertEqual(self.plans.current(), "a")  # the first plan becomes current
        self.plans.add("b", "work")
        self.assertEqual(self.db.get("plans", "b")["priority"], 1)  # each new plan comes last
        self.assertEqual(self.plans.current(), "a")
        self.plans.add("a", "personal")  # adding again keeps its place
        self.assertEqual((self.db.get("plans", "a")["label"], self.db.get("plans", "a")["priority"]), ("personal", 0))
        self.assertEqual([p["id"] for p in self.plan_events()][:2], ["a", "b"])
        with self.assertRaises(HostError):
            self.plans.add("../escape", "bad")

    def test_every_launch_turns_claude_codes_own_updater_off(self):
        # A pinned copy that updated itself would update Charles's own install, and run untested releases.
        argv = hostplans.claude_command(self.cfg, self.cfg.plan_dir("a"), ["remote-control"])
        binary = argv.index(self.cfg.claude())
        self.assertEqual(argv[:2], ["/usr/bin/env", "-i"])
        self.assertIn("DISABLE_AUTOUPDATER=1", argv[2:binary])
        self.assertEqual(argv[binary:], [self.cfg.claude(), "remote-control"])

    def test_create_picks_the_first_free_id(self):
        self.plans.add("a", "personal")
        self.assertEqual(self.plans.create("work"), "b")
        self.assertEqual((self.db.get("plans", "b")["label"], self.db.get("plans", "b")["priority"]), ("work", 1))
        # A folder left by an earlier plan still holds that plan's sign-in, so its ID isn't reused.
        self.cfg.plan_dir("c").mkdir(parents=True)
        self.assertEqual(self.plans.create("studio"), "d")

    def test_list_reports_each_plans_signin(self):
        self.plans.add("a", "A")
        self.plans.add("b", "B")
        host_fakes.sign_in(self.cfg, "a")
        listed = {p["id"]: p for p in self.plans.list()}
        self.assertEqual({k: listed["a"][k] for k in ("loggedIn", "email", "subscriptionType", "loginExpiresAt")},
                         {"loggedIn": True, "email": "charles@example.com", "subscriptionType": "max",
                          "loginExpiresAt": "2026-12-18T19:35:26.664Z"})
        self.assertFalse(listed["b"]["loggedIn"])
        (status_call,) = [c for c in host_fakes.calls(self.cfg, "auth-status")
                          if c["env"]["CLAUDE_CONFIG_DIR"] == str(self.cfg.plan_dir("a"))]
        self.assertEqual(status_call["argv"], ["auth", "status", "--json"])
        plan = self.plans.plan_object(self.db.get("plans", "a"))
        self.assertEqual({k: plan[k] for k in ("id", "label", "priority", "current", "signedIn", "emailMasked",
                                               "subscription", "status", "usage")},
                         {"id": "a", "label": "A", "priority": 0, "current": True, "signedIn": True,
                          "emailMasked": "ch•••@example.com", "subscription": "max", "status": "ok", "usage": None})
        self.assertAlmostEqual(plan["loginExpiresAt"], 1797622526.664, places=2)
        self.assertEqual(self.plans.plan_object(self.db.get("plans", "b"))["status"], "signed_out")

    def test_each_plans_sign_in_is_read_side_by_side_and_recorded_in_turn(self):   # /simplify D9
        for plan_id in ("a", "b", "c"):
            self.plans.add(plan_id, plan_id.upper())

        def slow(plan_dir):
            time.sleep(0.5)  # auth status on a busy mini
            return {"loggedIn": True, "authMethod": "claude.ai", "email": f"{Path(plan_dir).name}@example.com"}
        recorded, update = [], self.db.update

        def recording(table, row):
            if "auth" in row:
                recorded.append((threading.get_ident(), row["id"]))
            return update(table, row)
        # A sign-in is recorded only on a plan that's there (HostDB.update), so one removed meanwhile stays gone.
        with mock.patch.object(self.plans, "auth_status", side_effect=slow), \
                mock.patch.object(self.db, "update", side_effect=recording):
            began = time.monotonic()
            self.plans.refresh()
            self.assertLess(time.monotonic() - began, 1.2)  # not one after another
        self.assertEqual(recorded, [(threading.get_ident(), plan) for plan in ("a", "b", "c")])
        self.assertEqual([self.db.get("plans", p)["auth"]["email"] for p in "abc"],
                         ["a@example.com", "b@example.com", "c@example.com"])

    def test_a_sign_in_that_cant_be_read_keeps_the_last_one_read(self):   # E10 (hunt 2B m3)
        for plan_id in ("a", "b"):
            self.plans.add(plan_id, plan_id.upper())
        host_fakes.sign_in(self.cfg, "a")
        self.plans.refresh("a")
        good = self.db.get("plans", "a")["auth"]
        events = len(self.plan_events())
        host_fakes.set_mode(self.cfg, auth_fails=True)  # a read cut short on a busy mini, say
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.plans.refresh()
        self.assertIn("couldn't read plan a's sign-in, so its last one stands", logged.output[0])
        auth = self.db.get("plans", "a")["auth"]
        self.assertEqual({k: auth[k] for k in good}, good)  # the sign-in it last read stands, with when it read it
        self.assertTrue(auth["error"].startswith("JSONDecodeError"))
        self.assertGreaterEqual(auth["errorAt"], good["checkedAt"])
        self.assertEqual(self.plans.status(self.db.get("plans", "a")), "ok")
        self.assertEqual([p["status"] for p in self.plan_events()[events:] if p["id"] == "a"], ["ok"])
        # A plan never read has nothing to keep, so it can't be confirmed signed in.
        self.assertEqual(self.plans.status(self.db.get("plans", "b")), "signed_out")
        host_fakes.set_mode(self.cfg)  # a read that works clears the note
        self.plans.refresh("a")
        auth = self.db.get("plans", "a")["auth"]
        self.assertEqual((auth["loggedIn"], "error" in auth, "errorAt" in auth), (True, False, False))

    def test_current_plan_round_trips(self):
        self.assertIsNone(self.plans.current())
        self.plans.add("a", "A")
        self.plans.add("b", "B")
        self.plans.set_current("b")
        self.assertEqual(self.plans.current(), "b")
        self.assertEqual(self.db.setting("current_plan"), "b")
        flags = {p["id"]: p["current"] for p in self.plans.objects()}
        self.assertEqual(flags, {"a": False, "b": True})
        changed = [(p["id"], p["current"]) for p in self.plan_events()[-2:]]
        self.assertEqual(sorted(changed), [("a", False), ("b", True)])
        with self.assertRaises(HostError):
            self.plans.set_current("nope")
        self.assertEqual(hostplans.Plans(self.db, self.cfg).current(), "b")

    def test_trust_seeds_the_project(self):
        plan_dir = self.plans.add("a", "A")
        project = self.cfg.test_tmp / "projects" / "gleam"
        project.mkdir(parents=True)
        config = plan_dir / ".claude.json"
        config.write_text(json.dumps({"theme": "dark", "projects": {"/elsewhere": {"x": 1}}}))
        self.plans.trust(plan_dir, project)
        data = json.loads(config.read_text())
        self.assertTrue(data["projects"][str(project.resolve())]["hasTrustDialogAccepted"])
        self.assertEqual((data["theme"], data["projects"]["/elsewhere"]), ("dark", {"x": 1}))
        self.assertTrue(data["hasCompletedOnboarding"])
        self.assertIs(data["resumeReturnDismissed"], True)  # set again wherever a project is trusted
        self.assertFalse(Path(str(config) + ".lock").exists())  # Claude Code's lock, taken and given back

    def test_signin_reads_the_url_from_the_window(self):
        self.plans.add("a", "A")
        url = self.plans.signin_start("a")
        self.assertEqual(url, "https://claude.ai/oauth/authorize?code=true&client_id=fake&state=a")
        (login,) = host_fakes.calls(self.cfg, "auth-login")
        self.assertEqual(login["argv"], ["auth", "login", "--claudeai"])
        self.assertEqual(login["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        self.assertTrue(self.plans.tmux.alive("login-a"))
        status = self.plans.signin_code("a", "good-code")
        self.assertTrue(status["signedIn"])
        self.assertEqual(status["plan"]["status"], "ok")
        self.assertEqual([c["code"] for c in host_fakes.calls(self.cfg, "auth-code")], ["good-code"])
        self.assertFalse(self.plans.tmux.alive("login-a"))
        self.assertTrue(self.plans.signin_status("a")["signedIn"])
        # A wrong code leaves the plan signed out, and starting again replaces the old window.
        self.plans.add("b", "B")
        self.plans.signin_start("b")
        self.plans.signin_start("b")
        names = self.plans.tmux._run("list-windows", "-t", "=relay", "-F", "#{window_name}").stdout.split()
        self.assertEqual(names.count("login-b"), 1)
        self.assertFalse(self.plans.signin_code("b", "wrong")["signedIn"])
        with self.assertRaises(HostError):
            self.plans.signin_code("b", "too late")  # its window has ended


class WordsTests(unittest.TestCase):
    def test_a_count_is_whole_and_plural_unless_its_one(self):   # /simplify B5
        self.assertEqual(hostplans.plural(1, "minute"), "1 minute")
        self.assertEqual(hostplans.plural(4, "minute"), "4 minutes")
        self.assertEqual(hostplans.plural(5.0, "minute"), "5 minutes")
        self.assertEqual(hostplans.plural(0, "other"), "0 others")

    def test_how_soon_is_in_whole_minutes_rounded_up(self):   # /simplify B5
        self.assertEqual(hostplans.in_about(1), "in about 1 minute")
        self.assertEqual(hostplans.in_about(60), "in about 1 minute")
        self.assertEqual(hostplans.in_about(61), "in about 2 minutes")
        self.assertEqual(hostplans.in_about(599.5), "in about 10 minutes")

    def test_how_long_ago_reads_in_its_largest_whole_unit(self):
        self.assertEqual(hostplans.ago(1000.0, now=1030.0), "just now")
        self.assertEqual(hostplans.ago(1000.0, now=1060.0), "1 minute ago")
        self.assertEqual(hostplans.ago(1000.0, now=1000.0 + 2 * 3600 + 59), "2 hours ago")
        self.assertEqual(hostplans.ago(1000.0, now=1000.0 + 3 * 86400), "3 days ago")


if __name__ == "__main__":
    unittest.main()
