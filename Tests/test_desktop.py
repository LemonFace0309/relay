import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from desktop import DesktopStore, guard_prompt
from storage import RelayError, atomic_json, read_json


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.default = self.base / "claude"
        self.default.mkdir()
        self.original = self.base / "desktop-original"
        self.original.mkdir()
        self.account_uuid = str(uuid.uuid4())
        atomic_json(self.original / "config.json", {"lastKnownAccountUuid": self.account_uuid})
        atomic_json(self.base / ".claude.json", {"oauthAccount": {"accountUuid": self.account_uuid,
            "emailAddress": "a@example.test", "planDisplayName": "Max"}})
        self.store = DesktopStore(self.base / "relay", self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            self.store.initialize_desktop()
        self.target = self.store.add_desktop_account()
        target_uuid = str(uuid.uuid4())
        self.store.mutate(lambda s: [a.update(loggedIn=True, desktopAccountUuid=target_uuid, desktopObserved=True)
            for a in s["accounts"] if a["id"] == self.target["id"]])
        self.store.mutate(lambda s: [a.update(desktopPid=os.getpid()) for a in s["accounts"] if a["id"] == self.target["id"]])
        self.target = self.store.account(self.target["id"])
        self.cli_id = str(uuid.uuid4())
        self.message_uuid = str(uuid.uuid4())
        self.native_id = "local_" + str(uuid.uuid4())
        self.transcript = self.default / "projects" / "project" / (self.cli_id + ".jsonl")
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text(json.dumps({"type": "user", "sessionId": self.cli_id,
            "uuid": self.message_uuid, "promptId": str(uuid.uuid4()), "message": {"content": "hello"}}) + "\n")
        record = self.original / "claude-code-sessions" / self.account_uuid / str(uuid.uuid4()) / (self.native_id + ".json")
        atomic_json(record, {"sessionId": self.native_id, "cliSessionId": self.cli_id,
            "cwd": str(self.base), "model": "sonnet", "permissionMode": "plan"})
        self.source_record = record
        self.store.mutate(lambda s: [a.update(selectedSessionId=self.native_id) for a in s["accounts"] if a["id"] == "default"])
        self.store.install_guard()

    def tearDown(self):
        self.temp.cleanup()

    def prepare(self):
        with patch("desktop.desktop_version", return_value="5.11492.5"):
            return self.store.prepare_handoff("default", self.target["id"])["handoff"]

    def import_target_fixture(self, transaction):
        path = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"] / str(uuid.uuid4()) / (transaction["nativeSessionId"] + ".json")
        atomic_json(path, {"sessionId": transaction["nativeSessionId"], "cliSessionId": self.cli_id,
            "cwd": transaction["cwd"], "model": transaction.get("model"), "effort": transaction.get("effort"),
            "permissionMode": transaction.get("permissionMode")})
        return path

    def test_separate_official_profiles_share_memory_without_copying_auth(self):
        self.assertNotEqual(self.target["desktopProfileDir"], str(self.original))
        self.assertTrue((Path(self.target["configDir"]) / "projects").is_symlink())
        self.assertFalse((Path(self.target["desktopProfileDir"]) / "config.json").exists())
        self.assertNotIn("oauthAccount", read_json(Path(self.target["configDir"]) / ".claude.json", {}))

    def test_guard_preserves_existing_hooks_and_is_idempotent(self):
        settings = read_json(self.default / "settings.json", {})
        count = len(settings["hooks"]["UserPromptSubmit"])
        self.store.install_guard()
        self.assertEqual(len(read_json(self.default / "settings.json", {})["hooks"]["UserPromptSubmit"]), count)

    def test_preflight_checks_idle_without_creating_a_handoff(self):
        before = self.store.state()
        with patch.object(self.store, 'live_cli', return_value=None) as checking:
            self.store.preflight_handoff('default', self.target['id'])
        checking.assert_called_once()
        self.assertFalse(self.store.guard_path.exists())
        self.assertEqual(self.store.state(), before)

    def test_provisioning_failure_returns_the_created_account_for_repair(self):
        count = len(self.store.state()['accounts'])
        with patch('shared_tools.provision_account', side_effect=RelayError('temporary config conflict')):
            account = self.store.add_desktop_account()
        self.assertEqual(len(self.store.state()['accounts']), count + 1)
        self.assertIsNotNone(self.store.account(account['id']))
        self.assertTrue(account['toolSetupIssue'])

    def test_preflight_leaves_a_busy_session_untouched(self):
        with patch.object(self.store, 'live_cli', side_effect=RelayError('Still working', retryable=True)):
            with self.assertRaises(RelayError) as caught:
                self.store.preflight_handoff('default', self.target['id'])
        self.assertTrue(caught.exception.retryable)
        self.assertFalse(self.store.guard_path.exists())

    def fake_engine(self, cli_id=None, status="idle", entrypoint="claude-desktop"):
        """A real process whose command ends in /claude, shaped like Claude Code's session record.

        Like a real engine it is not this process's child (launchd adopts it), so a
        stopped engine disappears instead of lingering as a zombie.
        """
        import subprocess
        binary = self.base / "bin" / "claude"
        if not binary.exists():
            # A copied system binary is killed at launch, so build a tiny native stand-in.
            binary.parent.mkdir(exist_ok=True)
            subprocess.run(["/usr/bin/cc", "-x", "c", "-o", str(binary), "-"], check=True,
                           input="#include <unistd.h>\nint main(void){sleep(30);return 0;}\n", text=True)
        pid = int(subprocess.run(["/bin/sh", "-c", '"$0" >/dev/null 2>&1 & echo $!', str(binary)],
                                 capture_output=True, text=True, check=True).stdout)

        def stop():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(stop)
        started = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="],
            env=dict(os.environ, TZ="UTC", LC_ALL="C"), capture_output=True, text=True).stdout.strip()
        return {"pid": pid, "procStart": started, "status": status,
                "sessionId": cli_id or self.cli_id, "entrypoint": entrypoint}

    def saved_conversation(self, title, **fields):
        """A conversation saved in the source account, with its own CLI session."""
        cli_id, native_id = str(uuid.uuid4()), "local_" + str(uuid.uuid4())
        atomic_json(self.original / "claude-code-sessions" / self.account_uuid / str(uuid.uuid4()) / (native_id + ".json"),
                    dict({"sessionId": native_id, "cliSessionId": cli_id, "cwd": str(self.base), "title": title}, **fields))
        return cli_id

    def engine_in(self, config, cli_id, status="idle", entrypoint="claude-desktop"):
        engine = self.fake_engine(cli_id, status, entrypoint)
        atomic_json(Path(config) / "sessions" / (str(engine["pid"]) + ".json"), engine)
        return engine

    def guard(self, cli_id, **fields):
        path = self.store.root / "conversation-guards" / (cli_id + ".json")
        atomic_json(path, fields)
        return path

    def nothing_on_screen(self):
        self.store.mutate(lambda s: [a.update(selectedSessionId=None) for a in s["accounts"] if a["id"] == "default"])

    def test_switch_stops_replying_and_working_conversations_and_lists_them_as_paused(self):
        # Charles, 24 Nov 2026: "Literally pause an active conversations and move EVERYTHING to the other subscription."
        from storage import process_alive
        quiet, replying, building = (self.saved_conversation(t) for t in ("Quiet", "Replying", "Building"))
        engines = [self.engine_in(self.default, quiet), self.engine_in(self.default, replying, status="busy"),
                   self.engine_in(self.default, building)]
        work = lambda pid, session_id, **_: {"commands": int(pid == engines[2]["pid"]), "openTasks": 0, "recentTasks": 0}
        with patch("desktop.running_work", side_effect=work):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertEqual([process_alive(e["pid"]) for e in engines], [False, False, False])
        self.assertTrue({"Quiet", "Replying", "Building"} <= set(result["moved"]))
        self.assertEqual((result["paused"], result["kept"]), (["Replying"], []))
        for cli_id in (quiet, replying, building):
            self.assertEqual(read_json(self.store.root / "conversation-guards" / (cli_id + ".json"))["permittedConfig"],
                             self.target["configDir"])
        self.assertEqual(self.store.state()["preferredAccountId"], self.target["id"])


    def test_switch_points_owner_records_at_destination(self):
        source_config = self.store.account("default")["configDir"]
        finished = self.saved_conversation("Finished earlier")
        undone = self.saved_conversation("Cancelled earlier")
        self.guard(finished, phase="complete", permittedConfig=source_config, source=self.target["id"], target="default")
        self.guard(undone, phase="cancelled", permittedConfig=source_config, source="default", target=self.target["id"])
        atomic_json(self.store.guard_path, {"id": "old", "phase": "cancelled", "sessionId": undone,
                                            "permittedConfig": source_config, "source": "default", "target": self.target["id"]})
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            result = self.store.switch_accounts("default", self.target["id"])
        for cli_id in (finished, undone):
            record = read_json(self.store.root / "conversation-guards" / (cli_id + ".json"))
            self.assertEqual((record["phase"], record["permittedConfig"]), ("complete", self.target["configDir"]))
        journal = read_json(self.store.guard_path)
        self.assertEqual((journal["phase"], journal["permittedConfig"]), ("complete", self.target["configDir"]))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": undone}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": source_config}):
            self.assertIn("other Claude account", guard_prompt(self.store, {"session_id": undone}))
        self.assertEqual(result["owners"], 3)  # the two earlier ones and the one on screen

    def test_switch_stops_stale_idle_destination_copies(self):
        from storage import process_alive
        shared = self.saved_conversation("Shared")
        source = self.engine_in(self.default, shared)
        stale = self.engine_in(self.target["configDir"], shared)
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(source["pid"]))
        self.assertFalse(process_alive(stale["pid"]))

    def test_switch_leaves_destination_owned_and_preparing_records_alone(self):
        mine = self.saved_conversation("Already moved")
        path = self.guard(mine, phase="complete", permittedConfig=self.target["configDir"], source="default",
                          target=self.target["id"])
        before = path.read_bytes()
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            self.store.switch_accounts("default", self.target["id"])
        self.assertEqual(path.read_bytes(), before)
        atomic_json(self.store.guard_path, {"id": "other", "phase": "preparing", "sessionId": str(uuid.uuid4())})
        with self.assertRaises(RelayError):
            self.store.switch_accounts("default", self.target["id"])

    def test_switch_moves_the_conversation_on_screen_without_an_engine(self):
        result = self.store.switch_accounts("default", self.target["id"])
        journal = read_json(self.store.guard_path)
        self.assertEqual((journal["phase"], journal["sessionId"], journal["source"], journal["target"]),
                         ("complete", self.cli_id, "default", self.target["id"]))
        self.assertEqual((journal["nativeSessionId"], journal["sourceNativeSessionId"], journal["model"],
                          journal["permissionMode"]), ("local_" + self.cli_id, self.native_id, "sonnet", "plan"))
        record = read_json(self.store.root / "conversation-guards" / (self.cli_id + ".json"))
        self.assertEqual((record["phase"], record["permittedConfig"]), ("complete", self.target["configDir"]))
        self.assertEqual(self.store.state()["workspace"]["cliSessionId"], self.cli_id)
        self.assertEqual(result["moved"], [self.base.name])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.store.account("default")["configDir"]}):
            self.assertIn("other Claude account", guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_switch_opens_the_destination_copy_it_already_has(self):
        existing = "local_" + str(uuid.uuid4())
        atomic_json(Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"]
                    / str(uuid.uuid4()) / (existing + ".json"),
                    {"sessionId": existing, "cliSessionId": self.cli_id, "cwd": str(self.base)})
        self.store.switch_accounts("default", self.target["id"])
        self.assertEqual(read_json(self.store.guard_path)["nativeSessionId"], existing)

    def test_switch_stops_destination_copies_whatever_they_are_doing(self):
        from storage import process_alive
        shared = self.saved_conversation("Shared")
        self.engine_in(self.default, shared)
        replying_copy = self.engine_in(self.target["configDir"], shared, status="busy")
        self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(replying_copy["pid"]))

    def test_import_status_reads_the_finished_switch(self):
        self.store.switch_accounts("default", self.target["id"])
        journal = read_json(self.store.guard_path)
        self.assertFalse(self.store.import_status(journal["id"])["handoff"]["importReady"])
        destination = self.import_target_fixture(journal)
        status = self.store.import_status(journal["id"])["handoff"]
        self.assertEqual((status["importReady"], status["settingsReady"]), (True, True))
        atomic_json(destination, dict(read_json(destination), permissionMode="acceptEdits"))
        self.assertEqual(self.store.import_status(journal["id"])["handoff"]["settingsMismatch"], ["permissionMode"])

    def test_switch_turns_automatic_switching_back_on_after_a_failure_pause(self):
        self.store.mutate(lambda s: s.update(automaticSwitching=False, automaticSwitchingPaused=True))
        self.store.switch_accounts("default", self.target["id"])
        state = self.store.state()
        self.assertTrue(state["automaticSwitching"])
        self.assertNotIn("automaticSwitchingPaused", state)

    def test_reload_blockers_lists_busy_and_working_conversations(self):
        config = self.store.account("default")["configDir"]
        replying, building, quiet = (self.saved_conversation(t) for t in ("Replying", "Building", "Quiet"))
        self.engine_in(config, replying, status="busy")
        working = self.engine_in(config, building)
        self.engine_in(config, quiet)
        work = lambda pid, session_id, **_: {"commands": int(pid == working["pid"]), "openTasks": 0, "recentTasks": 0}
        with patch("desktop.running_work", side_effect=work):
            self.assertEqual(sorted(self.store.reload_blockers("default")), ["Building", "Replying"])
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            self.assertEqual(self.store.reload_blockers(self.target["id"]), [])

    IDLE = {"commands": 0, "openTasks": 0, "recentTasks": 0}

    def test_switch_never_stops_an_engine_whose_record_changed(self):
        from storage import process_alive
        one = self.engine_in(self.default, self.saved_conversation("First"))
        two = self.engine_in(self.default, self.saved_conversation("Second"))
        changed, real_kill = [], os.kill

        def kill(pid, sig):
            if sig == signal.SIGTERM and not changed:  # Claude restarts the other engine meanwhile.
                other = two if pid == one["pid"] else one
                atomic_json(Path(self.default) / "sessions" / (str(other["pid"]) + ".json"),
                            dict(other, procStart="Mon Jan  1 00:00:00 2001"))
                changed.append(other)
            return real_kill(pid, sig)
        with patch("desktop.os.kill", side_effect=kill):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(changed[0]["pid"]))
        self.assertIn("Claude restarted it", [k["reason"] for k in result["kept"]])
        self.assertFalse((self.store.root / "conversation-guards" / (changed[0]["sessionId"] + ".json")).exists())


    def test_switch_writes_the_record_before_stopping(self):
        quiet = self.saved_conversation("Quiet")
        self.engine_in(self.default, quiet)
        seen, real_kill = {}, os.kill

        def kill(pid, sig):
            if sig == signal.SIGTERM:
                seen["record"] = read_json(self.store.root / "conversation-guards" / (quiet + ".json"), {})
            return real_kill(pid, sig)
        with patch("desktop.running_work", return_value=self.IDLE), patch("desktop.os.kill", side_effect=kill):
            self.store.switch_accounts("default", self.target["id"])
        self.assertEqual(seen["record"].get("phase"), "preparing")
        self.assertEqual(read_json(self.store.root / "conversation-guards" / (quiet + ".json"))["phase"], "complete")

    def test_switch_restores_the_record_when_an_engine_does_not_stop(self):
        from storage import process_alive
        stubborn = self.saved_conversation("Stubborn")
        engine = self.engine_in(self.default, stubborn)
        path = self.guard(stubborn, phase="cancelled", permittedConfig=self.store.account("default")["configDir"],
                          source="default", target=self.target["id"])
        before, real_kill = path.read_bytes(), os.kill
        ignore_term = lambda pid, sig: None if sig == signal.SIGTERM else real_kill(pid, sig)
        with patch("desktop.running_work", return_value=self.IDLE), patch("desktop.os.kill", side_effect=ignore_term), \
                patch.object(DesktopStore, "STOP_SECONDS", 0.3):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(engine["pid"]))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(result["kept"], [{"title": "Stubborn", "reason": "it didn’t stop"}])

    def test_switch_finishes_what_it_started_when_a_check_fails(self):
        from storage import process_alive
        one = self.engine_in(self.default, self.saved_conversation("One"))
        two = self.engine_in(self.default, self.saved_conversation("Two"))
        real, calls = DesktopStore._engine_now, []

        def check(store, record):
            calls.append(record["pid"])
            if len(calls) == 2:
                raise OSError("ps failed")
            return real(store, record)
        with patch.object(DesktopStore, "_engine_now", check):
            with self.assertRaises(OSError):
                self.store.switch_accounts("default", self.target["id"])
        stopped = [e for e in (one, two) if not process_alive(e["pid"])]
        self.assertEqual(len(stopped), 1)
        for engine in (one, two):
            record = read_json(self.store.root / "conversation-guards" / (engine["sessionId"] + ".json"), {})
            self.assertEqual(record.get("phase"), "complete" if engine in stopped else None)


    def test_switch_leaves_conversations_owned_elsewhere(self):
        self.nothing_on_screen()
        from storage import process_alive
        third = self.saved_conversation("Third account")
        other = self.guard(third, phase="complete", permittedConfig=str(self.base / "third"), source="default",
                           target="third")
        before = other.read_bytes()
        engine = self.engine_in(self.default, third)
        with patch("desktop.running_work", return_value=self.IDLE):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(engine["pid"]))
        self.assertEqual(other.read_bytes(), before)
        self.assertEqual(result["moved"], [])

    def test_switch_closes_source_copies_of_conversations_the_destination_owns(self):
        self.nothing_on_screen()
        from storage import process_alive
        quiet, working = self.saved_conversation("Already moved"), self.saved_conversation("Still building")
        records = [self.guard(cli_id, phase="complete", permittedConfig=self.target["configDir"], source="default",
                              target=self.target["id"]) for cli_id in (quiet, working)]
        before = [path.read_bytes() for path in records]
        leftover = self.engine_in(self.default, quiet)
        owner_copy = self.engine_in(self.target["configDir"], quiet, status="busy")
        building = self.engine_in(self.default, working)
        work = lambda pid, session_id, **_: {"commands": int(pid == building["pid"]), "openTasks": 0, "recentTasks": 0}
        with patch("desktop.running_work", side_effect=work):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(leftover["pid"]))
        self.assertTrue(process_alive(owner_copy["pid"]))  # The destination's own copy keeps working.
        self.assertFalse(process_alive(building["pid"]))
        self.assertEqual([path.read_bytes() for path in records], before)
        self.assertEqual((result["moved"], result["kept"]), (["Already moved", "Still building"], []))

    def test_switch_stops_destination_copies_of_conversations_it_reassigns(self):
        from storage import process_alive
        earlier = self.saved_conversation("Cancelled earlier")
        path = self.guard(earlier, phase="cancelled", permittedConfig=self.store.account("default")["configDir"],
                          source="default", target=self.target["id"])
        stale = self.engine_in(self.target["configDir"], earlier)
        with patch("desktop.running_work", return_value=self.IDLE):
            self.store.switch_accounts("default", self.target["id"])
        self.assertEqual(read_json(path)["permittedConfig"], self.target["configDir"])
        self.assertFalse(process_alive(stale["pid"]))

    def test_switch_moves_the_conversation_on_screen(self):
        from storage import process_alive
        on_screen = self.engine_in(self.default, self.cli_id)  # the selected conversation
        other = self.engine_in(self.default, self.saved_conversation("Elsewhere"))
        with patch("desktop.running_work", return_value=self.IDLE):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(on_screen["pid"]))
        self.assertFalse(process_alive(other["pid"]))
        self.assertEqual(result["kept"], [])

    def test_switch_never_stops_terminal_sessions(self):
        from storage import process_alive
        shared = self.saved_conversation("Shared")
        self.engine_in(self.default, shared)
        terminal = self.engine_in(self.target["configDir"], shared, entrypoint="cli")
        with patch("desktop.running_work", return_value=self.IDLE):
            self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(terminal["pid"]))

    def test_switch_stops_every_engine_of_a_conversation(self):
        from storage import process_alive
        shared = self.saved_conversation("Twice open")
        idle, busy = self.engine_in(self.default, shared), self.engine_in(self.default, shared, status="busy")
        result = self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(idle["pid"]) or process_alive(busy["pid"]))
        self.assertEqual(read_json(self.store.root / "conversation-guards" / (shared + ".json"))["phase"], "complete")
        self.assertEqual((result["kept"], result["paused"]), ([], ["Twice open"]))


    def test_switch_keeps_worktree_and_linked_conversations(self):
        from storage import process_alive
        cli_id, native_id = str(uuid.uuid4()), "local_" + str(uuid.uuid4())
        atomic_json(self.original / "claude-code-sessions" / self.account_uuid / str(uuid.uuid4()) / (native_id + ".json"),
                    {"sessionId": native_id, "cliSessionId": cli_id, "cwd": str(self.base), "title": "Worktree",
                     "worktreePath": str(self.base / "wt")})
        engine = self.engine_in(self.default, cli_id)
        with patch("desktop.running_work", return_value=self.IDLE):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(engine["pid"]))
        self.assertIn("worktree", result["kept"][0]["reason"])

    def test_switch_waits_for_relay_to_check_a_new_claude_version(self):
        from storage import process_alive
        engine = self.engine_in(self.default, self.saved_conversation("New build"))
        self.store.mutate(lambda s: [a.update(desktopVersion="999.0") for a in s["accounts"] if a["id"] == "default"])
        with patch("desktop.running_work", return_value=self.IDLE):
            with self.assertRaises(RelayError) as caught:
                self.store.switch_accounts("default", self.target["id"])
        self.assertIn("999.0", str(caught.exception))
        self.assertTrue(process_alive(engine["pid"]))

    def test_switch_rewrites_the_journal_as_a_move_to_the_target(self):
        undone = self.saved_conversation("Cancelled earlier")
        source_config = self.store.account("default")["configDir"]
        atomic_json(self.store.guard_path, {"id": "old", "phase": "cancelled", "sessionId": undone,
                                            "permittedConfig": source_config, "source": self.target["id"], "target": "default"})
        self.guard(undone, phase="cancelled", permittedConfig=source_config, source=self.target["id"], target="default")
        with patch("desktop.running_work", return_value=self.IDLE):
            self.store.switch_accounts("default", self.target["id"])
        journal = read_json(self.store.guard_path)
        self.assertEqual((journal["phase"], journal["source"], journal["target"], journal["permittedConfig"]),
                         ("complete", "default", self.target["id"], self.target["configDir"]))

    def test_switch_works_with_destination_app_closed(self):
        self.nothing_on_screen()
        from storage import process_alive
        self.store.mutate(lambda s: [a.update(desktopPid=None) for a in s["accounts"] if a["id"] == self.target["id"]])
        engine = self.engine_in(self.default, self.saved_conversation("While closed"))
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(engine["pid"]))
        self.assertEqual(result["moved"], ["While closed"])

    def test_switch_names_the_conversation_and_account_when_commands_run(self):
        engine = self.fake_engine()
        atomic_json(self.default / "sessions" / (str(engine["pid"]) + ".json"), engine)
        source = read_json(self.source_record)
        source["title"] = "Share workout"
        atomic_json(self.source_record, source)
        with patch("desktop.running_work", return_value={"commands": 1, "openTasks": 1, "recentTasks": 0}):
            with self.assertRaises(RelayError) as caught:
                self.prepare()
        self.assertTrue(caught.exception.retryable)
        self.assertIn("“Share workout”", str(caught.exception))
        self.assertIn(self.store.account("default")["label"], str(caught.exception))
        self.assertIn("a command running in the background", str(caught.exception))
        self.assertFalse(self.store.guard_path.exists())

    def test_work_message_names_the_source_when_both_copies_are_open(self):
        source = read_json(self.source_record)
        source["title"] = "Share workout"
        atomic_json(self.source_record, source)
        mine = self.fake_engine()
        atomic_json(self.default / "sessions" / (str(mine["pid"]) + ".json"), mine)
        theirs = self.fake_engine()
        atomic_json(Path(self.target["configDir"]) / "sessions" / (str(theirs["pid"]) + ".json"), theirs)
        # The task folder belongs to the conversation; only the source engine may report it.
        work = lambda pid, session_id, **kw: ({"commands": 0, "openTasks": 0, "recentTasks": 1}
                                               if kw.get("tasks", True) else {"commands": 0, "openTasks": 0, "recentTasks": 0})
        with patch("desktop.running_work", side_effect=work) as checking:
            with self.assertRaises(RelayError) as caught:
                self.prepare()
        message = str(caught.exception)
        self.assertIn("“Share workout”", message)
        self.assertIn(self.store.account("default")["label"], message)
        self.assertNotIn(self.target["label"], message)
        for call in checking.call_args_list:
            if call.args[0] == theirs["pid"]:
                self.assertFalse(call.kwargs.get("tasks", True))

    def test_reload_blockers_include_background_work_shown_in_the_window(self):
        self.store.mutate(lambda s: [a.update(backgroundWork=True) for a in s["accounts"] if a["id"] == "default"])
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            self.assertTrue(self.store.reload_blockers("default"))

    def test_commit_never_signals_an_engine_with_running_work(self):
        engine = self.fake_engine()
        with patch.object(self.store, "live_cli", return_value=engine):
            transaction = self.prepare()
            self.import_target_fixture(transaction)
            with patch("desktop.running_work", return_value={"commands": 2, "openTasks": 2, "recentTasks": 0}), \
                    patch("desktop.os.kill") as killing:
                with self.assertRaises(RelayError) as caught:
                    self.store.commit_handoff(transaction["id"])
        self.assertTrue(caught.exception.retryable)
        self.assertIn("2 commands running in the background", str(caught.exception))
        killing.assert_not_called()
        self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")

    def test_draft_appearing_during_import_prevents_retirement(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        self.store.mutate(lambda s: s['accounts'][0].update(unsentDraft=True))
        with self.assertRaises(RelayError) as caught:
            self.store.commit_handoff(transaction['id'])
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(read_json(self.store.guard_path)['phase'], 'preparing')

    def test_import_status_waits_for_the_saved_effort_value(self):
        source = read_json(self.source_record); source['effort'] = 'medium'; atomic_json(self.source_record, source)
        transaction = self.prepare()
        destination = self.import_target_fixture(transaction)
        record = read_json(destination); record.pop('effort', None); atomic_json(destination, record)
        pending = self.store.import_status(transaction['id'])['handoff']
        self.assertTrue(pending['importReady'])
        self.assertFalse(pending['settingsReady'])
        record['effort'] = 'medium'; atomic_json(destination, record)
        self.assertTrue(self.store.import_status(transaction['id'])['handoff']['settingsReady'])

    def test_bypass_requires_choice_in_app(self):
        # Claude keeps Bypass only when someone chose it in that window (bypassChosenInApp);
        # a record that merely says bypassPermissions opens as Accept edits.
        source = read_json(self.source_record)
        source.update(permissionMode="bypassPermissions", bypassChosenInApp=True)
        atomic_json(self.source_record, source)
        transaction = self.prepare()
        destination = self.import_target_fixture(transaction)
        record = read_json(destination)
        self.assertEqual(record["permissionMode"], "bypassPermissions")
        self.assertFalse(self.store.import_status(transaction["id"])["handoff"]["settingsReady"])
        record["bypassChosenInApp"] = True
        atomic_json(destination, record)
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["settingsReady"])

    def test_bypass_is_only_required_when_the_source_had_it(self):
        # A source record without bypassChosenInApp was running in Accept edits, so no
        # destination can do better than that; it must not block the switch forever.
        source = read_json(self.source_record)
        source.update(permissionMode="bypassPermissions")
        source.pop("bypassChosenInApp", None)
        atomic_json(self.source_record, source)
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["settingsReady"])

    def test_import_status_names_the_settings_that_differ(self):
        source = read_json(self.source_record)
        source.update(effort="max", permissionMode="bypassPermissions", bypassChosenInApp=True)
        atomic_json(self.source_record, source)
        transaction = self.prepare()
        destination = self.import_target_fixture(transaction)
        record = read_json(destination)
        record.update(effort="max", permissionMode="acceptEdits")
        atomic_json(destination, record)
        self.assertEqual(self.store.import_status(transaction["id"])["handoff"]["settingsMismatch"], ["permissionMode"])

    def test_a_switch_completes_after_the_source_window_moves_on_to_another_conversation(self):
        # The move is of the conversation the switch started with; what the window shows later doesn't matter.
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        self.store.mutate(lambda s: s['accounts'][0].update(selectedSessionId='local_' + str(uuid.uuid4())))
        self.assertEqual(self.store.commit_handoff(transaction['id'])['handoff']['phase'], 'complete')

    def test_guard_uses_an_immutable_helper_outside_the_application_bundle(self):
        import shlex
        settings = read_json(self.default / "settings.json", {})
        command = settings["hooks"]["UserPromptSubmit"][-1]["hooks"][0]["command"]
        helper = Path(shlex.split(command)[1])
        self.assertTrue(helper.is_file())
        self.assertTrue(str(helper).startswith(str(self.store.root / "integration")))
        self.assertEqual(helper.read_bytes(), (Path(__file__).resolve().parents[1] / "Engine/relay.py").read_bytes())

    def test_preparing_blocks_both_writers_but_never_unrelated_sessions(self):
        self.prepare()
        self.assertIn("Wait", guard_prompt(self.store, {"session_id": self.cli_id}))
        self.assertIsNone(guard_prompt(self.store, {"session_id": str(uuid.uuid4())}))

    def test_target_must_confirm_import_before_source_can_close(self):
        transaction = self.prepare()
        self.assertFalse(self.store.import_status(transaction["id"])["handoff"]["importReady"])
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])
        self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")
        self.import_target_fixture(transaction)
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["importReady"])

    def test_new_history_can_handoff_before_the_destination_sidebar_reloads(self):
        directory = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"] / str(uuid.uuid4())
        directory.mkdir(parents=True)
        self.store.observe({"accessibilityEnabled": True, "profiles": []})
        transaction = self.prepare()
        self.assertEqual(transaction["nativeSessionId"], "local_" + self.cli_id)
        path = directory / (transaction["nativeSessionId"] + ".json")
        # Claude's running manager imports through the resume URI, replacing
        # this not-yet-loaded catalog row under the same native identity.
        atomic_json(path, {"sessionId": transaction["nativeSessionId"], "cliSessionId": self.cli_id,
            "cwd": transaction["cwd"], "model": transaction["model"], "effort": transaction["effort"],
            "permissionMode": transaction["permissionMode"]})
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["importReady"])
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_idle_third_account_observer_does_not_prevent_a_handoff(self):
        third = self.store.add_desktop_account()
        atomic_json(Path(third["configDir"]) / "sessions" / "observer.json", {
            "pid": os.getpid(), "procStart": "verified-start", "sessionId": self.cli_id,
            "entrypoint": "claude-desktop", "status": "idle"})
        with patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="verified-start")):
            transaction = self.prepare()
        self.assertEqual(transaction["phase"], "preparing")
        self.assertIn("Wait", guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_busy_third_account_observer_is_a_wait_condition(self):
        third = self.store.add_desktop_account()
        atomic_json(Path(third["configDir"]) / "sessions" / "observer.json", {
            "pid": os.getpid(), "procStart": "verified-start", "sessionId": self.cli_id,
            "entrypoint": "claude-desktop", "status": "busy"})
        with patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="verified-start")):
            with self.assertRaises(RelayError) as caught:
                self.prepare()
        self.assertTrue(caught.exception.retryable)

    def test_handoff_reuses_an_idle_destination_opened_from_shared_history(self):
        import subprocess
        start = subprocess.check_output(["/bin/ps", "-p", str(os.getpid()), "-o", "lstart="],
            env=dict(os.environ, TZ="UTC", LC_ALL="C"), text=True).strip()
        atomic_json(Path(self.target["configDir"]) / "sessions/writer.json", {
            "sessionId": self.cli_id, "pid": os.getpid(), "procStart": start,
            "entrypoint": "claude-desktop", "status": "idle"})
        self.assertEqual(self.prepare()["phase"], "preparing")

    def test_encrypted_code_environment_override_is_not_read_or_decrypted(self):
        atomic_json(Path(self.target["desktopProfileDir"]) / "ccd-environment-config.json", {"envVars": "opaque-encrypted-data"})
        with self.assertRaises(RelayError) as caught:
            self.prepare()
        self.assertIn("environment overrides", str(caught.exception))
        self.assertNotIn("opaque-encrypted-data", str(caught.exception))
        self.assertFalse(self.store.guard_path.exists())

    def test_exact_uuid_is_preserved_when_native_view_id_differs(self):
        transaction = self.prepare()
        recovery = Path(transaction["recoveryPath"])
        self.assertEqual(recovery.read_bytes(), self.transcript.read_bytes())
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o600)
        self.assertEqual(transaction["nativeSessionId"], "local_" + self.cli_id)
        self.assertNotEqual(transaction["nativeSessionId"], self.native_id)
        self.import_target_fixture(transaction)
        committed = self.store.commit_handoff(transaction["id"])["handoff"]
        self.assertEqual(committed["sessionId"], self.cli_id)
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIn("other Claude account", guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_cancel_restores_source_and_keeps_target_blocked(self):
        transaction = self.prepare()
        self.store.cancel_handoff(transaction["id"])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_destination_prompt_after_a_cancelled_move_says_the_move_did_not_finish(self):
        # On 2026-11-21 a cancelled move told the destination "this conversation
        # continued in your other Claude account", which read like it had moved.
        transaction = self.prepare()
        self.store.cancel_handoff(transaction["id"])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            message = guard_prompt(self.store, {"session_id": self.cli_id})
        self.assertIn("didn’t finish", message)
        self.assertNotIn("continued", message)

    def commit_a_move(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        return self.store.commit_handoff(transaction["id"])["handoff"]

    def test_successful_move_resumes_automatic_switching_that_relay_paused(self):
        # Two failed automatic switches pause the setting; it must not stay off forever.
        self.store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
        self.store.set_automatic(True)
        self.store.set_automatic(False, paused=True)
        self.assertFalse(self.store.state()["automaticSwitching"])
        self.assertEqual(self.commit_a_move()["phase"], "complete")
        self.assertTrue(self.store.state()["automaticSwitching"])

    def test_move_into_an_account_at_its_limit_keeps_automatic_switching_paused(self):
        # Resuming here would bounce the conversation straight back out of that account.
        self.store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
        self.store.set_automatic(True)
        self.store.set_automatic(False, paused=True)
        self.store.write_usage(self.target, {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": time.time() + 3600}}})
        self.assertEqual(self.commit_a_move()["phase"], "complete")
        self.assertFalse(self.store.state()["automaticSwitching"])

    def test_successful_move_keeps_automatic_switching_off_when_you_turned_it_off(self):
        self.store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
        self.store.set_automatic(True)
        self.store.set_automatic(False)
        self.assertEqual(self.commit_a_move()["phase"], "complete")
        self.assertFalse(self.store.state()["automaticSwitching"])

    def observe_source(self):
        self.store.observe({"accessibilityEnabled": True, "profiles": [
            {"id": "default", "sessionId": self.native_id, "signedIn": True}]})
        return self.store.account("default").get("selectedTitle")

    def test_observation_names_the_conversation_a_switch_would_move(self):
        # The Switch button moves whatever is in front; it must say which conversation that is.
        atomic_json(self.source_record, dict(read_json(self.source_record), title="Remote relay service"))
        self.assertEqual(self.observe_source(), "Remote relay service")

    def test_untitled_conversation_is_named_by_its_folder_like_claude_does(self):
        self.assertEqual(self.observe_source(), self.base.name)

    def test_observation_counts_the_other_conversations_a_switch_would_take_along(self):
        # The panel said only "Moves “New session”" while the switch also moved 17 other conversations.
        source_config = self.store.account("default")["configDir"]
        earlier = self.saved_conversation("Assigned earlier")
        self.guard(earlier, phase="complete", permittedConfig=source_config, source=self.target["id"], target="default")
        self.engine_in(self.default, self.saved_conversation("Open and idle"))
        self.engine_in(self.default, self.saved_conversation("Replying"), status="busy")
        self.engine_in(self.default, self.cli_id)  # the conversation on screen moves anyway
        theirs = self.saved_conversation("Already the destination's")
        self.guard(theirs, phase="complete", permittedConfig=self.target["configDir"], source="default", target=self.target["id"])
        self.engine_in(self.default, theirs)
        self.store.observe({"accessibilityEnabled": True, "profiles": [
            {"id": "default", "sessionId": self.native_id, "signedIn": True}]})
        self.assertEqual(self.store.account("default")["carryCount"], 3)  # the one replying moves too

    def test_observed_usage_dialog_records_which_windows_claude_lists(self):
        week = {"used_percentage": 36, "resets_at": time.time() + 86400}
        self.store.observe({"accessibilityEnabled": True, "profiles": [
            {"id": "default", "sessionId": self.native_id, "signedIn": True,
             "usage": {"seven_day": week}, "usageListed": ["seven_day"]}]})
        usage = read_json(self.store.usage / "default.json")
        self.assertEqual(usage["listed"], ["seven_day"])
        self.assertEqual(usage["dialog"]["seven_day"]["used_percentage"], 36)

    def test_retry_can_reuse_its_own_guarded_idle_destination(self):
        first = self.prepare()
        self.import_target_fixture(first)
        self.store.cancel_handoff(first["id"])
        started = "Thu Nov 19 01:00:00 2026"
        atomic_json(Path(self.target["configDir"]) / "sessions" / "target.json",
            {"sessionId": self.cli_id, "pid": 424242, "procStart": started,
             "entrypoint": "claude-desktop", "status": "idle"})
        with patch("desktop.process_alive", return_value=True), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout=started)):
            retry = self.prepare()
        self.assertNotEqual(first["id"], retry["id"])
        self.assertEqual(retry["phase"], "preparing")

    def test_conversation_change_during_import_aborts_commit(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "assistant"}) + "\n")
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])

    def test_official_import_timestamp_touch_does_not_reject_unchanged_history(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        stat = self.transcript.stat()
        os.utime(self.transcript, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_same_size_history_edit_with_restored_timestamp_is_rejected(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        stat = self.transcript.stat()
        self.transcript.write_text(self.transcript.read_text().replace("hello", "other"))
        os.utime(self.transcript, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])

    def test_idle_billing_counter_append_does_not_invent_a_conversation_change(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "cost-state", "sessionId": self.cli_id, "totalCostUSD": 0}) + "\n")
            stream.write(json.dumps({"type": "last-prompt", "sessionId": self.cli_id, "lastPrompt": "hello"}) + "\n")
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_foreign_billing_record_cannot_bypass_history_validation(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "cost-state", "sessionId": str(uuid.uuid4())}) + "\n")
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])

    def test_native_shutdown_metadata_is_preserved_after_source_retirement(self):
        process = {"pid": 424242, "procStart": "Thu Nov 19 01:00:00 2026"}
        with patch.object(self.store, "live_cli", return_value=process):
            transaction = self.prepare()
        self.import_target_fixture(transaction)
        original = self.transcript.read_bytes()

        def closing(_pid, _signal):
            rows = [
                {"type": "last-prompt", "lastPrompt": "hello", "leafUuid": self.message_uuid},
                {"type": "custom-title", "customTitle": "Saved conversation"},
                {"type": "cost-state", "totalCostUSD": 0},
                {"type": "relocated", "relocatedCwd": str(self.base)},
                {"type": "agent-name", "agentName": "Test"},
                {"type": "atis-latch", "atis": "saved"},
                {"type": "bridge-session", "bridgeSessionId": "private-local-test",
                 "lastSequenceNum": 2, "ownerAccountUuid": self.account_uuid,
                 "ownerOrganizationUuid": str(uuid.uuid4())},
            ]
            with self.transcript.open("a") as stream:
                for row in rows:
                    stream.write(json.dumps(dict(row, sessionId=self.cli_id)) + "\n")

        with patch.object(self.store, "live_cli", return_value=process), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="/native/claude")), \
             patch("desktop.os.kill", side_effect=closing) as stopping, \
             patch("desktop.process_alive", return_value=False):
            result = self.store.commit_handoff(transaction["id"])
        self.assertEqual(result["handoff"]["phase"], "complete")
        stopping.assert_called_once_with(process["pid"], signal.SIGTERM)
        self.assertTrue(self.transcript.read_bytes().startswith(original))
        self.assertGreater(self.transcript.stat().st_size, len(original))

    def test_newer_native_shutdown_metadata_is_accepted(self):
        # Claude Code 2.1.326 flushed these rows while Relay stopped an idle source.
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        artifact = str(uuid.uuid4())
        rows = [
            {"type": "artifact-autoreact-ledger", "v": 1, "accountUuid": self.account_uuid,
             "artifacts": {artifact: {"savedAt": 1, "stampHighWater": "", "everBaselined": True,
                                      "everHadThreads": False, "turnTimestamps": [], "threads": []}}},
            {"type": "mode", "mode": "normal"},
            {"type": "cost-state", "totalCostUSD": 0},
            {"type": "artifact-comment-monitor", "v": 1,
             "artifacts": {artifact: {"state": "armed", "writtenAtMs": 1, "title": "Design"}}},
            {"type": "derived-from", "v": 1,
             "sessions": [{"type": "session", "id": str(uuid.uuid4()), "via": "fork"}]},
            {"type": "tools-used", "tools": ["Bash", "Read"]},
        ]
        with self.transcript.open("a") as stream:
            for row in rows:
                stream.write(json.dumps(dict(row, sessionId=self.cli_id)) + "\n")
        verify_handoff_transcript(transaction)

    def test_title_owner_and_bridge_metadata_from_newer_claude_code_is_accepted(self):
        # Idle transcripts on 2026-11-21 re-append these with each metadata block.
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        organization = str(uuid.uuid4())
        rows = [
            {"type": "ai-title", "aiTitle": "Remote relay service"},
            {"type": "session-owner", "accountUuid": self.account_uuid, "organizationUuid": organization},
            {"type": "bridge-session", "bridgeSessionId": "session_test", "lastSequenceNum": 3,
             "noHistoryBackfill": True, "ownerAccountUuid": self.account_uuid,
             "ownerOrganizationUuid": organization},
        ]
        with self.transcript.open("a") as stream:
            for row in rows:
                stream.write(json.dumps(dict(row, sessionId=self.cli_id)) + "\n")
        verify_handoff_transcript(transaction)

    def test_a_bare_null_line_cannot_hide_a_new_message(self):
        # Review finding: a JSON null made the scan stop early and report success.
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        with self.transcript.open("a") as stream:
            stream.write("null\n")
            stream.write(json.dumps({"type": "user", "sessionId": self.cli_id, "uuid": str(uuid.uuid4()),
                "message": {"role": "user", "content": "new prompt"}}) + "\n")
        with self.assertRaises(RelayError):
            verify_handoff_transcript(transaction)

    def ledger_row(self, artifact, **entry):
        base = {"savedAt": 1, "stampHighWater": None, "everBaselined": True, "everHadThreads": False,
                "turnTimestamps": [], "threads": []}
        return {"type": "artifact-autoreact-ledger", "sessionId": self.cli_id, "v": 1,
                "accountUuid": self.account_uuid, "artifacts": {artifact: dict(base, **entry)}}

    def test_unchanged_interrupted_ledger_re_flushed_on_exit_is_not_new_activity(self):
        # A conversation whose last ledger says "interrupted" re-writes it on every exit.
        from desktop import verify_handoff_transcript
        artifact = str(uuid.uuid4())
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(self.ledger_row(artifact, savedAt=1, interrupted=True)) + "\n")
        transaction = self.prepare()
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(self.ledger_row(artifact, savedAt=2, interrupted=True)) + "\n")
        verify_handoff_transcript(transaction)

    def test_newly_interrupted_ledger_stops_the_move(self):
        from desktop import verify_handoff_transcript
        artifact = str(uuid.uuid4())
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(self.ledger_row(artifact, savedAt=1)) + "\n")
        transaction = self.prepare()
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(self.ledger_row(artifact, savedAt=2, interrupted=True)) + "\n")
        with self.assertRaises(RelayError):
            verify_handoff_transcript(transaction)

    def test_claude_code_2_1_330_idle_metadata_is_accepted_in_its_exact_shape(self):
        # Seen ending idle transcripts on 23 Nov 2026: the metadata block's frame-link, re-written on exit with
        # the same artifact count, and a provenance marker.
        from desktop import verify_handoff_transcript
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "frame-link", "sessionId": self.cli_id, "artifactCount": 2,
                                     "timestamp": "2026-11-23T10:00:00.000Z"}) + "\n")
        transaction = self.prepare()
        prefix = self.transcript.read_bytes()
        rows = [{"type": "frame-link", "artifactCount": 2, "timestamp": "2026-11-23T11:21:04.508Z"},
                {"type": "data-flow-incomplete", "v": 1, "codes": [3, 7]}]
        with self.transcript.open("a") as stream:
            for row in rows:
                stream.write(json.dumps(dict(row, sessionId=self.cli_id)) + "\n")
        verify_handoff_transcript(transaction)
        malformed = [{"type": "frame-link", "artifactCount": 3, "timestamp": "2026-11-23T11:21:04.508Z"},  # a new artifact
                     {"type": "frame-link", "artifactCount": "2", "timestamp": "2026-11-23T11:21:04.508Z"},
                     {"type": "frame-link", "artifactCount": 2, "timestamp": "x", "title": "new"},
                     {"type": "data-flow-incomplete", "v": 1, "codes": ["3"]},
                     {"type": "data-flow-incomplete", "v": 1, "codes": [3], "detail": "new text"}]
        for row in malformed:
            with self.subTest(row=row):
                self.transcript.write_bytes(prefix + (json.dumps(dict(row, sessionId=self.cli_id)) + "\n").encode())
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)

    def data_flow(self, *records):
        return json.dumps({"type": "data-flow-records", "sessionId": self.cli_id, "v": 1, "records": list(records)}) + "\n"

    def test_exit_data_flow_records_about_earlier_items_are_not_new_activity(self):
        # Claude Code 2.1.330 flushed one of these when Relay stopped an idle source on 23 Nov 2026.
        from desktop import verify_handoff_transcript
        event, tool_use, response = "event_" + str(uuid.uuid4()), "toolu_" + uuid.uuid4().hex, "msg_" + uuid.uuid4().hex
        with self.transcript.open("a") as stream:
            stream.write(self.data_flow({"tool_name": "RemoteControlLinked", "event_id": event},
                                        {"tool_name": "Bash", "tool_use_id": tool_use},
                                        {"response_id": response, "mark_sent_by": self.cli_id, "listed": []}))
        transaction = self.prepare()
        with self.transcript.open("a") as stream:
            stream.write(self.data_flow({"tool_name": "RemoteControlLinked", "event_id": event, "no_message": True},
                                        {"tool_name": "Bash", "tool_use_id": tool_use,
                                         "touched": {"kind": "file", "id": None, "action": "read"}},
                                        {"response_id": response, "listed": [response]}))
            stream.write(json.dumps({"type": "cost-state", "sessionId": self.cli_id, "totalCostUSD": 0}) + "\n")
        verify_handoff_transcript(transaction)

    def test_exit_data_flow_records_about_something_new_stop_the_move(self):
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        with self.transcript.open("a") as stream:
            stream.write(self.data_flow({"tool_name": "RemoteControlLinked", "event_id": "event_" + str(uuid.uuid4()),
                                         "no_message": True}))
        with self.assertRaises(RelayError) as caught:
            verify_handoff_transcript(transaction)
        self.assertIn("data-flow-records", str(caught.exception))

    def test_malformed_data_flow_records_stop_the_move(self):
        from desktop import verify_handoff_transcript
        tool_use = "toolu_" + uuid.uuid4().hex
        with self.transcript.open("a") as stream:
            stream.write(self.data_flow({"tool_name": "Bash", "tool_use_id": tool_use}))
        transaction = self.prepare()
        prefix = self.transcript.read_bytes()
        malformed = [
            self.data_flow({"tool_name": "Bash", "tool_use_id": tool_use, "content": "new text"}),
            self.data_flow({"tool_name": "Bash"}),
            self.data_flow({"tool_name": "Bash", "tool_use_id": 7}),
            self.data_flow({"response_id": "msg_new", "listed": ["msg_also_new"]}),
            json.dumps({"type": "data-flow-records", "sessionId": self.cli_id, "v": "1",
                        "records": [{"tool_name": "Bash", "tool_use_id": tool_use}]}) + "\n",
            json.dumps({"type": "data-flow-records", "sessionId": self.cli_id, "v": 1, "records": {}}) + "\n",
        ]
        for row in malformed:
            with self.subTest(row=row):
                self.transcript.write_bytes(prefix + row.encode())
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)

    def test_provenance_items_are_found_anywhere_in_the_saved_history(self):
        # The newest bytes are searched first; anything not there is looked for in the rest.
        from desktop import _prefix_mentions
        saved = "".join(json.dumps(row) + "\n" for row in (
            {"id": "toolu_early"}, {"pad": "x" * 200}, {"id": "toolu_edge"}, {"id": "toolu_late"})).encode()
        path = self.base / "history.jsonl"
        path.write_bytes(saved + b'{"id": "toolu_after"}\n')
        tail = len(saved) - saved.index(b'"toolu_edge"') - 3  # the newest bytes start inside "toolu_edge"
        for items, expected in (({"toolu_late"}, True), ({"toolu_early", "toolu_late"}, True),
                                ({"toolu_edge"}, True), ({"toolu_after"}, False), ({"toolu_missing"}, False)):
            with self.subTest(items=items):
                self.assertEqual(_prefix_mentions(path, len(saved), items, tail=tail), expected)

    def test_unrecognized_entry_is_named_in_the_handoff_error(self):
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "brand-new-metadata", "sessionId": self.cli_id}) + "\n")
        with self.assertRaises(RelayError) as caught:
            verify_handoff_transcript(transaction)
        self.assertIn("brand-new-metadata", str(caught.exception))

    def test_patch_release_of_a_validated_desktop_build_can_hand_off(self):
        # Claude auto-updated 6.28899.2 -> 6.28899.6 overnight and every move stopped.
        with patch("desktop.desktop_version", return_value="6.28899.9"):
            handoff = self.store.prepare_handoff("default", self.target["id"])["handoff"]
        self.assertEqual(handoff["phase"], "preparing")

    def test_new_desktop_build_still_requires_validation(self):
        with patch("desktop.desktop_version", return_value="6.29001.1"):
            with self.assertRaises(RelayError) as caught:
                self.store.prepare_handoff("default", self.target["id"])
        self.assertIn("not been validated", str(caught.exception))

    def detect_desktop_version(self, version):
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value=version):
            self.store.refresh_desktop()

    def test_unvalidated_desktop_version_is_explained_where_the_panel_reads_it(self):
        # The panel re-reads state.json every 3 seconds; a snapshot-only notice would flicker.
        self.detect_desktop_version("6.29001.1")
        self.assertIn("6.29001.1", read_json(self.store.state_path)["desktopVersionIssue"])
        self.assertIn("6.29001.1", self.store.snapshot()["desktopVersionIssue"])

    def test_patch_release_raises_no_version_notice(self):
        self.detect_desktop_version("6.29001.1")
        self.detect_desktop_version("6.28899.9")
        self.assertIsNone(read_json(self.store.state_path).get("desktopVersionIssue"))

    def test_version_with_non_ascii_digits_is_unvalidated_not_a_crash(self):
        from desktop import desktop_version_supported
        self.assertFalse(desktop_version_supported("6.28899.\u00b2"))

    def test_unvalidated_version_of_a_closed_account_is_explained(self):
        # History skips an account whose installed copy is unvalidated, even while it is closed.
        clone = self.base / "clone" / "Claude.app"
        self.store.mutate(lambda s: [a.update(desktopExecutable=str(clone / "Contents/MacOS/Claude"))
                                     for a in s["accounts"] if a["id"] == self.target["id"]])
        def versions(bundle=None):
            return "6.29001.1" if bundle == clone else "6.28899.6"
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", side_effect=versions):
            self.store.refresh_desktop()
        self.assertIsNone(self.store.account(self.target["id"]).get("desktopPid"))
        self.assertIn("6.29001.1", read_json(self.store.state_path)["desktopVersionIssue"])

    def test_version_flags_mark_only_the_unvalidated_account(self):
        # With three or more accounts, one unchecked copy must not block moves between the others.
        clone = self.base / "clone" / "Claude.app"
        self.store.mutate(lambda s: [a.update(desktopExecutable=str(clone / "Contents/MacOS/Claude"))
                                     for a in s["accounts"] if a["id"] == self.target["id"]])
        def versions(bundle=None):
            return "6.29001.1" if bundle == clone else "6.28899.6"
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", side_effect=versions):
            self.store.refresh_desktop()
        state = read_json(self.store.state_path)
        flags = {a["id"]: a.get("desktopVersionValidated") for a in state["accounts"]}
        self.assertEqual(flags, {"default": True, self.target["id"]: False})
        self.assertTrue(state["desktop"]["versionValidated"])
        self.assertIn(self.target["label"], state["desktopVersionIssue"])

    def test_malformed_conversation_record_does_not_break_observation(self):
        atomic_json(self.source_record, [])
        self.assertIsNone(self.observe_source())
        with self.assertRaises(RelayError):
            self.store.selected_record(self.store.account("default"))

    def test_new_turn_flushed_on_exit_cannot_complete_the_move(self):
        process = {"pid": 424242, "procStart": "Thu Nov 19 01:00:00 2026"}
        with patch.object(self.store, "live_cli", return_value=process):
            transaction = self.prepare()
        self.import_target_fixture(transaction)

        def closing(_pid, _signal):
            with self.transcript.open("a") as stream:
                stream.write(json.dumps({"type": "assistant", "sessionId": self.cli_id,
                    "message": {"content": "new work"}}) + "\n")

        with patch.object(self.store, "live_cli", return_value=process), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="/native/claude")), \
             patch("desktop.os.kill", side_effect=closing), \
             patch("desktop.process_alive", return_value=False):
            with self.assertRaises(RelayError):
                self.store.commit_handoff(transaction["id"])
        self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")

    def test_shutdown_metadata_cannot_hide_other_history_or_a_project_change(self):
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        original = self.transcript.read_bytes()
        for row in [
            {"type": "relocated", "sessionId": self.cli_id, "relocatedCwd": str(self.base / "other")},
            {"type": "agent-name", "sessionId": str(uuid.uuid4()), "agentName": "Other"},
            {"type": "custom-title", "sessionId": self.cli_id, "customTitle": "Title", "message": "turn"},
            {"type": "new-unknown-metadata", "sessionId": self.cli_id},
            {"type": [], "sessionId": self.cli_id},
            {"type": "custom-title", "sessionId": self.cli_id, "customTitle": {"message": "turn"}},
            {"type": "last-prompt", "sessionId": self.cli_id, "leafUuid": str(uuid.uuid4())},
            {"type": "tools-used", "sessionId": self.cli_id, "tools": [{"message": "turn"}]},
            {"type": "derived-from", "sessionId": self.cli_id, "v": 1, "sessions": [], "message": "turn"},
            {"type": "derived-from", "sessionId": self.cli_id, "v": 1, "sessions": [{"id": {"message": "turn"}}]},
            {"type": "artifact-comment-monitor", "sessionId": self.cli_id, "v": "1", "artifacts": {}},
            {"type": "artifact-autoreact-ledger", "sessionId": self.cli_id, "v": 1, "accountUuid": 7, "artifacts": {}},
            {"type": "artifact-comment-monitor", "sessionId": str(uuid.uuid4()), "v": 1, "artifacts": {}},
            {"type": "ai-title", "sessionId": self.cli_id, "aiTitle": {"message": "turn"}},
            {"type": "session-owner", "sessionId": self.cli_id, "accountUuid": "a", "organizationUuid": "o",
             "message": "turn"},
            {"type": "bridge-session", "sessionId": self.cli_id, "bridgeSessionId": "b", "noHistoryBackfill": "yes"},
            {"type": "queue-operation", "sessionId": self.cli_id, "operation": "enqueue",
             "timestamp": "2026-11-21T15:29:58.000Z", "content": "is it working?"},
            {"type": "api-request", "sessionId": self.cli_id, "timestamp": "2026-11-21T15:29:58.000Z"},
            {"type": "frame-link", "sessionId": self.cli_id, "timestamp": "2026-11-21T15:29:58.000Z",
             "artifactCount": 1},
            {"type": "file-history-snapshot", "sessionId": self.cli_id, "messageId": str(uuid.uuid4()),
             "snapshot": {}},
            {"type": "pr-link", "sessionId": self.cli_id, "prNumber": 1, "prUrl": "https://example.test/1",
             "prRepository": "o/r", "timestamp": "2026-11-21T15:29:58.000Z"},
            {"type": "artifact-comment-monitor", "sessionId": self.cli_id, "v": 1,
             "artifacts": {"a": {"message": {"role": "user", "content": "turn"}}}},
            {"type": "artifact-autoreact-ledger", "sessionId": self.cli_id, "v": 1, "accountUuid": "a",
             "artifacts": {"a": {"savedAt": 1, "threads": [{"body": "pending comment"}], "turnTimestamps": []}}},
            {"type": "artifact-autoreact-ledger", "sessionId": self.cli_id, "v": 1, "accountUuid": "a",
             "artifacts": {"a": {"savedAt": 1, "threads": [], "turnTimestamps": [1795276409000]}}},
            {"type": "artifact-autoreact-ledger", "sessionId": self.cli_id, "v": 1, "accountUuid": "a",
             "artifacts": {"a": {"savedAt": 1, "threads": [], "turnTimestamps": [], "interrupted": True}}},
            {"type": "derived-from", "sessionId": self.cli_id, "v": 1, "sessions": [{"message": "turn"}]},
        ]:
            with self.subTest(type=row["type"]):
                self.transcript.write_bytes(original + (json.dumps(row) + "\n").encode())
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)

    def test_checkpoint_cannot_reference_sidechain_progress_or_foreign_history(self):
        from desktop import verify_handoff_transcript
        original = self.transcript.read_bytes()
        for attributes in ({'isSidechain': True}, {'type': 'progress'}, {'sessionId': str(uuid.uuid4())}):
            with self.subTest(attributes=attributes):
                leaf = str(uuid.uuid4())
                record = dict({'type': 'assistant', 'sessionId': self.cli_id, 'uuid': leaf}, **attributes)
                self.transcript.write_bytes(original + (json.dumps(record) + '\n').encode())
                transaction = self.prepare()
                with self.transcript.open('a') as stream:
                    stream.write(json.dumps({'type': 'last-prompt', 'sessionId': self.cli_id, 'leafUuid': leaf}) + '\n')
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)
                self.store.cancel_handoff(transaction['id'])

    def test_source_branch_change_before_or_after_retirement_stops_the_move(self):
        target_record = None
        for after_stop in (False, True):
            with self.subTest(after_stop=after_stop):
                process = {'pid': 424242, 'procStart': 'Thu Nov 19 01:00:00 2026'}
                with patch.object(self.store, 'live_cli', return_value=process):
                    transaction = self.prepare()
                if target_record is None:
                    target_record = self.import_target_fixture(transaction)

                def change_branch(*_args):
                    record = read_json(self.source_record)
                    record['lastAssistantUuid'] = str(uuid.uuid4())
                    atomic_json(self.source_record, record)

                if not after_stop:
                    change_branch()
                with patch.object(self.store, 'live_cli', return_value=process), \
                     patch('desktop.subprocess.run', return_value=SimpleNamespace(stdout='/native/claude')), \
                     patch('desktop.os.kill', side_effect=change_branch) as stopping, \
                     patch('desktop.process_alive', return_value=False):
                    with self.assertRaises(RelayError):
                        self.store.commit_handoff(transaction['id'])
                self.assertEqual(stopping.call_count, int(after_stop))
                self.assertEqual(read_json(self.store.guard_path)['phase'], 'preparing')
                self.store.cancel_handoff(transaction['id'])

    def test_native_mode_flush_keeps_execution_and_permissions_separate(self):
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        original = self.transcript.read_bytes()
        allowed = [{'type': 'mode', 'mode': 'normal'},
            {'type': 'permission-mode', 'permissionMode': transaction['permissionMode']}]
        self.transcript.write_bytes(original + b''.join((json.dumps(dict(row, sessionId=self.cli_id)) + '\n').encode()
            for row in allowed))
        self.assertEqual(self.store.commit_handoff(transaction['id'])['handoff']['phase'], 'complete')
        for row in [{'type': 'mode', 'mode': 'coordinator'}, {'type': 'mode', 'mode': 'plan'},
                    {'type': 'permission-mode', 'permissionMode': 'bypassPermissions'},
                    {'type': 'mode', 'mode': 'normal', 'extra': 'unexpected'}]:
            with self.subTest(row=row):
                self.transcript.write_bytes(original + (json.dumps(dict(row, sessionId=self.cli_id)) + '\n').encode())
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)

    def test_round_trip_resolves_the_existing_native_view_from_its_cli_uuid(self):
        existing_native_id = "local_" + str(uuid.uuid4())
        path = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"] / str(uuid.uuid4()) / (existing_native_id + ".json")
        atomic_json(path, {"sessionId": existing_native_id, "cliSessionId": self.cli_id,
            "cwd": str(self.base), "model": "sonnet", "permissionMode": "plan"})
        transaction = self.prepare()
        self.assertEqual(transaction["nativeSessionId"], existing_native_id)
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_unknown_app_versions_and_background_jobs_do_not_move(self):
        with patch("desktop.desktop_version", return_value="999.0"):
            with self.assertRaises(RelayError):
                self.store.prepare_handoff("default", self.target["id"])
        self.store.mutate(lambda s: [a.update(backgroundWork=True) for a in s["accounts"] if a["id"] == "default"])
        with self.assertRaises(RelayError):
            self.prepare()

    def test_source_draft_blocks_with_account_and_title(self):
        source = read_json(self.source_record)
        source["title"] = "Share workout"
        atomic_json(self.source_record, source)
        self.store.mutate(lambda s: [a.update(unsentDraft=a["id"] == "default") for a in s["accounts"]])
        for attempt in (self.prepare, lambda: self.store.preflight_handoff("default", self.target["id"])):
            with self.assertRaises(RelayError) as caught:
                attempt()
            self.assertTrue(caught.exception.retryable)
            self.assertIn("“Share workout” has unsent text", str(caught.exception))
            self.assertIn(self.store.account("default")["label"], str(caught.exception))
        self.assertFalse(self.store.guard_path.exists())

    def test_messages_for_an_untitled_conversation_do_not_quote_a_placeholder(self):
        self.store.mutate(lambda s: [a.update(unsentDraft=a["id"] == "default") for a in s["accounts"]])
        with patch("desktop._title_for_cli", return_value=None):
            with self.assertRaises(RelayError) as caught:
                self.prepare()
        self.assertTrue(str(caught.exception).startswith("This conversation has unsent text in "))
        self.assertNotIn("“This conversation”", str(caught.exception))

    def test_an_unreadable_saved_record_does_not_break_the_title_lookup(self):
        from desktop import _title_for_cli
        broken = (self.original / "claude-code-sessions" / self.account_uuid / str(uuid.uuid4())
                  / ("local_" + self.cli_id + ".json"))
        broken.parent.mkdir(parents=True)
        broken.write_text("{not json")
        # With nothing selected, the lookup tries "local_<cli>" next; a broken file there must not raise.
        self.store.mutate(lambda s: [a.update(selectedSessionId=None) for a in s["accounts"] if a["id"] == "default"])
        title = _title_for_cli(self.store.account("default"), self.cli_id)
        self.assertTrue(title is None or isinstance(title, str))

    def test_refresh_drops_what_relay_kept_for_remote_control(self):
        def leave(state):
            state["remoteAccess"] = {"version": 1, "enabled": True}
            for account in state["accounts"]:
                account.update(remoteControlMethod="switch", remoteSetupIssue="Review Remote Control",
                               remoteControlObservation={"enabled": False})
        self.store.mutate(leave)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            self.store.refresh_desktop()
        state = self.store.state()
        self.assertNotIn("remoteAccess", state)
        for account in state["accounts"]:
            self.assertEqual([key for key in account if key.startswith("remote")], [])

    def test_catalog_lookup_parses_only_the_records_it_wants(self):
        # Real records run to hundreds of KB and an account holds hundreds of them.
        import desktop
        root = self.original / "claude-code-sessions" / self.account_uuid
        for _ in range(3):
            other = str(uuid.uuid4())
            atomic_json(root / str(uuid.uuid4()) / ("local_" + other + ".json"),
                        {"sessionId": "local_" + other, "cliSessionId": other, "title": "x" * 10000})
        parsed, read = [], desktop.read_json
        with patch("desktop.read_json", side_effect=lambda path, default=None: parsed.append(path) or read(path, default)):
            records = desktop._records_for_cli(self.store.account("default"), {self.cli_id})
        self.assertEqual(set(records), {self.cli_id})
        self.assertEqual([path.resolve() for path in parsed], [self.source_record.resolve()])

    def test_catalog_lookup_reads_records_whose_session_key_is_nested_or_late(self):
        from desktop import _records_for_cli
        root = self.original / "claude-code-sessions" / self.account_uuid
        nested, late = str(uuid.uuid4()), str(uuid.uuid4())
        atomic_json(root / str(uuid.uuid4()) / "local_nested.json",
                    {"parent": {"cliSessionId": str(uuid.uuid4())}, "sessionId": "local_nested", "cliSessionId": nested})
        atomic_json(root / str(uuid.uuid4()) / "local_late.json",
                    {"notes": "x" * 8192, "sessionId": "local_late", "cliSessionId": late})
        records = _records_for_cli(self.store.account("default"), {nested, late})
        self.assertEqual({cli: record["sessionId"] for cli, record in records.items()},
                         {nested: "local_nested", late: "local_late"})

    def test_destination_draft_in_another_conversation_does_not_block(self):
        # Claude saves drafts per conversation, so the destination's reload keeps this one.
        other = "local_" + str(uuid.uuid4())
        self.store.mutate(lambda s: [a.update(unsentDraft=True, selectedSessionId=other)
                                     for a in s["accounts"] if a["id"] == self.target["id"]])
        self.store.preflight_handoff("default", self.target["id"])
        self.assertEqual(self.prepare()["phase"], "preparing")

    def test_destination_draft_in_the_same_conversation_blocks(self):
        copy = "local_" + self.cli_id
        path = (Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"]
                / str(uuid.uuid4()) / (copy + ".json"))
        atomic_json(path, {"sessionId": copy, "cliSessionId": self.cli_id, "cwd": str(self.base)})
        self.store.mutate(lambda s: [a.update(unsentDraft=True, selectedSessionId=copy)
                                     for a in s["accounts"] if a["id"] == self.target["id"]])
        with self.assertRaises(RelayError) as caught:
            self.prepare()
        self.assertTrue(caught.exception.retryable)
        self.assertIn(self.target["label"], str(caught.exception))
        self.assertIn("unsent text", str(caught.exception))
        self.assertFalse(self.store.guard_path.exists())

    def test_unknown_destination_bundle_version_blocks_before_a_guard_is_written(self):
        from desktop import APP
        owned = str(self.base / "Claude.app/Contents/MacOS/Claude")
        self.store.mutate(lambda s: [a.update(desktopExecutable=owned) for a in s["accounts"] if a["id"] == self.target["id"]])
        with patch("desktop.desktop_version", side_effect=lambda bundle=APP: "5.11492.5" if bundle == APP else "999.0"):
            with self.assertRaises(RelayError):
                self.store.prepare_handoff("default", self.target["id"])
        self.assertFalse(self.store.guard_path.exists())

    def test_conflicting_handoffs_never_replace_guard(self):
        first = self.prepare()
        with self.assertRaises(RelayError):
            self.prepare()
        self.assertEqual(read_json(self.store.guard_path)["id"], first["id"])

    def test_closed_target_cannot_create_a_blocking_guard(self):
        self.store.mutate(lambda s: [a.update(desktopPid=None) for a in s["accounts"]
            if a["id"] == self.target["id"]])
        with self.assertRaises(RelayError):
            self.prepare()
        self.assertFalse(self.store.guard_path.exists())
        self.assertIsNone(guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_refresh_clears_readiness_for_an_exited_profile(self):
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            self.store.refresh_desktop()
        target = self.store.account(self.target["id"])
        self.assertIsNone(target["desktopPid"])
        self.assertFalse(target["desktopObserved"])

    def test_code_splash_without_an_account_identity_is_not_a_completed_login(self):
        self.store.mutate(lambda s: [a.update(desktopAccountUuid=None) for a in s["accounts"]
            if a["id"] == self.target["id"]])
        self.store.observe({"accessibilityEnabled": True, "profiles": [
            {"id": self.target["id"], "signedIn": True, "sessionId": None, "backgroundWork": False}]})
        target = self.store.account(self.target["id"])
        self.assertFalse(target["loggedIn"])
        self.assertFalse(target["desktopObserved"])

    def test_update_relaunch_without_profile_is_stopped_without_touching_original(self):
        owned = str(self.base / "app-bundles" / self.target["id"] / "Claude.app/Contents/MacOS/Claude")
        self.store.mutate(lambda s: [a.update(desktopExecutable=owned) for a in s["accounts"] if a["id"] == self.target["id"]])
        processes = [{"pid": 9991, "directory": None, "executable": owned},
                     {"pid": 9992, "directory": None, "executable": "/Applications/Claude.app/Contents/MacOS/Claude"}]
        with patch("desktop.desktop_processes", return_value=processes), patch("desktop.os.kill") as kill:
            self.store.refresh_desktop()
            kill.assert_called_once_with(9991, 15)
        target = self.store.account(self.target["id"])
        self.assertTrue(target["desktopIsolationError"])
        self.assertIsNone(target["desktopPid"])
        self.assertFalse(target["desktopObserved"])

    def test_correct_profile_restart_requires_a_fresh_observation(self):
        process = {"pid": 9993, "directory": self.target["desktopProfileDir"]}
        with patch("desktop.desktop_processes", return_value=[process]):
            self.store.refresh_desktop()
        target = self.store.account(self.target["id"])
        self.assertEqual(target["desktopPid"], 9993)
        self.assertFalse(target["desktopObserved"])

    def test_profile_update_pin_preserves_settings_and_does_not_select_third_party_mode(self):
        library = Path(self.target["desktopProfileDir"] + "-3p") / "configLibrary"
        applied = str(uuid.uuid4())
        atomic_json(library / "_meta.json", {"appliedId": applied, "other": "preserved"})
        atomic_json(library / (applied + ".json"), {"logLevel": "info"})
        self.store.pin_profile_updates(self.target)
        config = read_json(library / (applied + ".json"))
        self.assertEqual(config, {"logLevel": "info", "disableAutoUpdates": True})
        self.assertEqual(read_json(library / "_meta.json")["other"], "preserved")
        self.assertFalse((Path(self.target["desktopProfileDir"]) / "config.json").exists())

    def test_cached_remote_or_linked_conversations_cannot_be_adopted_as_local(self):
        original = read_json(self.source_record)
        for key in ("sshConfig", "wslConfig", "sshRemoteProcessId", "sshReattach", "remoteControlSpawn",
                    "spawnedFrom", "displayParentSessionId", "forkedFromSessionId"):
            with self.subTest(key=key):
                atomic_json(self.source_record, dict(original, **{key: "remote-or-linked"}))
                with self.assertRaises(RelayError):
                    self.prepare()
                self.assertFalse(self.store.guard_path.exists())

    def test_destination_settings_must_match_before_source_is_retired(self):
        source = read_json(self.source_record)
        source["effort"] = "high"
        atomic_json(self.source_record, source)
        transaction = self.prepare()
        path = self.import_target_fixture(transaction)
        matching = read_json(path)
        for key, value in (("cwd", str(self.base / "different-project")), ("model", "opus"),
                           ("effort", "low"), ("permissionMode", "bypassPermissions")):
            with self.subTest(key=key):
                atomic_json(path, dict(matching, **{key: value}))
                with patch("desktop.os.kill") as kill:
                    with self.assertRaises(RelayError):
                        self.store.commit_handoff(transaction["id"])
                    kill.assert_not_called()
                self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")

    def test_another_profile_terminal_writer_blocks_preparation(self):
        started = "Thu Nov 19 01:00:00 2026"
        atomic_json(Path(self.target["configDir"]) / "sessions" / "terminal.json",
            {"sessionId": self.cli_id, "pid": 424242, "procStart": started,
             "entrypoint": "cli", "status": "working"})
        with patch("desktop.process_alive", return_value=True), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout=started)), \
             patch("desktop.os.kill") as kill:
            with self.assertRaises(RelayError):
                self.prepare()
            kill.assert_not_called()
        self.assertFalse(self.store.guard_path.exists())

    def test_duplicate_destination_processes_cannot_become_permitted_writers(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        started = "Thu Nov 19 01:00:00 2026"
        for index in range(2):
            atomic_json(Path(self.target["configDir"]) / "sessions" / (str(index) + ".json"),
                {"sessionId": self.cli_id, "pid": 424242 + index, "procStart": started,
                 "entrypoint": "claude-desktop", "status": "idle"})
        with patch("desktop.process_alive", return_value=True), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout=started)), \
             patch("desktop.os.kill") as kill:
            with self.assertRaises(RelayError):
                self.store.commit_handoff(transaction["id"])
            kill.assert_not_called()

    def test_reused_source_pid_is_not_the_original_process(self):
        pid = 424242
        process = {"start": "Thu Nov 19 01:00:00 2026", "stopped": False}
        path = self.default / "sessions" / "source.json"
        record = {"sessionId": self.cli_id, "pid": pid, "procStart": process["start"],
                  "entrypoint": "claude-desktop", "status": "idle"}
        atomic_json(path, record)

        def ps(arguments, **_kwargs):
            return SimpleNamespace(stdout=process["start"] if arguments[-1] == "lstart=" else "/fixture/claude")

        def stop(*_args):
            process["stopped"] = True

        with patch("desktop.process_alive", side_effect=lambda value: value == os.getpid() or (value == pid and not process["stopped"])), \
             patch("desktop.subprocess.run", side_effect=ps), patch("desktop.os.kill", side_effect=stop) as kill:
            transaction = self.prepare()
            self.import_target_fixture(transaction)
            process["start"] = "Thu Nov 19 02:00:00 2026"
            atomic_json(path, dict(record, procStart=process["start"]))
            with self.assertRaises(RelayError):
                self.store.commit_handoff(transaction["id"])
            kill.assert_not_called()

    def test_restart_repairs_guard_after_interrupted_commit_write(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with patch.object(self.store, "save_session_guard", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.store.commit_handoff(transaction["id"])
        recovered = DesktopStore(self.store.root, self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            recovered.initialize_desktop()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNone(guard_prompt(recovered, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIsNotNone(guard_prompt(recovered, {"session_id": self.cli_id}))

    def test_restart_repairs_guard_after_interrupted_cancellation_write(self):
        transaction = self.prepare()
        with patch.object(self.store, "save_session_guard", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.store.cancel_handoff(transaction["id"])
        recovered = DesktopStore(self.store.root, self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            recovered.initialize_desktop()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIsNone(guard_prompt(recovered, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNotNone(guard_prompt(recovered, {"session_id": self.cli_id}))

    def test_corrupt_guard_blocks_only_its_own_session(self):
        self.prepare()
        path = self.store.root / "conversation-guards" / (self.cli_id + ".json")
        path.write_text("{")
        self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        self.assertIsNone(guard_prompt(self.store, {"session_id": str(uuid.uuid4())}))


if __name__ == "__main__":
    unittest.main()
