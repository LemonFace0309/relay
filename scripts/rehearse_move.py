#!/usr/bin/env python3
"""Rehearse a Desktop move on a private copy of real Relay data.

Copies Relay's state, both accounts' records for one conversation, its
transcript and the shared-tool state into a new temporary folder, then runs
Relay's real preflight -> prepare -> import -> commit code against that copy.
Only process control is stood in for: two harmless `claude`-named processes
play the source and destination engines, and stopping the source appends the
exit metadata given by the scenario, as Claude Code does when it quits.

Nothing outside the temporary folder is written. Run it with the system
Python, for example:

    /usr/bin/python3 -B scripts/rehearse_move.py 876df93cb94f default <cli-session-id>
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1] / "Engine"
sys.path.insert(0, str(ENGINE))

from desktop import DesktopStore, guard_prompt, verify_handoff_transcript  # noqa: E402
from remote_access import record_observation  # noqa: E402
from storage import RelayError, atomic_json, read_json  # noqa: E402

REAL_ROOT = Path.home() / "Library/Application Support/Claude Relay/Desktop"
REAL_DEFAULT = Path.home() / ".claude"


def utc_start(pid):
    output = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True,
                            env=dict(os.environ, TZ="UTC", LC_ALL="C"), timeout=3).stdout
    return " ".join(output.split())


class Sandbox:
    def __init__(self, source_id, target_id, cli_id, prefix_bytes=None, assume_idle=False):
        # Relay stores resolved paths; /var is a link to /private/var on macOS.
        self.dir = Path(tempfile.mkdtemp(prefix="relay-rehearsal-")).resolve()
        try:
            self._build(source_id, target_id, cli_id, prefix_bytes, assume_idle)
        except BaseException:
            shutil.rmtree(self.dir, ignore_errors=True)
            raise

    def _build(self, source_id, target_id, cli_id, prefix_bytes, assume_idle):
        for real in (REAL_ROOT, REAL_DEFAULT, Path.home() / "Library/Application Support/Claude"):
            if real.resolve() in self.dir.resolve().parents:
                raise SystemExit("Refusing to build the sandbox inside real Claude or Relay data.")
        self.cli_id, self.processes = cli_id, []
        self.root, self.default = self.dir / "relay", self.dir / "claude"
        self.original = self.dir / "desktop-original"
        state = read_json(REAL_ROOT / "state.json")
        real_accounts = {a["id"]: dict(a) for a in state["accounts"]}
        for account in state["accounts"]:
            if assume_idle:  # as when you switch: nothing typed and no turn running in either window
                account.update(unsentDraft=False, backgroundWork=False)
            real_profile = Path(account["desktopProfileDir"])
            if account.get("isDefault"):
                account["configDir"], account["desktopProfileDir"] = str(self.default), str(self.original)
            else:
                account["configDir"] = str(self.root / "profiles" / account["id"])
                account["desktopProfileDir"] = str(self.root / "desktop-profiles" / account["id"])
            profile = Path(account["desktopProfileDir"])
            profile.mkdir(parents=True, exist_ok=True)
            for name in ("config.json", "ccd-environment-config.json"):
                if (real_profile / name).is_file():
                    shutil.copy2(real_profile / name, profile / name)
            catalog = real_profile / "claude-code-sessions" / str(account.get("desktopAccountUuid"))
            for record_path in catalog.glob("*/local_*.json"):
                record = read_json(record_path, {})
                if record.get("cliSessionId") == cli_id:
                    copy = profile / record_path.relative_to(real_profile)
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(record_path, copy)
                    if account["id"] == source_id:
                        account["selectedSessionId"] = record["sessionId"]
            Path(account["configDir"], "sessions").mkdir(parents=True, exist_ok=True)
        transcripts = list((REAL_DEFAULT / "projects").glob("*/" + cli_id + ".jsonl"))
        if len(transcripts) != 1:
            raise SystemExit("Expected one transcript for %s, found %d." % (cli_id, len(transcripts)))
        self.transcript = self.default / "projects" / transcripts[0].parent.name / transcripts[0].name
        self.transcript.parent.mkdir(parents=True)
        with transcripts[0].open("rb") as source, self.transcript.open("wb") as copy:
            copy.write(source.read(prefix_bytes) if prefix_bytes else source.read())
        for account in state["accounts"]:
            if not account.get("isDefault"):
                os.symlink(self.default / "projects", Path(account["configDir"]) / "projects")
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("shared-tools.json",):
            if (REAL_ROOT / name).is_file():
                shutil.copy2(REAL_ROOT / name, self.root / name)
        guard = REAL_ROOT / "conversation-guards" / (cli_id + ".json")
        if guard.is_file():
            remapped = read_json(guard, {})
            for account in state["accounts"]:
                if remapped.get("permittedConfig") == real_accounts[account["id"]]["configDir"]:
                    remapped["permittedConfig"] = account["configDir"]
            atomic_json(self.root / "conversation-guards" / guard.name, remapped)
        atomic_json(self.root / "state.json", state)
        self.store = DesktopStore(self.root, self.default, self.original)
        # A copied system binary is killed outside /bin, so build a stand-in that waits for SIGTERM.
        source = self.dir / "stand-in.c"
        source.write_text("#include <unistd.h>\nint main(void) { for (;;) pause(); }\n")
        self.stand_in = self.dir / "stand-in"
        subprocess.run(["/usr/bin/cc", "-O2", "-o", str(self.stand_in), str(source)], check=True)

    def start_engine(self, account_id):
        """A stand-in idle Claude engine where Claude Desktop installs its SDK, with its session record."""
        account = self.store.account(account_id)
        engine = (Path(account["desktopProfileDir"]) / "claude-code" / "2.1.330" / "rehearsal01" /
                  "claude.app" / "Contents" / "MacOS" / "claude")
        if not engine.exists():  # macOS refuses rewrites of a binary that has run
            engine.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.stand_in, engine)
            os.chmod(engine, 0o755)
        # Detach it so the system reaps it on exit, as Claude Desktop reaps its engines.
        pid = int(subprocess.run(["/bin/sh", "-c", '"$0" </dev/null >/dev/null 2>&1 & echo $!', str(engine)],
                                 capture_output=True, text=True, check=True).stdout)
        started = utc_start(pid)
        self.processes.append((pid, started))
        atomic_json(Path(account["configDir"]) / "sessions" / ("%d.json" % pid), {
            "pid": pid, "sessionId": self.cli_id, "procStart": started,
            "entrypoint": "claude-desktop", "status": "idle", "kind": "interactive"})
        return pid

    def observe_remote_control_off(self, account_id):
        account = self.store.account(account_id)
        record_observation(self.store, account, session_id=account["selectedSessionId"],
                           pid=account["desktopPid"], enabled=False)

    def import_destination(self, transaction):
        """What Claude Desktop does when it opens claude://resume and restores settings."""
        target = self.store.account(transaction["target"])
        catalog = Path(target["desktopProfileDir"]) / "claude-code-sessions" / target["desktopAccountUuid"]
        existing = list(catalog.glob("*/" + transaction["nativeSessionId"] + ".json"))
        path = existing[0] if existing else catalog / str(uuid.uuid4()) / (transaction["nativeSessionId"] + ".json")
        record = read_json(path, {}) if existing else {}
        record.update(sessionId=transaction["nativeSessionId"], cliSessionId=self.cli_id, cwd=transaction["cwd"])
        for key in ("model", "effort", "permissionMode"):
            if transaction.get(key):
                record[key] = transaction[key]
        atomic_json(path, record)

    def move(self, source_id, target_id, flush_rows):
        """Run Relay's real move; stopping the source appends flush_rows."""
        source_engine = self.start_engine(source_id)
        self.start_engine(target_id)
        self.store.preflight_handoff(source_id, target_id)
        self.observe_remote_control_off(source_id)
        transaction = self.store.prepare_handoff(source_id, target_id, source_remote_enabled=False)["handoff"]
        self.import_destination(transaction)
        status = self.store.import_status(transaction["id"])["handoff"]
        if not (status["importReady"] and status["settingsReady"]):
            raise RelayError("The destination import was not recognised.")
        flush = b"".join(json.dumps(dict(row, sessionId=self.cli_id)).encode() + b"\n" for row in flush_rows)
        real_kill = os.kill

        def stop_with_exit_metadata(pid, sig):
            if pid == source_engine and sig == signal.SIGTERM:
                with self.transcript.open("ab") as stream:
                    stream.write(flush)
            return real_kill(pid, sig)

        self.observe_remote_control_off(source_id)
        try:
            with patch("desktop.os.kill", side_effect=stop_with_exit_metadata):
                committed = self.store.commit_handoff(transaction["id"])["handoff"]
        except RelayError:
            # What the app does after a failed commit: cancel, keeping the source usable.
            self.store.cancel_handoff(transaction["id"])
            source_config = self.store.account(source_id)["configDir"]
            with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": source_config}):
                if guard_prompt(self.store, {"session_id": self.cli_id}) is not None:
                    raise RelayError("The source stayed blocked after a cancelled move.")
            raise
        finally:
            self.stop_engines()
        source_config, target_config = (self.store.account(i)["configDir"] for i in (source_id, target_id))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": target_config}):
            if guard_prompt(self.store, {"session_id": self.cli_id}) is not None:
                raise RelayError("The destination is still blocked after the move.")
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": source_config}):
            if "continued" not in (guard_prompt(self.store, {"session_id": self.cli_id}) or ""):
                raise RelayError("The source can still write after the move.")
        self.store.mutate(lambda s: [a.update(selectedSessionId=committed["nativeSessionId"])
                                     for a in s["accounts"] if a["id"] == target_id])
        return committed

    def stop_engines(self):
        for pid, started in self.processes:
            # Only kill our own stand-in: a stopped one's ID may already belong to another process.
            if started and utc_start(pid) == started:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.processes.clear()
        for account in self.store.state()["accounts"]:
            for path in Path(account["configDir"], "sessions").glob("*.json"):
                path.unlink()

    def close(self, keep=False):
        self.stop_engines()
        if not keep:
            shutil.rmtree(self.dir)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source"), parser.add_argument("target"), parser.add_argument("cli_session_id")
    parser.add_argument("--prefix-bytes", type=int, help="Rehearse with the transcript cut at this size.")
    parser.add_argument("--flush", type=Path, help="JSON list of rows the stopping source appends.")
    parser.add_argument("--return-trip", action="store_true", help="Move it back afterwards.")
    parser.add_argument("--keep", action="store_true", help="Keep the sandbox for inspection.")
    parser.add_argument("--assume-idle", action="store_true",
                        help="Rehearse as if neither window had a draft or a running turn.")
    args = parser.parse_args()
    rows = json.loads(args.flush.read_text()) if args.flush else []
    sandbox = Sandbox(args.source, args.target, args.cli_session_id, args.prefix_bytes, args.assume_idle)
    try:
        moved = sandbox.move(args.source, args.target, rows)
        print("moved %s -> %s (%s)" % (args.source, args.target, moved["phase"]))
        if args.return_trip:
            back = sandbox.move(args.target, args.source, rows)
            print("moved %s -> %s (%s)" % (args.target, args.source, back["phase"]))
    except RelayError as error:
        print("STOPPED: %s" % error)
        sys.exit(1)
    finally:
        sandbox.close(keep=args.keep)


if __name__ == "__main__":
    main()
