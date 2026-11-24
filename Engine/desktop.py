"""Official Claude Desktop profiles and a guarded, reversible conversation handoff.

Never reads cookies, OAuth caches, or Keychain items. Native UI/Apple Events live in Swift.
"""
from __future__ import annotations
import calendar
from email.utils import parsedate
import json
import re
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import time
import uuid

from storage import (Store, RelayError, account_environment, atomic_json, identifier, locked,
                     process_alive, read_json, remaining)
from engine_work import describe_work, running_work

SUPPORTED_DESKTOP_VERSIONS = {"5.11492.5", "6.6395.1", "6.28899.2", "6.28899.6"}


def desktop_version_supported(version):
    """Accept a validated Claude build and its later patch releases.

    Claude updates itself between builds; a patch release of a build whose
    session records and UI were checked keeps working. A new build still
    needs validation, and the snapshot explains why moves are paused.
    """
    if version in SUPPORTED_DESKTOP_VERSIONS:
        return True
    parts = version.split(".") if isinstance(version, str) else []
    if len(parts) != 3 or not all(re.fullmatch(r"[0-9]+", part) for part in parts):
        return False
    return any(known.split(".")[:2] == parts[:2] and int(parts[2]) >= int(known.split(".")[2])
               for known in SUPPORTED_DESKTOP_VERSIONS)
APP = Path("/Applications/Claude.app")
EXECUTABLE = APP / "Contents/MacOS/Claude"


def desktop_version(bundle=APP):
    try:
        return plistlib.loads((bundle / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]
    except (OSError, ValueError, KeyError):
        return None


def _version_issue(state):
    """Explain an unvalidated Claude update instead of silently pausing moves and history."""
    # Every account counts: history skips an unvalidated copy even while it is closed.
    labels = {}
    for account in state["accounts"]:
        version = account.get("desktopVersion")
        if isinstance(version, str) and version and not desktop_version_supported(version):
            labels.setdefault(version, []).append(account.get("label") or account["id"])
    main = state["desktop"].get("version")
    if isinstance(main, str) and main and not desktop_version_supported(main):
        labels.setdefault(main, [])
    if not labels:
        return None
    version = sorted(labels)[0]
    who = " (%s)" % ", ".join(labels[version]) if labels[version] else ""
    return ("Claude %s%s hasn’t been checked with Relay yet, so moves involving it and its shared history "
            "are paused until Relay is updated. Your conversations are safe." % (version, who))


def _title_for_cli(account, cli_id):
    """The sidebar name of the conversation that runs this CLI session in this account."""
    if not account or not account.get("desktopProfileDir") or not account.get("desktopAccountUuid"):
        return None
    root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
    likely = [account.get("selectedSessionId"), "local_" + str(cli_id)]
    for session_id in likely:
        if isinstance(session_id, str) and session_id.startswith("local_"):
            for path in root.glob("*/" + session_id + ".json"):
                try:
                    record = read_json(path, {})
                except RelayError:
                    continue
                if isinstance(record, dict) and record.get("cliSessionId") == cli_id:
                    return _conversation_title(account, session_id)
    record = _records_for_cli(account, {cli_id}).get(cli_id)
    return _conversation_title(account, record.get("sessionId")) if record else None


_CLI_SESSION_KEY = re.compile(rb'"cliSessionId"\s*:\s*"([^"\\]*)"')


def _records_for_cli(account, wanted):
    """The account's saved conversation records for the wanted CLI sessions, by CLI session."""
    records = {}
    if not wanted or not account or not account.get("desktopProfileDir") or not account.get("desktopAccountUuid"):
        return records
    root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
    for path in root.glob("*/local_*.json"):
        # Records run to hundreds of KB, and each names its own CLI session near the top. With only the
        # opening brace before it, the key is top-level, so an unwanted record is skipped unparsed.
        try:
            with path.open("rb") as stream:
                head = stream.read(4096)
        except OSError:
            continue
        key = _CLI_SESSION_KEY.search(head)
        if key and head.count(b"{", 0, key.start()) == 1 and b"[" not in head[:key.start()] \
                and key.group(1).decode("utf-8", "replace") not in wanted:
            continue
        try:
            record = read_json(path, {})
        except RelayError:
            continue
        cli_id = record.get("cliSessionId") if isinstance(record, dict) else None
        if isinstance(cli_id, str) and cli_id in wanted:
            records.setdefault(cli_id, record)
    return records


def _selected_record(account):
    """The saved record of the conversation open in this account's front window, or None."""
    session_id = (account or {}).get("selectedSessionId")
    if not isinstance(session_id, str) or not session_id.startswith("local_") or not account.get("desktopProfileDir") \
            or not account.get("desktopAccountUuid"):
        return None
    root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
    for path in root.glob("*/" + session_id + ".json"):
        try:
            record = read_json(path, {})
        except RelayError:
            continue
        if isinstance(record, dict):
            return record
    return None


def _selected_cli(account):
    """The CLI session behind the conversation open in this account's front window."""
    return (_selected_record(account) or {}).get("cliSessionId")


def _conversation_title(account, session_id):
    """The name Claude's sidebar shows: the title, or the folder of an untitled chat."""
    if not isinstance(session_id, str) or not session_id.startswith("local_"):
        return None
    try:
        uuid.UUID(session_id.removeprefix("local_"))
    except ValueError:
        return None
    if not account.get("desktopProfileDir") or not account.get("desktopAccountUuid"):
        return None
    root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
    for path in root.glob("*/" + session_id + ".json"):
        try:
            record = read_json(path, {})
        except RelayError:
            return None
        if not isinstance(record, dict):
            return None
        title = record.get("title") if isinstance(record.get("title"), str) else ""
        if not title.strip() and isinstance(record.get("cwd"), str):
            title = Path(record["cwd"]).name
        return title.strip()[:80] or None
    return None


def desktop_processes():
    output = subprocess.run(["/bin/ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=5).stdout
    processes = []
    for line in output.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        # Do not return arbitrary command lines to the app or diagnostics.
        command = parts[1]
        executable_end = command.find("/Contents/MacOS/Claude")
        if executable_end < 0:
            continue
        executable_end += len("/Contents/MacOS/Claude")
        if executable_end < len(command) and command[executable_end] != " ":
            continue
        executable = command[:executable_end]
        marker = "--user-data-dir="
        directory = command.split(marker, 1)[1].split(" --", 1)[0].split(" claude:", 1)[0].strip() if marker in command else None
        processes.append({"pid": int(parts[0]), "directory": directory, "executable": executable})
    return processes


class DesktopStore(Store):
    def __init__(self, root=None, default=None, original_desktop=None):
        parent = Path(os.environ.get("RELAY_HOME") or Path.home() / "Library/Application Support/Claude Relay")
        super().__init__(root or parent / "Desktop", default)
        self.original_desktop = Path(original_desktop or os.environ.get("RELAY_DESKTOP_ORIGINAL") or
                                     Path.home() / "Library/Application Support/Claude").resolve()
        self.guard_path = self.root / "handoff.json"

    def initialize_desktop(self):
        state = self.initialize()
        if "desktop" not in state:
            self.mutate(lambda s: s.update(desktop={"version": desktop_version(), "accessibilityEnabled": False,
                "handoffVerified": False, "integrationInstalled": False}, automaticSwitching=False))
        if not self.state()["accounts"] and not self.state().get("initialized"):
            config = read_json(self.original_desktop / "config.json", {})
            account_uuid = config.get("lastKnownAccountUuid")
            cli = read_json(self.default.parent / ".claude.json", {}).get("oauthAccount", {})
            email = cli.get("emailAddress") if cli.get("accountUuid") == account_uuid else None
            account = {"id": "default", "label": "Personal", "configDir": str(self.default), "isDefault": True,
                "desktopProfileDir": str(self.original_desktop), "desktopAccountUuid": account_uuid,
                "email": email, "loggedIn": bool(account_uuid), "subscriptionType": None,
                "plan": cli.get("planDisplayName") if email else None, "createdAt": time.time()}
            self.mutate(lambda s: s.update(accounts=[account], preferredAccountId="default", initialized=True))
        self.refresh_desktop()
        self.reconcile_guard()
        self.audit_continuity()
        from shared_tools import refresh_status
        refresh_status(self)
        return self.snapshot()

    def audit_continuity(self):
        issues = {}
        for account in self.state()["accounts"]:
            if account.get("isDefault"):
                issues[account["id"]] = []
                continue
            path = Path(account["configDir"])
            if path.resolve() != (self.profiles / identifier(account["id"])).resolve():
                issues[account["id"]] = ["profile location"]
                continue
            conflicts = self.portable_conflicts(path)
            if not conflicts:
                try:
                    self.prepare_profile(account["id"])
                except (RelayError, OSError):
                    conflicts = self.portable_conflicts(path) or ["shared folders"]
            issues[account["id"]] = conflicts
        projects = self.default / "projects"
        count = sum((p / "memory").is_dir() for p in projects.iterdir()) if projects.is_dir() else 0
        def update(state):
            for account in state["accounts"]:
                account["continuityIssues"] = issues.get(account["id"], [])
            state["desktop"]["sharedProjectMemoryCount"] = count
        self.mutate(update)

    def workspace_target(self):
        from workspace import resolve_account
        return resolve_account(self)

    def open_workspace(self):
        account = self.workspace_target()
        pointer = self.state().get("workspace", {})
        cold = not process_alive(account.get("desktopPid"))
        resume = pointer.get("cliSessionId") if account.get("resumeCurrentWorkspace") and (cold or pointer.get("accountId") != account["id"]) else None
        if resume:
            try:
                resume = str(uuid.UUID(resume))
            except (ValueError, TypeError, AttributeError):
                resume = None
        if resume and account.get("unsentDraft"):
            if pointer.get("accountId") != account["id"]:
                raise RelayError("Your conversation is in %s, which has an unsent draft. Open that account in Relay to keep both drafts intact." % account["label"])
            # Let the same profile restore its saved composer without navigating away.
            resume = None
        self.open_profile(account["id"])
        return dict(self.snapshot(), launchAccountId=account["id"], launchSessionId=resume, launchNeedsReady=cold)

    def reconcile_guard(self):
        with locked(self.root / "handoff.lock"):
            current = read_json(self.guard_path, {})
            if current.get("sessionId") and current.get("phase") in {"preparing", "complete", "cancelled"}:
                self.save_session_guard(current)

    def refresh_desktop(self):
        processes = desktop_processes()
        def update(state):
            state.pop("remoteAccess", None)  # Relay stopped coordinating Remote Control in 0.3.5.
            for account in state["accounts"]:
                for key in ("remoteControlMethod", "remoteControlObservation", "remoteSetupIssue"):
                    account.pop(key, None)
                directory = Path(account["desktopProfileDir"])
                config = read_json(directory / "config.json", {})
                identity = config.get("lastKnownAccountUuid")
                if identity and identity != account.get("desktopAccountUuid"):
                    account["desktopAccountUuid"] = identity
                    account["desktopObserved"] = False
                    (self.usage / (account["id"] + ".json")).unlink(missing_ok=True)
                    account["loggedIn"] = True
                executable = account.get("desktopExecutable", str(EXECUTABLE))
                # Squirrel can drop Chromium's profile argument when it relaunches.
                # A Relay-owned app copy must never silently become the default app.
                misplaced = [p for p in processes if not account.get("isDefault") and
                    p.get("executable") == executable and p["directory"] != str(directory)]
                for process in misplaced:
                    try:
                        os.kill(process["pid"], signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                account["desktopIsolationError"] = bool(misplaced)
                matches = [p["pid"] for p in processes
                    if p.get("executable", executable) == executable and
                       ((p["directory"] is None and account.get("isDefault")) or p["directory"] == str(directory))]
                previous_pid = account.get("desktopPid")
                account["desktopPid"] = matches[0] if len(matches) == 1 and not misplaced else None
                account["desktopAmbiguous"] = len(matches) > 1
                if account["desktopPid"] is None or account["desktopPid"] != previous_pid:
                    account["desktopObserved"] = False
                if account["desktopPid"] != previous_pid:
                    account["historyPendingReload"] = False
                bundle = Path(executable).parents[2]
                account["desktopVersion"] = desktop_version(bundle)
                # None means unknown (unreadable); only a known unvalidated build blocks a move.
                account["desktopVersionValidated"] = (desktop_version_supported(account["desktopVersion"])
                                                      if account["desktopVersion"] else None)
            state["desktop"]["version"] = desktop_version()
            state["desktop"]["versionValidated"] = (desktop_version_supported(state["desktop"]["version"])
                                                    if state["desktop"]["version"] else None)
            state["desktopVersionIssue"] = _version_issue(state)
        self.mutate(update)

    def synchronize_history(self):
        from history import synchronize
        if desktop_version_supported(self.state()["desktop"].get("version")):
            synchronize(self)

    def snapshot(self):
        snapshot = super().snapshot()
        snapshot["claudeInstalled"] = APP.exists()
        handoff = read_json(self.guard_path, None)
        if handoff:
            snapshot["handoff"] = handoff
        return snapshot

    def add_desktop_account(self):
        account = self.add_account("Account " + str(len(self.state()["accounts"]) + 1))
        directory = self.root / "desktop-profiles" / account["id"]
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.mutate(lambda s: [a.update(desktopProfileDir=str(directory), desktopObserved=False)
                              for a in s["accounts"] if a["id"] == account["id"]])
        from shared_tools import provision_account
        # Return the created identity even if optional workspace provisioning
        # needs repair; retrying Add must never create a duplicate profile.
        try:
            provision_account(self, account["id"])
        except (RelayError, OSError):
            self.mutate(lambda s: [a.update(toolSetupIssue='Sync shared tools in Relay Settings to finish setup.')
                for a in s['accounts'] if a['id'] == account['id']])
        return self.account(account["id"])

    def open_profile(self, account_id):
        account = self.account(account_id)
        if not account:
            raise RelayError("This account is no longer connected.")
        self.refresh_desktop()
        self.synchronize_history()
        account = self.account(account_id)
        if account.get("desktopAmbiguous"):
            raise RelayError("More than one Claude process is using this app profile. Close the extra instance before opening it again.")
        if account.get("desktopPid"):
            return account["desktopPid"]
        if not EXECUTABLE.exists():
            raise RelayError("Install the Claude desktop app to connect this account.")
        executable = EXECUTABLE
        if not account.get("isDefault"):
            self.pin_profile_updates(account)
            # Keep a distinct OS application URL without patching the vendor bundle.
            # APFS clones share the installed application's disk blocks.
            bundle = self.root / "app-bundles" / identifier(account_id) / "Claude.app"
            bundle.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not bundle.exists():
                subprocess.run(["/bin/cp", "-cR", str(APP), str(bundle)], check=True, timeout=60)
            subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            executable = bundle / "Contents/MacOS/Claude"
            self.mutate(lambda s: [a.update(desktopExecutable=str(executable)) for a in s["accounts"] if a["id"] == account_id])
        args = [str(executable)]
        if not account.get("isDefault"):
            args.append("--user-data-dir=" + account["desktopProfileDir"])
        child = subprocess.Popen(args, env=account_environment(account), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.mutate(lambda s: [a.update(desktopPid=child.pid) for a in s["accounts"] if a["id"] == account_id])
        return child.pid

    def pin_profile_updates(self, account):
        # This vendor-recognized 1p configuration is scoped to our private profile.
        # It prevents native update relaunches from discarding --user-data-dir.
        # Updating the original /Applications app remains the user's normal workflow.
        library = Path(account["desktopProfileDir"] + "-3p") / "configLibrary"
        meta = read_json(library / "_meta.json", {})
        if meta.get("hybridPointer"):
            raise RelayError("This profile has its own managed configuration. Relay could not pin its app version safely.")
        applied = meta.get("appliedId") or str(uuid.uuid5(uuid.NAMESPACE_URL, "com.charles.clauderelay/" + account["id"]))
        try:
            applied = str(uuid.UUID(applied))
        except (ValueError, TypeError, AttributeError):
            raise RelayError("This profile’s update configuration could not be verified.")
        path = library / (applied + ".json")
        config = read_json(path, {})
        config["disableAutoUpdates"] = True
        atomic_json(path, config)
        atomic_json(library / "_meta.json", dict(meta, appliedId=applied))

    def observe(self, payload):
        def update(state):
            state["desktop"]["accessibilityEnabled"] = payload.get("accessibilityEnabled") is True
            seen_identities = {}
            for account in state["accounts"]:
                observation = next((o for o in payload.get("profiles", []) if o.get("id") == account["id"]), None)
                if observation:
                    if isinstance(observation.get("signedIn"), bool):
                        confirmed = observation["signedIn"] and bool(account.get("desktopAccountUuid"))
                        account["desktopObserved"] = confirmed
                        account["loggedIn"] = confirmed
                    account["selectedSessionId"] = observation.get("sessionId")
                    account["selectedTitle"] = _conversation_title(account, account["selectedSessionId"])
                    account["backgroundWork"] = observation.get("backgroundWork") is True
                    account["unsentDraft"] = observation.get("hasDraft") is True
                    if isinstance(observation.get("usage"), dict):
                        self.write_usage(account, {"rate_limits": observation["usage"],
                                                   "listed": observation.get("usageListed")})
                    if observation.get("plan") in {"Pro", "Max", "Ultra", "Team", "Enterprise"}:
                        account["plan"] = observation["plan"]
                identity = account.get("desktopAccountUuid")
                account.pop("duplicateOf", None)
                if identity and account.get("loggedIn"):
                    if identity in seen_identities:
                        account["duplicateOf"] = seen_identities[identity]
                    else:
                        seen_identities[identity] = account["id"]
        self.mutate(update)
        observed = [account for account in (self.account(o.get("id")) for o in payload.get("profiles", [])) if account]
        owners = self._owners() if observed else {}
        counts = {account["id"]: self._carry_count(account, owners) for account in observed}
        if counts:
            self.mutate(lambda state: [a.update(carryCount=counts[a["id"]]) for a in state["accounts"] if a["id"] in counts])
        self.synchronize_history()
        foreground = payload.get("activeAccountId")
        if foreground and any(o.get("id") == foreground and o.get("signedIn") is True
                              for o in payload.get("profiles", [])):
            from workspace import record_focus
            record_focus(self, foreground)

    STOP_SECONDS = 8
    # The conversation kinds that cannot move: a switch leaves them where they are and says why.
    EXCLUDED_KINDS = (
        (("sshConfig", "wslConfig", "sshRemoteProcessId", "sshReattach", "remoteControlSpawn"), "it runs on another machine"),
        (("worktreePath", "worktreeLazy", "parentSessionId", "sideSessionNotes", "spawnedFrom",
          "displayParentSessionId", "forkedFromSessionId"), "it has a worktree or linked sessions"),
    )

    def _desktop_engines(self, config):
        """Live Claude Code engines recorded in one account's config folder, with verified identity."""
        engines = []
        for path in (Path(config) / "sessions").glob("*.json"):
            record = self._verified_engine(path)
            if record:
                engines.append(record)
        return engines

    def _verified_engine(self, path):
        """The session record at path, if its process is alive and is still the one Claude recorded."""
        try:
            record = read_json(path, {})
        except RelayError:
            return None
        if not isinstance(record, dict) or not isinstance(record.get("sessionId"), str) \
                or not process_alive(record.get("pid")):
            return None
        actual = subprocess.run(["/bin/ps", "-p", str(record["pid"]), "-o", "lstart="],
            env=dict(os.environ, TZ="UTC", LC_ALL="C"), capture_output=True, text=True, timeout=3).stdout.strip()
        if not record.get("procStart") or " ".join(actual.split()) != " ".join(str(record["procStart"]).split()):
            return None  # A stale record whose pid now belongs to another process.
        return dict(record, recordPath=str(path))

    def _live_engines(self, accounts, tolerant=False):
        """Every live Claude Code engine the accounts' config folders record, by conversation, with Relay's check
        of it: the record, or False when Relay can't confirm the process is the one Claude recorded. Tolerant, a
        record Claude is still writing is skipped instead of failing the whole look."""
        engines = {}
        for account in accounts:
            for path in (Path(account["configDir"]) / "sessions").glob("*.json"):
                try:
                    record = self._engine_record(path)
                except RelayError:
                    if tolerant:
                        continue
                    raise
                if record and isinstance(record.get("sessionId"), str) and process_alive(record.get("pid")):
                    checked = self._checked(record, path)
                    if checked is not None:
                        engines.setdefault(record["sessionId"], []).append((account, checked))
        return engines

    def _engine_record(self, path):
        """An engine record as a dict, or None. One Claude is still writing is read again; still unreadable, the
        switch waits for it. One left unreadable long ago belongs to no live engine and is ignored."""
        for attempt in range(2):
            try:
                record = read_json(path, None)
            except RelayError:
                try:
                    if time.time() - path.stat().st_mtime > 5:
                        return None
                except OSError:
                    return None
                if attempt == 0:
                    time.sleep(0.2)
                continue
            return record if isinstance(record, dict) else None
        raise RelayError("Claude was saving a conversation’s engine record. Try the switch again.", retryable=True)

    def _checked(self, record, path):
        """The record, when its pid is still the Claude Code process Claude recorded; None once the pid belongs to
        something else (the engine is gone); False when Relay can't tell, so it never stops or moves past it."""
        try:
            command = subprocess.run(["/bin/ps", "-p", str(record["pid"]), "-o", "comm="],
                capture_output=True, text=True, timeout=3).stdout.strip()
            if not command.lower().endswith("/claude"):
                return None
            started = subprocess.run(["/bin/ps", "-p", str(record["pid"]), "-o", "lstart="],
                env=dict(os.environ, TZ="UTC", LC_ALL="C"), capture_output=True, text=True, timeout=3).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return False
        if not record.get("procStart") or " ".join(started.split()) != " ".join(str(record["procStart"]).split()):
            return False
        return dict(record, recordPath=str(path))

    @staticmethod
    def _writer(holders):
        """Which engine writes a conversation that no owner record names, by the prompt guard's rule
        (history.conflicting_writer): one that is replying, else the oldest. As (account, engine); None when
        Relay can't check every engine, or there is none."""
        if not holders or any(engine is False for _, engine in holders):
            return None
        replying = [holder for holder in holders if holder[1].get("status") != "idle"]
        if replying:
            return replying[0]

        def started(holder):
            parsed = parsedate(str(holder[1].get("procStart") or ""))
            return (calendar.timegm(parsed) if parsed else float("inf"), holder[1]["pid"])
        return min(holders, key=started)

    def _engine_now(self, engine):
        """The engine right before Relay signals it: None once it has exited, False when its record or process no
        longer matches what Relay saw (Relay never signals that one), else its checked record."""
        if not process_alive(engine["pid"]):
            return None
        path = Path(engine["recordPath"])
        try:
            fresh = self._engine_record(path)
        except RelayError:
            return False
        if not fresh or fresh.get("pid") != engine["pid"] or fresh.get("procStart") != engine.get("procStart"):
            return False
        return self._checked(fresh, path)

    def _signal(self, engine, sig=signal.SIGTERM):
        """Signal the engine if it is still the one Relay checked. Returns it when signalled, None when it had
        already exited, False when Relay couldn't check or signal it.

        SIGTERM lets an engine save on its way out. A copy gets SIGKILL instead: an engine that closes re-saves
        what it holds (its checkpoint, title, permission mode, PR link…), Claude Code keeps the newest of each,
        and a copy's would undo what the owner changed after the copy loaded the conversation."""
        current = self._engine_now(engine)
        if not current:
            return current
        try:
            os.kill(current["pid"], sig)
        except ProcessLookupError:
            return None  # It exited on its own.
        except OSError:
            return False
        return current

    def _owner(self, cli_id, journal):
        """The config folder Relay's owner record names for this conversation; "moving" or "unreadable" otherwise."""
        record = journal if journal.get("sessionId") == cli_id else None
        if record is None:
            try:
                record = read_json(self.root / "conversation-guards" / (cli_id + ".json"), {})
            except RelayError:
                return "unreadable"
        if not isinstance(record, dict):
            return "unreadable"
        if record.get("phase") == "preparing":
            return "moving"
        return record.get("permittedConfig") if record.get("phase") in {"complete", "cancelled"} else None

    def _guard_bytes(self, cli_id):
        path = self.root / "conversation-guards" / (cli_id + ".json")
        return path.read_bytes() if path.exists() else None

    def _restore_guard(self, cli_id, previous):
        path = self.root / "conversation-guards" / (cli_id + ".json")
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            temporary = path.with_name(path.name + ".restore")
            temporary.write_bytes(previous)
            os.replace(temporary, path)

    def _owners(self):
        """Who each conversation with an owner record belongs to, read once per observation."""
        try:
            journal = read_json(self.guard_path, {})
        except RelayError:
            journal = {}
        owners = {path.stem: self._owner(path.stem, journal) for path in (self.root / "conversation-guards").glob("*.json")}
        if isinstance(journal.get("sessionId"), str):
            owners[journal["sessionId"]] = self._owner(journal["sessionId"], journal)
        return owners

    def _carry_count(self, account, owners):
        """How many other conversations a switch from this account takes along: the ones it owns, and every
        one open in its app that no other account owns, replying or not. The one on screen is the switch's own."""
        configs = {account["configDir"], str(Path(account["configDir"]).resolve())}
        carried = {cli_id for cli_id, owner in owners.items() if owner in configs}
        for path in (Path(account["configDir"]) / "sessions").glob("*.json"):
            try:
                record = read_json(path, {})
            except RelayError:
                continue
            session = record.get("sessionId") if isinstance(record, dict) else None
            if isinstance(session, str) and process_alive(record.get("pid")) and \
                    record.get("entrypoint") == "claude-desktop" and owners.get(session) in {None, "moving", "unreadable"} | configs:
                carried.add(session)
        carried.discard(_selected_cli(account))
        return len(carried)

    def reload_blockers(self, account_id):
        """Conversations in this account that a restart of its Claude app would interrupt."""
        account = self.account(account_id)
        if not account:
            raise RelayError("This account is no longer in Relay.")
        busy = []
        if account.get("backgroundWork"):
            busy.append(_conversation_title(account, account.get("selectedSessionId")) or "The conversation on screen")
        for record in self._desktop_engines(account["configDir"]):
            if record.get("status") != "idle" or describe_work(running_work(record["pid"], record["sessionId"])):
                busy.append(_title_for_cli(account, record["sessionId"]) or "A conversation")
        return busy

    def switch_accounts(self, source_id, target_id):
        """Swap subscriptions: stop every conversation the source's app runs, mid-reply ones too, and hand all of
        them to the target with the one on screen (Charles, 24 Nov 2026: "Literally pause an active conversations
        and move EVERYTHING to the other subscription"). Stopped first, so each transcript is final before
        anything opens in the target. Comes back with what moved, what was paused mid-reply, and what stayed and why.
        """
        source, target = self.account(source_id), self.account(target_id)
        if not source or not target or source_id == target_id or not target.get("loggedIn") or target.get("duplicateOf"):
            raise RelayError("Connect a different Claude subscription before switching.")
        if not target.get("desktopAccountUuid"):
            # Its app opens only once everything has moved, so it must already be signed in.
            raise RelayError("Sign in to %s in its Claude window before switching." % target["label"])
        for account in (source, target):
            version = account.get("desktopVersion")
            if version and not desktop_version_supported(version):
                raise RelayError("Claude %s in %s hasn’t been checked with Relay yet, so moves are paused until Relay "
                                 "is updated." % (version, account["label"]))
            if account.get("toolSetupIssue"):
                raise RelayError("Finish workspace setup for %s in Relay Settings before switching." % account["label"])
            if account.get("continuityIssues"):
                raise RelayError("Review the shared memory folders for %s in Relay before switching." % account["label"])
            environment = read_json(Path(account["desktopProfileDir"]) / "ccd-environment-config.json", {})
            if environment.get("envVars") or environment.get("scopedEnvVars"):
                raise RelayError("%s has saved Code environment overrides. Relay cannot verify its conversation "
                                 "storage without reading encrypted settings." % account["label"])
        if not self.state()["desktop"].get("integrationInstalled"):
            raise RelayError("Finish desktop setup before switching: its prompt guard keeps two accounts from writing "
                             "one conversation.")
        self.reconcile_guard()  # The journal's conversation keeps its own owner record from here on.
        with locked(self.root / "handoff.lock"):
            journal = read_json(self.guard_path, {})
            source_configs = {source["configDir"], str(Path(source["configDir"]).resolve())}
            target_configs = {target["configDir"], str(Path(target["configDir"]).resolve())}
            accounts = self.state()["accounts"]
            engines = self._live_engines(accounts)
            visible = _selected_record(source) or {}
            visible_cli = visible.get("cliSessionId")
            if not isinstance(visible_cli, str) or not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", visible_cli):
                visible_cli = None
            order = [cli_id for cli_id, holders in engines.items() if any(a["id"] == source["id"] for a, _ in holders)]
            if visible_cli and visible_cli not in order:
                order.append(visible_cli)  # On screen with no engine running: it moves all the same.
            catalog = _records_for_cli(source, set(order))

            def title(cli_id):
                record = catalog.get(cli_id) or {}
                name = record.get("title") if isinstance(record.get("title"), str) else ""
                if not name.strip() and isinstance(record.get("cwd"), str):
                    name = Path(record["cwd"]).name
                return name.strip()[:80] or "Untitled conversation"

            moved, paused, kept, started, pinned, moved_ids = [], [], [], [], set(), set()
            claims, handled = {}, set()
            now = time.time()
            claim = {"phase": "preparing", "source": source["id"], "target": target["id"], "movedAt": now}
            done = {"phase": "complete", "permittedConfig": target["configDir"], "source": source["id"],
                    "target": target["id"], "movedAt": now}
            try:
                # Claim every conversation first: while its record says preparing, neither account accepts a prompt
                # in it, so no new turn starts while Relay looks for the engines to stop. A conversation the target
                # already owns needs no claim: the source refuses its prompts, so only the copy left there closes.
                for cli_id in order:
                    owner = self._owner(cli_id, journal)
                    if owner is None:
                        # No owner record: whoever the prompt guard lets write it owns it. When that's another
                        # account's engine, the source's only hold what they loaded.
                        writer = self._writer(engines.get(cli_id, []))
                        if writer and writer[0]["id"] != source["id"]:
                            owner = writer[0]["configDir"]
                    leftover = owner in target_configs
                    if not leftover and owner not in (None, "moving", "unreadable") and owner not in source_configs:
                        continue  # Owned by a third account: not the source's to give away.
                    record = catalog.get(cli_id) or {}
                    reason = next((why for keys, why in self.EXCLUDED_KINDS if any(record.get(key) for key in keys)), None)
                    if reason:
                        kept.append({"title": title(cli_id), "reason": reason})
                        continue
                    previous = None if leftover else self._guard_bytes(cli_id)
                    if not leftover:
                        atomic_json(self.root / "conversation-guards" / (cli_id + ".json"), claim)
                    claims[cli_id] = (previous, leftover)
                engines = self._live_engines(accounts)  # Again, now that nothing can start a turn in these.
                for cli_id, (previous, leftover) in claims.items():
                    holders = engines.get(cli_id, [])
                    third = [account["label"] for account, _ in holders if account["id"] not in (source["id"], target["id"])]
                    # A terminal session writes the conversation too; one in the target is fine once the target owns it.
                    terminal = any(engine and engine.get("entrypoint") != "claude-desktop" and
                                   (account["id"] == source["id"] or not leftover) for account, engine in holders)
                    reason = ("Relay couldn’t check its engine" if any(engine is False for _, engine in holders) else
                              "it’s also open in %s" % third[0] if third else "it’s open in a terminal" if terminal else None)
                    mine = [engine for account, engine in holders if account["id"] == source["id"]]
                    stopping = []
                    for engine in mine if not reason else []:
                        # The source saves what it owns; its copy of one the target owns closes without saving.
                        signalled = self._signal(engine, signal.SIGKILL if leftover else signal.SIGTERM)
                        if signalled is False:
                            reason = "Relay couldn’t check its engine"
                            break
                        if signalled:
                            stopping.append(signalled)
                    if reason and not stopping:
                        if not leftover:
                            self._restore_guard(cli_id, previous)
                        kept.append({"title": title(cli_id), "reason": reason})
                    else:
                        started.append((cli_id, stopping, previous, not leftover and not reason,
                                        any(engine.get("status") != "idle" for engine in mine), reason))
                    handled.add(cli_id)
            finally:
                # Every claimed conversation ends complete or restored, even when a later step failed.
                deadline = time.monotonic() + self.STOP_SECONDS
                while time.monotonic() < deadline and any(process_alive(e["pid"]) for _, stopping, *_ in started for e in stopping):
                    time.sleep(0.1)
                for cli_id, stopping, previous, claimed, replying, reason in started:
                    if reason or any(process_alive(engine["pid"]) for engine in stopping):
                        # Partly stopped (one of its engines couldn't be checked) or still running: it stays.
                        if not claims[cli_id][1]:
                            self._restore_guard(cli_id, previous)
                        kept.append({"title": title(cli_id), "reason": reason or "it didn’t stop"})
                        continue
                    if claimed:
                        atomic_json(self.root / "conversation-guards" / (cli_id + ".json"), done)
                        pinned.add(cli_id)
                    moved_ids.add(cli_id)
                    moved.append(title(cli_id))
                    if replying:
                        paused.append(title(cli_id))
                for cli_id, (previous, leftover) in claims.items():
                    if cli_id not in handled and not leftover:
                        self._restore_guard(cli_id, previous)
            # Earlier switches that left conversations with the source now name the target, and so does any
            # record an older Relay left half-written or unreadable: no other switch runs while this one holds the lock.
            kept_ids = set(order) - pinned
            for path in (self.root / "conversation-guards").glob("*.json"):
                owner = self._owner(path.stem, {})
                if path.stem in pinned or path.stem in kept_ids or (owner not in source_configs and owner not in {"moving", "unreadable"}):
                    continue
                atomic_json(path, done)
                pinned.add(path.stem)
            # A copy the target had open of these may have loaded them before their last turns, or be replying
            # from that: close it without saving, so the next prompt there starts from the saved transcript.
            # Looked for again: the target's app can warm one while the source's engines save.
            copies = self._live_engines([target], tolerant=True)
            stopping = []
            for cli_id in pinned:
                for account, engine in copies.get(cli_id, []):
                    if account["id"] == target["id"] and engine and engine.get("entrypoint") == "claude-desktop":
                        signalled = self._signal(engine, signal.SIGKILL)
                        if signalled:
                            stopping.append(signalled)
            deadline = time.monotonic() + self.STOP_SECONDS
            while time.monotonic() < deadline and any(process_alive(engine["pid"]) for engine in stopping):
                time.sleep(0.1)
            native = opened = None
            if visible_cli in moved_ids:
                # What the app opens in the target and checks its copy against. One the target already owned has
                # been continuing there, so the old account's settings for it are stale: nothing is repaired.
                existing = _records_for_cli(target, {visible_cli}).get(visible_cli)
                native = existing.get("sessionId") if existing and not existing.get("isArchived") and \
                    str(existing.get("sessionId", "")).startswith("local_") else "local_" + visible_cli
                settings = {} if claims[visible_cli][1] else {
                    "model": visible.get("model"), "effort": visible.get("effort"),
                    "permissionMode": visible.get("permissionMode"), "bypassChosenInApp": visible.get("bypassChosenInApp") is True}
                opened = uuid.uuid4().hex
                atomic_json(self.guard_path, dict(done, id=opened, sessionId=visible_cli, nativeSessionId=native,
                    sourceNativeSessionId=visible.get("sessionId"), cwd=visible.get("cwd"),
                    targetAccountUuid=target.get("desktopAccountUuid"), completedAt=time.time(), **settings))
            elif journal.get("sessionId") in pinned:
                atomic_json(self.guard_path, dict(journal, **done))
            limited = remaining(self.usages().get(target["id"], {}), time.time()) == 0

            def finish(state):
                state["preferredAccountId"] = target["id"]
                if native:
                    state["workspace"] = {"accountId": target["id"], "nativeSessionId": native,
                                          "cliSessionId": visible_cli, "updatedAt": time.time()}
                # Relay paused automatic switching after failed attempts; a switch that completes shows the cause
                # is gone. A user's "off" stays off, and one into an account at its limit must not bounce back.
                if state.get("automaticSwitchingPaused") and not limited:
                    state.pop("automaticSwitchingPaused")
                    state["automaticSwitching"] = True
            self.mutate(finish)
        return {"moved": sorted(moved), "paused": sorted(paused), "kept": kept, "owners": len(pinned), "opened": opened}

    def close_copies(self, account_id):
        """Close, without letting them save, this account's desktop engines that are copies: of a conversation
        another account owns, or that another engine writes (the prompt guard's rule). Relay runs it before it
        quits or reloads this account's Claude app, because an engine that closes re-saves what it loaded, and a
        copy's would undo its owner's newer changes. Returns how many it closed."""
        account = self.account(account_id)
        if not account:
            raise RelayError("This account is no longer in Relay.")
        configs = {account["configDir"], str(Path(account["configDir"]).resolve())}
        closing = []
        with locked(self.root / "handoff.lock"):
            owners = self._owners()
            for cli_id, holders in self._live_engines(self.state()["accounts"], tolerant=True).items():
                mine = [engine for holder, engine in holders if holder["id"] == account_id and engine
                        and engine.get("entrypoint") == "claude-desktop"]
                owner = owners.get(cli_id)
                if not mine or owner in ("moving", "unreadable") or owner in configs:
                    continue
                if owner is None:
                    writer = self._writer(holders)
                    if writer is None or writer[1] in mine:
                        continue
                for engine in mine:
                    if self._signal(engine, signal.SIGKILL):
                        closing.append(engine)
            deadline = time.monotonic() + self.STOP_SECONDS
            while time.monotonic() < deadline and any(process_alive(engine["pid"]) for engine in closing):
                time.sleep(0.1)
        return len(closing)

    def set_automatic(self, enabled, paused=False):
        if enabled and not self.state()["desktop"].get("handoffVerified"):
            raise RelayError("Connect both accounts and complete the first handoff before enabling automatic switching.")

        def update(state):
            state["automaticSwitching"] = enabled is True
            if enabled is not True and paused is True:
                state["automaticSwitchingPaused"] = True
            else:
                state.pop("automaticSwitchingPaused", None)
        self.mutate(update)

    def import_status(self, transaction_id):
        transaction = read_json(self.guard_path, {})
        if transaction.get("id") != transaction_id or transaction.get("phase") != "complete":
            raise RelayError("This handoff is no longer current.")
        target = self.account(transaction["target"])
        ready = False
        settings_ready = False
        mismatch = []
        if target and target.get("desktopAccountUuid") == transaction.get("targetAccountUuid"):
            root = Path(target["desktopProfileDir"]) / "claude-code-sessions" / target["desktopAccountUuid"]
            imported = [read_json(p, {}) for p in root.glob("*/" + transaction["nativeSessionId"] + ".json")]
            matching = [r for r in imported if r.get("cliSessionId") == transaction["sessionId"]]
            ready = len(matching) == 1
            if ready:
                mismatch = [key for key in ('model', 'effort', 'permissionMode')
                            if transaction.get(key) and matching[0].get(key) != transaction[key]]
                # Claude honours Bypass only when it was chosen in that window; otherwise it opens as
                # Accept edits. A source that never had the choice was running as Accept edits too.
                if transaction.get("permissionMode") == "bypassPermissions" and transaction.get("bypassChosenInApp") \
                        and matching[0].get("bypassChosenInApp") is not True and "permissionMode" not in mismatch:
                    mismatch.append("permissionMode")
                settings_ready = not mismatch
        return dict(self.snapshot(), handoff=dict(transaction, importReady=ready, settingsReady=settings_ready,
                                                  settingsMismatch=mismatch))

    def save_session_guard(self, transaction):
        path = self.root / "conversation-guards" / (transaction["sessionId"] + ".json")
        atomic_json(path, {k: transaction[k] for k in
            ("phase", "permittedConfig", "source", "target") if k in transaction})

    def install_guard(self):
        import shlex
        from integration import stage
        integration = stage(self)
        command = shlex.join(["/usr/bin/python3", str(integration / "relay.py"), "desktop-guard"])
        path = self.default / "settings.json"
        with locked(self.root / "settings-install.lock"):
            settings = read_json(path, {})
            hooks = settings.get("hooks", {}).get("UserPromptSubmit", [])
            current = any(h.get("command") == command for group in hooks for h in group.get("hooks", []))
            if not current:
                backup = self.root / ("settings-before-relay-" + str(int(time.time())) + ".json")
                atomic_json(backup, settings)
                hooks = settings.setdefault("hooks", {}).setdefault("UserPromptSubmit", [])
                for group in hooks:
                    retained = []
                    for hook in group.get("hooks", []):
                        try:
                            args = shlex.split(hook.get("command", ""))
                        except ValueError:
                            args = []
                        owned = len(args) == 3 and args[0] == "/usr/bin/python3" and args[2] == "desktop-guard" and (
                            str(self.root / "integration") in args[1] or "/Claude Relay.app/Contents/Resources/Engine/relay.py" in args[1])
                        if not owned:
                            retained.append(hook)
                    group["hooks"] = retained
                hooks[:] = [group for group in hooks if group.get("hooks")]
                hooks.append({"hooks": [{"type": "command", "command": command, "timeout": 5}]})
                atomic_json(path, settings)
        self.mutate(lambda s: s["desktop"].update(integrationInstalled=True))


def guard_prompt(store, data):
    try:
        session_id = str(uuid.UUID(data.get("session_id", "")))
    except (ValueError, TypeError, AttributeError):
        return None
    path = store.root / "conversation-guards" / (session_id + ".json")
    try:
        transaction = read_json(path, {})
    except RelayError:
        return "Relay couldn’t verify this conversation’s handoff. Open Relay and recover the interrupted handoff before continuing."
    # One atomic journal is authoritative for the current handoff; the per-session
    # file retains previous handoffs when the journal advances to another chat.
    try:
        current = read_json(store.guard_path, {})
    except RelayError:
        return "Relay couldn’t verify this conversation’s handoff. Open Relay to recover it." if transaction else None
    if current.get("sessionId") == session_id and transaction.get("phase") != "preparing":
        transaction = current  # A switch's claim on it outranks the journal of the last move.
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or store.default).expanduser().resolve()
    if not transaction:
        from history import conflicting_writer
        try:
            return conflicting_writer(store, session_id, config)
        except RelayError:
            return "Relay couldn’t verify the shared history. Open Relay and refresh before continuing."
    if transaction.get("phase") == "preparing":
        return "Relay is moving this conversation. Wait a moment before sending another prompt."
    if transaction.get("phase") == "cancelled" and str(config) != transaction.get("permittedConfig"):
        return ("Relay didn’t finish moving this conversation, so it stays in your other Claude account. "
                "Continue it there, or switch again from Relay.")
    if transaction.get("phase") == "complete" and str(config) != transaction.get("permittedConfig"):
        return "This conversation continued in your other Claude account. Open that account from Relay to keep the history together."
    return None


def desktop_api(action, payload):
    store = DesktopStore()
    store.initialize_desktop()
    if action == "initialize" and store.state()["desktop"].get("integrationInstalled"):
        store.install_guard()
    if action == "initialize":
        from shared_tools import upgrade_helpers
        upgrade_helpers(store)
        store.synchronize_history()
    if action == "add":
        account = store.add_desktop_account()
        return dict(store.snapshot(), createdAccountId=account["id"])
    if action == "open":
        store.open_profile(payload["id"])
    elif action == "workspace-open":
        return store.open_workspace()
    elif action == "observe":
        store.observe(payload)
    elif action == "configure":
        store.install_guard()
    elif action == "shared-tools":
        from shared_tools import setup
        setup(store, payload.get("asideAccount", "u0"), payload.get("sourceAccountId"))
    elif action == "shared-tool-enabled":
        from shared_tools import set_enabled, provision_all
        set_enabled(store, payload.get("id"), payload.get("enabled") is True)
        provision_all(store)
    elif action == "close-copies":
        store.close_copies(payload.get("id"))
    elif action == "reload-blockers":
        return dict(store.snapshot(), reloadBlockers=store.reload_blockers(payload.get("id")))
    elif action == "switch":
        result = store.switch_accounts(payload.get("source"), payload.get("target"))
        return dict(store.snapshot(), switched=result)
    elif action == "import-status":
        return store.import_status(payload["id"])
    elif action == "verified":
        transaction = read_json(store.guard_path, {})
        if transaction.get("phase") != "complete":
            raise RelayError("Complete and inspect a desktop handoff before enabling automatic switching.")
        store.mutate(lambda s: s["desktop"].update(handoffVerified=True))
    elif action == "automatic":
        store.set_automatic(payload.get("enabled") is True, paused=payload.get("paused") is True)
    elif action == "rename":
        label = str(payload.get("label", "")).strip()[:40]
        if label:
            store.mutate(lambda s: [a.update(label=label) for a in s["accounts"] if a["id"] == payload.get("id")])
    elif action == "select":
        if not store.account(payload["id"]):
            raise RelayError("This account is no longer in Relay.")
        store.mutate(lambda s: s.update(preferredAccountId=payload["id"]))
    elif action == "remove":
        store.remove_account(payload["id"])
    elif action not in {"initialize", "refresh", "snapshot", "add"}:
        raise RelayError("Unknown desktop action.")
    return store.snapshot()
