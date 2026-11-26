import json
import os
from pathlib import Path
import shutil
import sys
import time
import unittest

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
        self.assertTrue(json.loads((path / ".claude.json").read_text())["hasCompletedOnboarding"])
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

    def test_next_with_room_skips_limited_signed_out_and_cooling(self):
        for plan_id in "abcd":
            self.plans.add(plan_id, plan_id.upper())
            if plan_id != "c":
                host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}@example.com")
        self.plans.refresh()
        self.db.upsert("plans", {"id": "a", "usage": {"fiveHour": {"usedPercentage": 100.0, "resetsAt": FUTURE},
                                                       "sevenDay": None, "observedAt": time.time()}})
        self.plans.cool("b")  # a transfer to b just failed
        statuses = {p: self.plans.plan_object(self.db.get("plans", p))["status"] for p in "abcd"}
        self.assertEqual(statuses, {"a": "limited", "b": "cooling", "c": "signed_out", "d": "ok"})
        self.assertEqual(self.plans.next_with_room(), "d")
        self.assertIsNone(self.plans.next_with_room(exclude="d"))
        # A window at 100% that has since reset doesn't count, and a cooldown ends after two minutes.
        self.db.upsert("plans", {"id": "a", "usage": {"fiveHour": {"usedPercentage": 100.0, "resetsAt": 1.0},
                                                       "sevenDay": {"usedPercentage": 20.0, "resetsAt": FUTURE},
                                                       "observedAt": time.time()}})
        self.assertEqual(self.plans.next_with_room(), "a")
        self.assertEqual(self.plans.next_with_room(exclude={"a", "d"}), None)
        self.db.upsert("plans", {"id": "b", "cooldown_until": time.time() - 1})
        self.assertEqual(self.plans.next_with_room(exclude={"a"}), "b")
        # A rate_limit failure marks a plan limited until its time passes, whatever the windows say.
        self.db.upsert("plans", {"id": "d", "usage": {"fiveHour": None, "sevenDay": None, "observedAt": None,
                                                       "limitedUntil": FUTURE}})
        self.assertEqual(self.plans.plan_object(self.db.get("plans", "d"))["status"], "limited")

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


if __name__ == "__main__":
    unittest.main()
