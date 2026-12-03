"""What Relay Host does for people setting it up themselves: pairing another Mac with a one-time link, the devices
paired and revoking one, publishing the API over Tailscale, keeping the Mac awake, removing an account, browsing for
folders, and installing under a LaunchAgent of another name."""
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import plistlib
import secrets
import stat
import sys
import textwrap
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, access, cli, launchagent, pairing  # noqa: E402
from Host.api import APIServer  # noqa: E402
from Host.config import HostConfig, load  # noqa: E402
from Host.daemon import HostApp  # noqa: E402
from Host.devices import ensure_local  # noqa: E402
from Host.power import KeepAwake  # noqa: E402

MACHINE = {"name": "Test Mac mini", "model": "Mac mini"}
ADDRESS = "https://mini.tailnet.ts.net"


def fake_tailscale(folder: Path, scenario: dict) -> Path:
    """A Tailscale CLI that answers status and serve status from `scenario`, and records serve's arguments."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "scenario.json").write_text(json.dumps(scenario))
    script = folder / "tailscale"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys, time
        scenario = json.load(open({str(folder / 'scenario.json')!r}))
        args = sys.argv[1:]
        if not os.environ.get("TERM"):  # as Tailscale.app's binary does, run with no terminal
            print("The Tailscale GUI failed to start: The operation couldn't be completed.")
            sys.exit(1)
        if args[:2] == ["status", "--json"]:
            print(json.dumps(scenario["status"]))
        elif args[:3] == ["serve", "status", "--json"]:
            print(json.dumps(scenario.get("serve") or {{}}))
        elif args[:1] == ["serve"]:
            open({str(folder / 'served')!r}, "w").write(" ".join(args))
            if scenario.get("serve_waits"):
                print("Serve is not enabled on your tailnet.", flush=True)
                print("To enable, visit:", flush=True)
                print("   https://login.tailscale.com/f/serve?node=abc123", flush=True)
                time.sleep(30)
            if scenario.get("serve_fails"):
                print("error: something broke", file=sys.stderr)
                sys.exit(1)
            scenario["serve"] = {{"Web": {{"mini.tailnet.ts.net:443": {{"Handlers": {{"/": {{
                "Proxy": args[-1]}}}}}}}}}}
            json.dump(scenario, open({str(folder / 'scenario.json')!r}, "w"))
        else:
            sys.exit(2)
        """))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def running(dns="mini.tailnet.ts.net.", certs=True) -> dict:
    return {"BackendState": "Running", "Self": {"DNSName": dns}, "CertDomains": ["mini.tailnet.ts.net"] if certs else []}


class HostCase(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self, heartbeat=0.3, poll_interval=0.05)
        self.app = HostApp(self.cfg)
        self.db = self.app.db
        self.token = secrets.token_urlsafe(32)
        self.db.upsert("devices", {"id": "macbook", "name": "MacBook", "created": time.time(),
                                   "token_hash": hashlib.sha256(self.token.encode()).hexdigest()})
        machine = mock.patch.object(access, "machine", return_value=dict(MACHINE))
        machine.start()
        self.addCleanup(machine.stop)

    def serve(self):
        self.server = APIServer(self.app, port=0, heartbeat=0.3, poll=0.05)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.port = self.server.server_address[1]

    def request(self, method, path, body=None, token="default"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(conn.close)
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {self.token if token == 'default' else token}"
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        data = response.read()
        return response.status, (json.loads(data) if data else None)

    def events(self, kind):
        return [e for e in self.db.events_after(0, 10000) if e["type"] == kind]


class PairingTests(HostCase):
    def test_a_link_carries_the_address_a_one_time_code_and_the_macs_name(self):
        made = self.app.pairings.create(ADDRESS, "Test Mac mini", now=1000.0)
        self.assertEqual(made["expiresAt"], 1000.0 + pairing.PAIRING_SECONDS)
        self.assertTrue(made["link"].startswith("relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net&code="))
        self.assertIn("&name=Test%20Mac%20mini", made["link"])
        self.assertIn(made["code"], made["link"])
        # The host keeps only the code's hash.
        stored = self.db.conn().execute("SELECT code_hash FROM pairings").fetchall()
        self.assertEqual([row[0] for row in stored], [pairing.code_hash(made["code"])])
        self.assertIsNone(self.app.pairings.create(None, "Test Mac mini")["link"])

    def test_a_code_pairs_one_device_once(self):
        code = self.app.pairings.create(ADDRESS, "Mini", now=1000.0)["code"]
        paired = self.app.pairings.redeem(code, "  Charles's   MacBook Pro ", now=1001.0)
        self.assertEqual(paired["device"]["name"], "Charles's MacBook Pro")
        row = self.db.get("devices", paired["device"]["id"])
        self.assertEqual(row["token_hash"], hashlib.sha256(paired["token"].encode()).hexdigest())
        with self.assertRaises(HostError) as again:
            self.app.pairings.redeem(code, "Another", now=1002.0)
        self.assertEqual(again.exception.status, 401)
        self.assertEqual(len(self.app.pairings.devices()), 2)  # the MacBook and the one just paired

    def test_a_code_runs_out_after_fifteen_minutes(self):
        code = self.app.pairings.create(ADDRESS, "Mini", now=1000.0)["code"]
        with self.assertRaises(HostError) as late:
            self.app.pairings.redeem(code, "MacBook", now=1000.0 + pairing.PAIRING_SECONDS)
        self.assertEqual(late.exception.status, 410)
        self.assertIn("15 minutes", str(late.exception))

    def test_a_devices_name_is_checked(self):
        code = self.app.pairings.create(ADDRESS, "Mini")["code"]
        for name in ("", "   ", "x" * 61, "bad\x07name", None, 3):
            with self.subTest(name=name), self.assertRaises(HostError) as bad:
                self.app.pairings.redeem(code, name)
            self.assertEqual(bad.exception.status, 400)
        self.app.pairings.redeem(code, "MacBook")  # the bad tries didn't use it up

    def test_only_the_newest_links_stay_open(self):
        codes = [self.app.pairings.create(ADDRESS, "Mini", now=1000.0 + n)["code"] for n in range(pairing.MAX_OPEN + 3)]
        with self.assertRaises(HostError):
            self.app.pairings.redeem(codes[0], "Old", now=1100.0)
        self.app.pairings.redeem(codes[-1], "New", now=1100.0)


class PairingAPITests(HostCase):
    def setUp(self):
        super().setUp()
        self.serve()

    def test_pair_needs_no_token_and_its_token_works_from_then_on(self):
        code = self.app.pairings.create(ADDRESS, "Mini")["code"]
        status, body = self.request("POST", "/v1/pair", {"code": code, "device": "Studio"}, token=None)
        self.assertEqual(status, 201)
        self.assertEqual(body["host"], MACHINE)
        self.assertEqual(body["device"]["name"], "Studio")
        self.assertEqual(self.request("GET", "/v1/state", token=body["token"])[0], 200)
        self.assertEqual(self.request("POST", "/v1/pair", {"code": code, "device": "Studio"}, token=None)[0], 401)
        self.assertEqual(self.request("POST", "/v1/pair", {"code": "made-up", "device": "x"}, token=None)[0], 401)
        # Every other route still needs a token.
        self.assertEqual(self.request("POST", "/v1/pairings", {}, token=None)[0], 401)
        self.assertEqual(self.request("GET", "/v1/devices", token=None)[0], 401)

    def test_a_link_is_made_once_tailscale_publishes_the_api(self):
        with mock.patch.object(access, "status", return_value={"state": "on", "reason": None, "address": ADDRESS,
                                                               "detail": None}):
            status, body = self.request("POST", "/v1/pairings", {})
        self.assertEqual(status, 201)
        self.assertTrue(body["pairing"]["link"].startswith("relay://pair?host="))
        self.assertEqual(body["pairing"]["address"], ADDRESS)
        ready = {"state": "ready", "reason": None, "address": ADDRESS, "detail": "Relay publishes…"}
        with mock.patch.object(access, "status", return_value=ready):
            status, body = self.request("POST", "/v1/pairings", {})
        self.assertEqual((status, body["pairing"]["link"], body["access"]["state"]), (201, None, "ready"))

    def test_devices_are_listed_and_one_can_be_revoked_but_not_this_macs_or_the_askers(self):
        ensure_local(self.db, self.cfg)  # this Mac's own device, as the host makes it when it starts
        other = self.app.pairings.redeem(self.app.pairings.create(ADDRESS, "Mini")["code"], "Old laptop")
        status, body = self.request("GET", "/v1/devices")
        self.assertEqual(status, 200)
        self.assertEqual(body["you"], "macbook")
        names = {d["name"]: d for d in body["devices"]}
        self.assertEqual(set(names), {"MacBook", "This Mac", "Old laptop"})
        self.assertTrue(names["This Mac"]["local"])
        self.assertEqual(set(names["MacBook"]), {"id", "name", "created", "lastSeen", "local"})
        self.assertEqual(self.request("DELETE", "/v1/devices/local")[0], 409)
        self.assertEqual(self.request("DELETE", "/v1/devices/macbook")[0], 409)
        self.assertEqual(self.request("DELETE", "/v1/devices/nope")[0], 404)
        self.assertEqual(self.request("GET", "/v1/state", token=other["token"])[0], 200)
        self.assertEqual(self.request("DELETE", f"/v1/devices/{other['device']['id']}"), (200, {}))
        self.assertEqual(self.request("GET", "/v1/state", token=other["token"])[0], 401)


class SettingsTests(HostCase):
    def setUp(self):
        super().setUp()
        self.serve()

    def test_the_state_carries_the_settings_and_the_macs_name_and_kind(self):
        status, state = self.request("GET", "/v1/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["settings"], {"keepAwake": False, "approvals": "bypass"})
        self.assertEqual((state["host"]["name"], state["host"]["model"]), ("Test Mac mini", "Mac mini"))

    def test_keep_awake_is_changed_announced_and_checked(self):
        with mock.patch.object(self.app.awake, "sync") as sync:
            self.assertEqual(self.request("POST", "/v1/settings", {"keepAwake": True}),
                             (200, {"settings": {"keepAwake": True, "approvals": "bypass"}}))
        sync.assert_called_once_with()
        self.assertEqual([e["data"] for e in self.events("settings")],
                         [{"settings": {"keepAwake": True, "approvals": "bypass"}}])
        with mock.patch.object(self.app.awake, "sync"):
            self.request("POST", "/v1/settings", {"keepAwake": True})  # no change, no event
        self.assertEqual(len(self.events("settings")), 1)
        self.assertEqual(self.request("POST", "/v1/settings", {"keepAwake": "yes"})[0], 400)
        self.assertEqual(self.request("POST", "/v1/settings", {})[0], 400)
        # The automatic move at a usage limit stays gone.
        status, body = self.request("POST", "/v1/settings", {"autoTransfer": True})
        self.assertEqual((status, body), (400, {"error": "Relay has no setting autoTransfer."}))

    def test_keep_awake_holds_one_caffeinate_while_asked_and_a_command_holds_none(self):
        hold = KeepAwake(self.db, command=["/bin/sleep", "60"])
        self.addCleanup(hold.stop)
        hold.sync()
        self.assertFalse(hold.holding())
        self.db.set_setting("keep_awake", True)
        hold.sync()
        self.assertTrue(hold.holding())
        first = hold._process
        hold.sync()
        self.assertIs(hold._process, first)  # one at a time
        first.kill()
        first.wait()
        hold.sync()  # one that ended starts again
        self.assertTrue(hold.holding())
        self.db.set_setting("keep_awake", False)
        hold.sync()
        self.assertFalse(hold.holding())
        command = KeepAwake(self.db, holds=False, command=["/bin/sleep", "60"])
        self.db.set_setting("keep_awake", True)
        command.sync()
        self.assertFalse(command.holding())

    def test_the_daemons_caffeinate_waits_on_the_daemon(self):
        self.assertEqual(KeepAwake(self.db).command, ["/usr/bin/caffeinate", "-s", "-w", str(os.getpid())])


class RemovePlanTests(HostCase):
    def setUp(self):
        super().setUp()
        for plan_id in ("a", "b"):
            self.app.plans.add(plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}{plan_id}@example.com")
        self.app.plans.refresh()
        self.serve()

    def test_an_account_that_isnt_current_is_signed_out_and_removed(self):
        status, body = self.request("DELETE", "/v1/plans/b")
        self.assertEqual((status, body), (200, {}))
        self.assertIsNone(self.db.get("plans", "b"))
        self.assertEqual([e["data"] for e in self.events("plan.removed")], [{"plan": "b"}])
        self.assertFalse((self.cfg.plan_dir("b") / "fake-auth.json").exists())  # claude auth logout ran
        self.assertTrue(self.cfg.plan_dir("b").is_dir())  # the folder stays, so b is never used again
        self.assertEqual(self.app.plans.free_id(), "c")
        self.assertEqual([p["id"] for p in self.request("GET", "/v1/state")[1]["plans"]], ["a"])

    def test_the_current_account_an_unknown_one_or_one_mid_move_stays(self):
        status, body = self.request("DELETE", "/v1/plans/a")
        self.assertEqual(status, 409)
        self.assertIn("Switch to another account", body["error"])
        self.assertEqual(self.request("DELETE", "/v1/plans/zz")[0], 404)
        moving = {"id": "t1", "target": "b", "phase": "started", "reason": "button", "relaunch": False}
        with mock.patch.object(self.app.transfer, "under_way", return_value=moving):
            self.assertEqual(self.request("DELETE", "/v1/plans/b")[0], 409)
        self.assertIsNotNone(self.db.get("plans", "b"))

    def test_nothing_writes_a_removed_accounts_row_back(self):
        self.app.plans.remove("b")
        before = self.db.last_seq()
        usage = {"fiveHour": {"usedPercentage": 5.0, "resetsAt": None}, "sevenDay": None, "observedAt": time.time()}
        self.app.usage._store("b", dict(usage), time.time())
        self.app.plans.emit("b")
        self.app.plans.cool("b")
        self.app.plans.refresh()
        self.assertIsNone(self.db.get("plans", "b"))
        about_b = [e for e in self.db.events_after(before, 100)
                   if e["data"].get("plan") == "b" or (isinstance(e["data"].get("plan"), dict)
                                                       and e["data"]["plan"].get("id") == "b")]
        self.assertEqual(about_b, [])
        self.assertFalse(self.db.update("plans", {"id": "b", "usage": usage}))
        self.assertTrue(self.db.update("plans", {"id": "a", "usage": usage}))


class ProjectsTests(HostCase):
    def setUp(self):
        super().setUp()
        self.serve()

    def test_any_folder_can_be_browsed_with_the_folder_above_it(self):
        code = self.cfg.test_tmp / "elsewhere" / "code"
        for name in ("app", "site", ".git"):
            (code / name).mkdir(parents=True)
        (code / "notes.md").write_text("")
        status, body = self.request("GET", "/v1/projects?path=" + str(code))
        self.assertEqual(status, 200)
        self.assertEqual(body, {"root": str(code), "parent": str(code.parent),
                                "projects": [{"name": "app", "path": str(code / "app")},
                                             {"name": "site", "path": str(code / "site")}]})
        self.assertEqual(self.request("GET", "/v1/projects?path=relative/folder")[0], 400)
        self.assertEqual(self.request("GET", "/v1/projects?path=" + str(code / "missing"))[0], 404)

    def test_a_projects_folder_that_isnt_set_is_found_where_people_keep_code(self):
        home = self.cfg.test_tmp / "home-of-someone"
        (home / "Code" / "thing").mkdir(parents=True)
        (home / "Projects").mkdir()
        with mock.patch.object(Path, "home", return_value=home):
            unset = HostConfig(self.cfg.test_tmp / "unset-root")
            self.assertEqual(unset.projects_home(), home / "Code")
            (home / "Code" / "thing").rmdir()
            (home / "Code").rmdir()
            self.assertEqual(unset.projects_home(), home / "Projects")
            (home / "Projects").rmdir()
            self.assertEqual(unset.projects_home(), home)
            (home / "Developer").mkdir()
            self.assertEqual(unset.projects_home(), home / "Developer")
        # One set by RELAY_HOST_PROJECTS stands, whether or not it's there.
        self.assertEqual(load({"RELAY_HOST_PROJECTS": "/nowhere/at/all"}).projects_home(), Path("/nowhere/at/all"))


class AccessTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        import shutil
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def status_with(self, scenario):
        cli_path = fake_tailscale(self.tmp / "ts", scenario)
        with mock.patch.object(access, "binary", return_value=str(cli_path)):
            return access.status(7788)

    def test_each_way_tailscale_can_stand(self):
        ours = {"Web": {"mini.tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:7788"}}}}}
        theirs = {"Web": {"mini.tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
        cases = [
            ({"status": running(), "serve": ours}, "on", None),
            ({"status": running(), "serve": {}}, "ready", None),
            ({"status": running(), "serve": theirs}, "unavailable", "taken"),
            ({"status": running(certs=False)}, "unavailable", "no_https"),
            ({"status": {"BackendState": "NeedsLogin"}}, "unavailable", "signed_out"),
            ({"status": {"BackendState": "Stopped"}}, "unavailable", "stopped"),
            ({"status": running(dns="")}, "unavailable", "error"),
        ]
        for scenario, state, reason in cases:
            with self.subTest(state=state, reason=reason):
                found = self.status_with(scenario)
                self.assertEqual((found["state"], found["reason"]), (state, reason))
                if state in ("on", "ready"):
                    self.assertEqual(found["address"], "https://mini.tailnet.ts.net")
                if state != "on":
                    self.assertTrue(found["detail"])
        with mock.patch.object(access, "binary", return_value=None):
            missing = access.status(7788)
        self.assertEqual((missing["state"], missing["reason"]), ("unavailable", "missing"))

    def test_tailscale_runs_as_its_cli_under_launchd_which_sets_no_terminal(self):
        ours = {"Web": {"mini.tailnet.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:7788"}}}}}
        with mock.patch.dict(os.environ):
            os.environ.pop("TERM", None)
            found = self.status_with({"status": running(), "serve": ours})
        self.assertEqual(found["state"], "on")

    def test_turning_it_on_runs_tailscale_serve_for_relays_port(self):
        cli_path = fake_tailscale(self.tmp / "ts", {"status": running(), "serve": {}})
        with mock.patch.object(access, "binary", return_value=str(cli_path)):
            after = access.enable(7788)
        self.assertEqual((after["state"], after["address"]), ("on", "https://mini.tailnet.ts.net"))
        self.assertEqual((self.tmp / "ts" / "served").read_text(), "serve --bg --https=443 http://127.0.0.1:7788")

    def test_serve_turned_off_for_the_tailnet_passes_on_tailscales_link(self):
        cli_path = fake_tailscale(self.tmp / "ts", {"status": running(), "serve": {}, "serve_waits": True})
        with mock.patch.object(access, "binary", return_value=str(cli_path)), \
                mock.patch.object(access, "SERVE_SECONDS", 1.5), self.assertRaises(HostError) as off:
            access.enable(7788)
        self.assertEqual(off.exception.status, 409)
        self.assertIn("https://login.tailscale.com/f/serve?node=abc123", str(off.exception))

    def test_what_tailscale_lacks_is_said_before_it_runs(self):
        cli_path = fake_tailscale(self.tmp / "ts", {"status": running(certs=False)})
        with mock.patch.object(access, "binary", return_value=str(cli_path)), self.assertRaises(HostError) as no:
            access.enable(7788)
        self.assertIn("HTTPS Certificates", str(no.exception))
        self.assertFalse((self.tmp / "ts" / "served").exists())


class CommandTests(HostCase):
    def test_pair_link_prints_a_link_once_tailscale_publishes_the_api(self):
        out = io.StringIO()
        on = {"state": "on", "reason": None, "address": ADDRESS, "detail": None}
        with mock.patch.object(access, "status", return_value=on):
            self.assertEqual(cli.main(["pair", "--link"], cfg=self.cfg, out=out), 0)
        self.assertIn("relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net", out.getvalue())
        out = io.StringIO()
        ready = {"state": "ready", "reason": None, "address": ADDRESS, "detail": "Relay publishes…"}
        with mock.patch.object(access, "status", return_value=ready):
            self.assertEqual(cli.main(["pair", "--link"], cfg=self.cfg, out=out), 1)
        self.assertIn("tailscale serve --bg --https=443", out.getvalue())

    def test_install_and_uninstall_under_a_label_of_its_own(self):
        cfg = host_fakes.make_host(self, label="dev.relay.host.trial")
        self.assertEqual(launchagent.plist_path(cfg).name, "dev.relay.host.trial.plist")
        agent = launchagent.agent(cfg)
        self.assertEqual((agent["Label"], agent["EnvironmentVariables"]["RELAY_HOST_LABEL"]),
                         ("dev.relay.host.trial", "dev.relay.host.trial"))
        self.assertIsNone(launchagent.installed_from(cfg))
        calls = []
        with mock.patch.object(launchagent, "launchctl", side_effect=lambda *a: calls.append(a) or
                               mock.Mock(returncode=0, stderr="")):
            launchagent.install(cfg)
            self.assertEqual(launchagent.installed_from(cfg), launchagent.REPO)
            out = io.StringIO()
            self.assertEqual(cli.main(["uninstall"], cfg=cfg, out=out), 0)
        self.assertIn("Stopped Relay Host and removed its LaunchAgent.", out.getvalue())
        self.assertFalse(launchagent.plist_path(cfg).exists())
        self.assertIn(("bootout", f"gui/{os.getuid()}/dev.relay.host.trial"), calls)
        self.assertEqual(load({"RELAY_HOST_LABEL": "x.y"}).label, "x.y")
        self.assertEqual(load({}).label, "dev.relay.host")


if __name__ == "__main__":
    unittest.main()


class ApprovalsTests(unittest.TestCase):
    """A Mac's approvals: bypass, as Relay always ran chats, or ask, where each chat keeps the mode Claude's apps
    started it in and asks there."""

    def setUp(self):
        from Host.db import HostDB
        from Host.ingest import Ingest
        from Host.plans import Plans
        from Host.sessions import Sessions
        from Host.tmux import HostTmux
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.addCleanup(self.db.close)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        self.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans, sync=Ingest(self.db, self.cfg).poll)
        self.project = self.cfg.test_tmp / "projects" / "gleam"
        self.project.mkdir(parents=True)

    def chat(self, sid, mode):
        """A chat a server ran, at rest, whose hooks last said it ran in `mode`."""
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.touch()
        t = time.time()
        self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": str(self.project), "state": "parked",
                                    "created": t, "updated": t, "last_start": t, "last_activity": t,
                                    "transcript": str(transcript), "remote": "server", "permission_mode": mode})

    def launched_mode(self, sid):
        found = lambda: [c for c in host_fakes.calls(self.cfg, "session") if c["session"] == sid]
        host_fakes.wait_until(lambda: found(), message=f"{sid} wasn't started")
        argv = found()[-1]["argv"]
        return argv[argv.index("--permission-mode") + 1]

    def test_the_settings_file_follows_the_setting_and_bypass_is_as_it_always_was(self):
        from Host import overlay
        bypass = overlay.rc_settings(self.cfg)
        self.assertEqual(overlay.approvals(self.cfg), "bypass")  # unless set
        self.assertIn("PreToolUse", bypass["hooks"])
        self.assertEqual(bypass["permissions"], {"defaultMode": "bypassPermissions"})
        self.assertEqual(list(bypass), ["hooks", "statusLine", "skipDangerousModePermissionPrompt", "permissions",
                                        "env"])  # the order Relay always wrote, so the file's bytes don't change
        self.db.set_setting("approvals", "ask")
        self.assertEqual(overlay.approvals(self.cfg), "ask")
        ask = overlay.rc_settings(self.cfg)
        self.assertEqual(list(ask), ["hooks", "statusLine", "env"])
        self.assertEqual(list(ask["hooks"]), list(overlay.RC_HOOK_EVENTS))  # reporting only: no allow hook
        self.assertEqual((ask["statusLine"], ask["env"]), (bypass["statusLine"], bypass["env"]))
        self.assertEqual(overlay.rc_settings(self.cfg, mode="bypass"), bypass)  # the release check's, always
        self.db.set_setting("approvals", "nonsense")
        self.assertEqual(overlay.approvals(self.cfg), "bypass")

    def test_servers_start_chats_in_bypass_or_in_manual_on_a_mac_that_asks(self):
        from Host import servers
        self.assertEqual(servers.server_mode("bypass"), "bypassPermissions")
        self.assertEqual(servers.server_mode("ask"), "manual")
        args = servers.server_args("same-dir", Path("/s.json"), "relay", mode="manual")
        self.assertEqual(args[args.index("--permission-mode") + 1], "manual")
        self.assertEqual(servers.server_args("same-dir", Path("/s.json"), "relay")[4], "bypassPermissions")

    def test_a_chat_brought_back_keeps_its_own_mode_on_a_mac_that_asks(self):
        from Host.sessions import resume_mode
        self.assertEqual(resume_mode("bypass", "acceptEdits"), "bypassPermissions")
        # Claude Code's hooks call Manual "default", which --permission-mode doesn't take.
        for recorded, expected in (("acceptEdits", "acceptEdits"), ("auto", "auto"), ("plan", "plan"),
                                   ("default", "manual"), ("bypassPermissions", "manual"), (None, "manual")):
            with self.subTest(recorded=recorded):
                self.assertEqual(resume_mode("ask", recorded), expected)
        self.chat("bypassed", "acceptEdits")
        self.sessions.resume("bypassed")
        self.assertEqual(self.launched_mode("bypassed"), "bypassPermissions")
        self.db.set_setting("approvals", "ask")
        self.chat("edits", "acceptEdits")
        self.sessions.resume("edits")
        self.assertEqual(self.launched_mode("edits"), "acceptEdits")
        self.chat("manual", "default")
        self.sessions.resume("manual")
        self.assertEqual(self.launched_mode("manual"), "manual")

    def test_a_change_starts_every_folder_again_on_the_file_that_goes_with_it(self):
        from Host.overlay import rc_settings_current, write_rc_settings
        app = HostApp(self.cfg)
        write_rc_settings(self.cfg)
        self.assertTrue(rc_settings_current(self.cfg))
        self.db.set_setting("approvals", "ask")
        self.assertFalse(rc_settings_current(self.cfg))
        with mock.patch.object(app.plans, "current", return_value="a"), \
                mock.patch.object(app.servers, "running", return_value=True), \
                mock.patch.object(app, "_relaunch") as relaunch:
            app.keep_settings()
        relaunch.assert_called_once_with({"settings"})
        # With no server running, the file is simply written.
        with mock.patch.object(app.servers, "running", return_value=False):
            app.keep_settings()
        self.assertTrue(rc_settings_current(self.cfg))
        self.assertNotIn("PreToolUse", json.loads(self.cfg.rc_settings.read_text())["hooks"])


class ApprovalsAPITests(HostCase):
    def setUp(self):
        super().setUp()
        self.serve()

    def test_approvals_are_bypass_or_ask_and_a_change_starts_everything_again(self):
        self.assertEqual(self.request("GET", "/v1/state")[1]["settings"], {"keepAwake": False, "approvals": "bypass"})
        started = []
        with mock.patch.object(self.app, "keep_settings", side_effect=lambda **_: started.append(True)):
            self.assertEqual(self.request("POST", "/v1/settings", {"approvals": "ask"}),
                             (200, {"settings": {"keepAwake": False, "approvals": "ask"}}))
            host_fakes.wait_until(lambda: started, message="the folders weren't started again")
            started.clear()
            self.request("POST", "/v1/settings", {"keepAwake": True})  # approvals as they were: nothing restarts
            time.sleep(0.3)
        self.assertEqual(started, [])
        self.assertEqual([e["data"]["settings"]["approvals"] for e in self.events("settings")], ["ask", "ask"])
        for bad in ("auto", True, ""):
            with self.subTest(bad=bad):
                status, body = self.request("POST", "/v1/settings", {"approvals": bad})
                self.assertEqual((status, body), (400, {"error": "approvals is one of: bypass, ask."}))
