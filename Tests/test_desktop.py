import json
import os
from pathlib import Path
import signal
import subprocess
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

    def switch(self):
        """Switch to the target and return the journal it leaves: the conversation on screen, moved."""
        self.store.switch_accounts("default", self.target["id"])
        return read_json(self.store.guard_path)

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

    def test_provisioning_failure_returns_the_created_account_for_repair(self):
        count = len(self.store.state()['accounts'])
        with patch('shared_tools.provision_account', side_effect=RelayError('temporary config conflict')):
            account = self.store.add_desktop_account()
        self.assertEqual(len(self.store.state()['accounts']), count + 1)
        self.assertIsNotNone(self.store.account(account['id']))
        self.assertTrue(account['toolSetupIssue'])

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

    def test_switch_leaves_destination_owned_records_alone(self):
        mine = self.saved_conversation("Already moved")
        path = self.guard(mine, phase="complete", permittedConfig=self.target["configDir"], source="default",
                          target=self.target["id"])
        before = path.read_bytes()
        self.store.switch_accounts("default", self.target["id"])
        self.assertEqual(path.read_bytes(), before)

    def test_switch_takes_over_a_move_an_older_relay_left_unfinished(self):
        stale, broken = self.saved_conversation("Half moved"), self.saved_conversation("Unreadable")
        atomic_json(self.store.guard_path, {"id": "stale", "phase": "preparing", "sessionId": stale, "source": "default",
                                            "target": self.target["id"]})
        self.guard(broken).write_text("{")
        self.store.switch_accounts("default", self.target["id"])
        for cli_id in (stale, broken):
            record = read_json(self.store.root / "conversation-guards" / (cli_id + ".json"))
            self.assertEqual((record["phase"], record["permittedConfig"]), ("complete", self.target["configDir"]))
        self.assertEqual(read_json(self.store.guard_path)["phase"], "complete")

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

    def test_switch_needs_the_targets_claude_app_signed_in(self):
        # The new account's app opens only after everything has moved, so its sign-in is checked first.
        self.store.mutate(lambda s: [a.update(desktopAccountUuid=None) for a in s["accounts"] if a["id"] == self.target["id"]])
        with self.assertRaisesRegex(RelayError, "Sign in to"):
            self.store.switch_accounts("default", self.target["id"])
        self.assertFalse((self.store.root / "conversation-guards" / (self.cli_id + ".json")).exists())

    def signals_during(self, action, then=None):
        """Run action with the real os.kill. Returns the signals Relay sent, by pid, and action's result.
        then(pid, sig) runs after each signal."""
        sent, real_kill = {}, os.kill

        def kill(pid, sig):
            if sig:
                sent.setdefault(pid, []).append(sig)
            real_kill(pid, sig)
            if sig and then:
                then(pid, sig)
        with patch("desktop.running_work", return_value=self.IDLE), patch("desktop.os.kill", side_effect=kill):
            result = action()
        return sent, result

    def signals_during_switch(self, then=None):
        return self.signals_during(lambda: self.store.switch_accounts("default", self.target["id"]), then)

    def test_switch_closes_the_targets_copy_without_letting_it_save(self):
        # An engine that closes normally re-saves what it loaded, and Claude Code keeps the newest values.
        shared = self.saved_conversation("Shared")
        owner = self.engine_in(self.default, shared)
        copy = self.engine_in(self.target["configDir"], shared)
        sent, _ = self.signals_during_switch()
        self.assertEqual(sent.get(copy["pid"]), [signal.SIGKILL])
        self.assertEqual(sent.get(owner["pid"]), [signal.SIGTERM])

    def test_switch_closes_the_sources_copy_of_a_conversation_the_target_owns_without_saving(self):
        # The target has been continuing it; the old account's engine only holds what it loaded back then.
        continued = self.saved_conversation("Continued in the target")
        self.guard(continued, phase="complete", permittedConfig=self.target["configDir"], source="default",
                   target=self.target["id"])
        copy = self.engine_in(self.default, continued)
        owner = self.engine_in(self.target["configDir"], continued)
        sent, _ = self.signals_during_switch()
        self.assertEqual(sent.get(copy["pid"]), [signal.SIGKILL])
        self.assertNotIn(owner["pid"], sent)

    def test_switch_lets_the_source_save_what_it_owns(self):
        mine = self.engine_in(self.default, self.saved_conversation("Mine"))
        sent, _ = self.signals_during_switch()
        self.assertEqual(sent.get(mine["pid"]), [signal.SIGTERM])

    def test_switch_closes_a_target_copy_that_started_during_the_switch(self):
        # The target's app can warm a copy while the old account's engines are still saving.
        shared = self.saved_conversation("Shared")
        owner = self.engine_in(self.default, shared)
        late = []

        def warm(pid, sig):
            if pid == owner["pid"] and not late:
                late.append(self.engine_in(self.target["configDir"], shared))
        sent, _ = self.signals_during_switch(then=warm)
        self.assertEqual(sent.get(late[0]["pid"]), [signal.SIGKILL])

    def test_switch_leaves_a_conversation_the_target_is_replying_in_where_it_is(self):
        # No owner record, so the prompt guard's rule decides who writes: a replying engine, else the oldest.
        # Here that's the target's; the old account's engine only holds what it loaded.
        theirs = self.saved_conversation("Replying in the target")
        copy = self.engine_in(self.default, theirs)
        writer = self.engine_in(self.target["configDir"], theirs, status="busy")
        sent, result = self.signals_during_switch()
        self.assertEqual(sent.get(copy["pid"]), [signal.SIGKILL])
        self.assertNotIn(writer["pid"], sent)
        self.assertFalse((self.store.root / "conversation-guards" / (theirs + ".json")).exists())

    def test_switch_leaves_a_conversation_whose_oldest_engine_is_the_targets_where_it_is(self):
        theirs = self.saved_conversation("Opened first in the target")
        writer = self.engine_in(self.target["configDir"], theirs)
        time.sleep(1.1)  # Process start times have one-second resolution.
        copy = self.engine_in(self.default, theirs)
        sent, _ = self.signals_during_switch()
        self.assertEqual(sent.get(copy["pid"]), [signal.SIGKILL])
        self.assertNotIn(writer["pid"], sent)

    def test_switch_closes_a_late_target_copy_even_while_claude_writes_another_record(self):
        shared = self.saved_conversation("Shared")
        owner = self.engine_in(self.default, shared)
        late = []

        def warm(pid, sig):
            if pid == owner["pid"] and not late:
                late.append(self.engine_in(self.target["configDir"], shared))
                (Path(self.target["configDir"]) / "sessions" / "99999.json").write_text("{")  # still being written
        sent, _ = self.signals_during_switch(then=warm)
        self.assertEqual(sent.get(late[0]["pid"]), [signal.SIGKILL])

    def test_before_an_app_quits_its_copies_of_other_accounts_conversations_close_without_saving(self):
        theirs = self.saved_conversation("Owned by the target")
        self.guard(theirs, phase="complete", permittedConfig=self.target["configDir"], source="default",
                   target=self.target["id"])
        copy = self.engine_in(self.default, theirs)
        terminal = self.engine_in(self.default, theirs, entrypoint="cli")  # Relay never stops a terminal session.
        mine = self.engine_in(self.default, self.saved_conversation("Mine"))
        sent, _ = self.signals_during(lambda: self.store.close_copies("default"))
        self.assertEqual(sent, {copy["pid"]: [signal.SIGKILL]})
        self.assertNotIn(terminal["pid"], sent)
        self.assertNotIn(mine["pid"], sent)

    def test_before_an_app_quits_its_copy_of_what_another_engine_writes_closes_without_saving(self):
        shared = self.saved_conversation("Written in the target")
        copy = self.engine_in(self.default, shared)
        self.engine_in(self.target["configDir"], shared, status="busy")
        sent, _ = self.signals_during(lambda: self.store.close_copies("default"))
        self.assertEqual(sent, {copy["pid"]: [signal.SIGKILL]})
        sent, _ = self.signals_during(lambda: self.store.close_copies(self.target["id"]))
        self.assertEqual(sent, {})

    def test_closing_copies_leaves_a_conversation_being_moved_alone(self):
        moving = self.saved_conversation("Moving")
        self.guard(moving, phase="preparing", source=self.target["id"], target="default")
        self.engine_in(self.default, moving)
        sent, _ = self.signals_during(lambda: self.store.close_copies("default"))
        self.assertEqual(sent, {})

    def test_switch_stops_destination_copies_whatever_they_are_doing(self):
        from storage import process_alive
        shared = self.saved_conversation("Shared")
        self.guard(shared, phase="complete", permittedConfig=self.store.account("default")["configDir"],
                   source=self.target["id"], target="default")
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

    def test_switch_reports_only_the_conversation_it_moved_this_time(self):
        first = self.store.switch_accounts("default", self.target["id"])
        self.assertEqual(first["opened"], read_json(self.store.guard_path)["id"])
        self.store.mutate(lambda s: [a.update(selectedSessionId=None) for a in s["accounts"]])
        back = self.store.switch_accounts(self.target["id"], "default")
        again = self.store.switch_accounts("default", self.target["id"])  # the journal still names the first move
        self.assertEqual((back["opened"], again["opened"]), (None, None))

    def test_switch_leaves_settings_alone_for_a_conversation_the_target_already_owns(self):
        # The old account's record is stale: the conversation has been continuing in the target.
        self.guard(self.cli_id, phase="complete", permittedConfig=self.target["configDir"], source="default",
                   target=self.target["id"])
        result = self.store.switch_accounts("default", self.target["id"])
        journal = read_json(self.store.guard_path)
        self.assertEqual(result["opened"], journal["id"])
        self.assertEqual((journal.get("model"), journal.get("effort"), journal.get("permissionMode")), (None, None, None))

    def test_a_conversation_being_moved_refuses_prompts_even_where_the_last_move_left_it(self):
        # The journal names the conversation you were last in; while a switch claims it, the claim wins.
        source_config = self.store.account("default")["configDir"]
        atomic_json(self.store.guard_path, {"id": "last", "phase": "complete", "sessionId": self.cli_id,
                                            "source": self.target["id"], "target": "default", "permittedConfig": source_config})
        self.guard(self.cli_id, phase="preparing", source="default", target=self.target["id"])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": source_config}):
            self.assertIn("Wait", guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_switch_stops_an_engine_that_started_after_it_first_looked(self):
        from storage import process_alive
        real, late = DesktopStore._live_engines, []

        def scan(store, accounts, **options):
            found = real(store, accounts, **options)
            if not late:  # The conversation on screen starts replying just after Relay's first look.
                late.append(self.engine_in(self.default, self.cli_id, status="busy"))
            return found
        with patch.object(DesktopStore, "_live_engines", scan):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(process_alive(late[0]["pid"]))
        self.assertEqual(result["paused"], [self.base.name])

    def test_switch_keeps_a_conversation_whose_engine_it_cannot_match_to_claudes_record(self):
        from storage import process_alive
        engine = self.engine_in(self.default, self.cli_id)
        atomic_json(Path(self.default) / "sessions" / (str(engine["pid"]) + ".json"),
                    dict(engine, procStart="Mon Jan  1 00:00:00 2001"))
        result = self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(engine["pid"]))
        self.assertEqual(result["kept"], [{"title": self.base.name, "reason": "Relay couldn’t check its engine"}])
        self.assertFalse((self.store.root / "conversation-guards" / (self.cli_id + ".json")).exists())
        self.assertIsNone(result["opened"])

    def test_an_engine_relay_cannot_check_in_time_is_never_stopped(self):
        from storage import process_alive
        engine = self.engine_in(self.default, self.saved_conversation("Quiet"))
        real_run = subprocess.run

        def run(command, *args, **kwargs):
            if command[:1] == ["/bin/ps"] and str(engine["pid"]) in command:
                raise subprocess.TimeoutExpired(command, 3)
            return real_run(command, *args, **kwargs)
        with patch("desktop.subprocess.run", side_effect=run):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(process_alive(engine["pid"]))
        self.assertIn({"title": "Quiet", "reason": "Relay couldn’t check its engine"}, result["kept"])

    def test_switch_waits_while_claude_is_writing_an_engine_record(self):
        path = Path(self.default) / "sessions" / "123.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"pid": 1')
        with self.assertRaises(RelayError) as caught:
            self.store.switch_accounts("default", self.target["id"])
        self.assertTrue(caught.exception.retryable)
        self.assertFalse((self.store.root / "conversation-guards" / (self.cli_id + ".json")).exists())

    def test_switch_ignores_an_old_unreadable_engine_record(self):
        path = Path(self.default) / "sessions" / "123.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"pid": 1')
        os.utime(path, (time.time() - 60, time.time() - 60))
        self.assertEqual(self.store.switch_accounts("default", self.target["id"])["moved"], [self.base.name])

    def test_switch_keeps_a_conversation_open_in_a_terminal_under_either_account(self):
        from storage import process_alive
        for terminal_config in (self.default, self.target["configDir"]):
            with self.subTest(terminal=str(terminal_config)):
                shared = self.saved_conversation("Also in a terminal")
                desktop_engine = self.engine_in(self.default, shared)
                terminal = self.engine_in(terminal_config, shared, entrypoint="cli")
                result = self.store.switch_accounts("default", self.target["id"])
                self.assertTrue(process_alive(desktop_engine["pid"]) and process_alive(terminal["pid"]))
                self.assertIn({"title": "Also in a terminal", "reason": "it’s open in a terminal"}, result["kept"])
                self.assertFalse((self.store.root / "conversation-guards" / (shared + ".json")).exists())

    def test_switch_finishes_when_an_engine_exits_just_before_it_is_stopped(self):
        engine = self.engine_in(self.default, self.saved_conversation("Quiet"))
        real_kill = os.kill

        def kill(pid, sig):
            if sig == signal.SIGTERM and pid == engine["pid"]:
                real_kill(pid, signal.SIGKILL)  # It exits on its own first.
                time.sleep(0.2)
                raise ProcessLookupError()
            return real_kill(pid, sig)
        with patch("desktop.os.kill", side_effect=kill):
            result = self.store.switch_accounts("default", self.target["id"])
        self.assertIn("Quiet", result["moved"])
        self.assertEqual(read_json(self.store.guard_path)["sessionId"], self.cli_id)
        self.assertEqual(self.store.state()["preferredAccountId"], self.target["id"])

    def test_switch_needs_the_prompt_guard_installed(self):
        self.store.mutate(lambda s: s["desktop"].update(integrationInstalled=False))
        with self.assertRaises(RelayError):
            self.store.switch_accounts("default", self.target["id"])
        self.assertFalse(self.store.guard_path.exists())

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
        self.assertIn("Relay couldn’t check its engine", [k["reason"] for k in result["kept"]])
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

    def test_switch_finishes_what_it_started_when_a_later_step_fails(self):
        from storage import process_alive
        one = self.engine_in(self.default, self.saved_conversation("One"))
        two = self.engine_in(self.default, self.saved_conversation("Two"))
        real_kill, signalled = os.kill, []

        def kill(pid, sig):
            if sig == signal.SIGTERM:
                signalled.append(pid)
                if len(signalled) == 2:
                    raise RuntimeError("unexpected")
            return real_kill(pid, sig)
        with patch("desktop.os.kill", side_effect=kill):
            with self.assertRaises(RuntimeError):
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

    def test_reload_blockers_include_background_work_shown_in_the_window(self):
        self.store.mutate(lambda s: [a.update(backgroundWork=True) for a in s["accounts"] if a["id"] == "default"])
        with patch("desktop.running_work", return_value={"commands": 0, "openTasks": 0, "recentTasks": 0}):
            self.assertTrue(self.store.reload_blockers("default"))

    def test_import_status_waits_for_the_saved_effort_value(self):
        source = read_json(self.source_record); source['effort'] = 'medium'; atomic_json(self.source_record, source)
        transaction = self.switch()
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
        transaction = self.switch()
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
        transaction = self.switch()
        self.import_target_fixture(transaction)
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["settingsReady"])

    def test_import_status_names_the_settings_that_differ(self):
        source = read_json(self.source_record)
        source.update(effort="max", permissionMode="bypassPermissions", bypassChosenInApp=True)
        atomic_json(self.source_record, source)
        transaction = self.switch()
        destination = self.import_target_fixture(transaction)
        record = read_json(destination)
        record.update(effort="max", permissionMode="acceptEdits")
        atomic_json(destination, record)
        self.assertEqual(self.store.import_status(transaction["id"])["handoff"]["settingsMismatch"], ["permissionMode"])

    def test_guard_uses_an_immutable_helper_outside_the_application_bundle(self):
        import shlex
        settings = read_json(self.default / "settings.json", {})
        command = settings["hooks"]["UserPromptSubmit"][-1]["hooks"][0]["command"]
        helper = Path(shlex.split(command)[1])
        self.assertTrue(helper.is_file())
        self.assertTrue(str(helper).startswith(str(self.store.root / "integration")))
        self.assertEqual(helper.read_bytes(), (Path(__file__).resolve().parents[1] / "Engine/relay.py").read_bytes())

    def test_preparing_blocks_both_writers_but_never_unrelated_sessions(self):
        self.guard(self.cli_id, phase="preparing", source="default", target=self.target["id"])
        self.assertIn("Wait", guard_prompt(self.store, {"session_id": self.cli_id}))
        self.assertIsNone(guard_prompt(self.store, {"session_id": str(uuid.uuid4())}))

    def test_encrypted_code_environment_override_is_not_read_or_decrypted(self):
        atomic_json(Path(self.target["desktopProfileDir"]) / "ccd-environment-config.json", {"envVars": "opaque-encrypted-data"})
        with self.assertRaises(RelayError) as caught:
            self.store.switch_accounts("default", self.target["id"])
        self.assertIn("environment overrides", str(caught.exception))
        self.assertNotIn("opaque-encrypted-data", str(caught.exception))
        self.assertFalse(self.store.guard_path.exists())

    def test_destination_prompt_after_a_cancelled_move_says_the_move_did_not_finish(self):
        # On 2026-11-21 a cancelled move told the destination "this conversation
        # continued in your other Claude account", which read like it had moved.
        self.guard(self.cli_id, phase="cancelled", permittedConfig=str(self.default), source="default", target=self.target["id"])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            message = guard_prompt(self.store, {"session_id": self.cli_id})
        self.assertIn("didn’t finish", message)
        self.assertNotIn("continued", message)

    def test_successful_move_resumes_automatic_switching_that_relay_paused(self):
        # Two failed automatic switches pause the setting; it must not stay off forever.
        self.store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
        self.store.set_automatic(True)
        self.store.set_automatic(False, paused=True)
        self.assertFalse(self.store.state()["automaticSwitching"])
        self.assertEqual(self.switch()["phase"], "complete")
        self.assertTrue(self.store.state()["automaticSwitching"])

    def test_move_into_an_account_at_its_limit_keeps_automatic_switching_paused(self):
        # Resuming here would bounce the conversation straight back out of that account.
        self.store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
        self.store.set_automatic(True)
        self.store.set_automatic(False, paused=True)
        self.store.write_usage(self.target, {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": time.time() + 3600}}})
        self.assertEqual(self.switch()["phase"], "complete")
        self.assertFalse(self.store.state()["automaticSwitching"])

    def test_successful_move_keeps_automatic_switching_off_when_you_turned_it_off(self):
        self.store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
        self.store.set_automatic(True)
        self.store.set_automatic(False)
        self.assertEqual(self.switch()["phase"], "complete")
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

    def ledger_row(self, artifact, **entry):
        base = {"savedAt": 1, "stampHighWater": None, "everBaselined": True, "everHadThreads": False,
                "turnTimestamps": [], "threads": []}
        return {"type": "artifact-autoreact-ledger", "sessionId": self.cli_id, "v": 1,
                "accountUuid": self.account_uuid, "artifacts": {artifact: dict(base, **entry)}}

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
        self.store.switch_accounts("default", self.target["id"])  # with nothing readable on screen to open
        self.assertFalse(self.store.guard_path.exists())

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

    def test_switch_leaves_an_on_screen_conversation_that_cannot_move(self):
        original = read_json(self.source_record)
        for key in ("sshConfig", "wslConfig", "sshRemoteProcessId", "sshReattach", "remoteControlSpawn",
                    "spawnedFrom", "displayParentSessionId", "forkedFromSessionId"):
            with self.subTest(key=key):
                atomic_json(self.source_record, dict(original, **{key: "remote-or-linked"}))
                result = self.store.switch_accounts("default", self.target["id"])
                self.assertEqual((result["moved"], len(result["kept"])), ([], 1))
                self.assertFalse(self.store.guard_path.exists())
                self.assertFalse((self.store.root / "conversation-guards" / (self.cli_id + ".json")).exists())

    def test_restart_copies_the_journal_into_its_conversation_record(self):
        atomic_json(self.store.guard_path, {"id": "x", "phase": "complete", "sessionId": self.cli_id, "source": "default",
                                            "target": self.target["id"], "permittedConfig": self.target["configDir"]})
        recovered = DesktopStore(self.store.root, self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            recovered.initialize_desktop()
        record = read_json(self.store.root / "conversation-guards" / (self.cli_id + ".json"))
        self.assertEqual((record["phase"], record["permittedConfig"]), ("complete", self.target["configDir"]))

    def test_corrupt_guard_blocks_only_its_own_session(self):
        path = self.store.root / "conversation-guards" / (self.cli_id + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{")
        self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        self.assertIsNone(guard_prompt(self.store, {"session_id": str(uuid.uuid4())}))



if __name__ == "__main__":
    unittest.main()
