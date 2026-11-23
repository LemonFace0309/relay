"""Official Claude Desktop profiles and a guarded, reversible conversation handoff.

Never reads cookies, OAuth caches, or Keychain items. Native UI/Apple Events live in Swift.
"""
from __future__ import annotations
import json
import re
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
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


def transcript_fingerprint(path):
    # Official Desktop imports may touch mtime without changing any history.
    # Verify the file itself and its contents, rather than its timestamp alone.
    if path.is_symlink():
        raise RelayError("The saved transcript changed location. The source conversation was kept open.")
    before = path.stat()
    if not path.is_file() or before.st_nlink != 1 or before.st_size == 0:
        raise RelayError("The saved transcript could not be verified. The source conversation was kept open.")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise RelayError("The saved transcript changed during verification. Try again after Claude finishes.")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RelayError("The conversation changed during verification. Try again after Claude finishes.")
    current = path.stat()
    if path.is_symlink() or (current.st_dev, current.st_ino) != (after.st_dev, after.st_ino):
        raise RelayError("The saved transcript changed location. The source conversation was kept open.")
    return {"device": before.st_dev, "inode": before.st_ino, "size": before.st_size, "sha256": digest.hexdigest()}


def verify_handoff_transcript(transaction):
    path = Path(transaction["transcriptPath"])
    actual = transcript_fingerprint(path)
    expected = transaction.get("transcriptFingerprint", {})
    if actual == expected:
        return
    if ((actual["device"], actual["inode"]) != (expected.get("device"), expected.get("inode")) or
            actual["size"] < expected.get("size", 0)):
        raise RelayError("The source conversation changed during handoff. Try again after Claude finishes.")
    with path.open("rb") as stream:
        prefix = hashlib.sha256()
        remaining_bytes = expected["size"]
        while remaining_bytes:
            block = stream.read(min(1024 * 1024, remaining_bytes))
            if not block:
                break
            prefix.update(block)
            remaining_bytes -= len(block)
        # Idle engines save counters and flush native session metadata on exit.
        # The original message bytes must still be an unchanged complete prefix.
        appended = stream.read(1024 * 1024 + 1)
    if remaining_bytes or prefix.hexdigest() != expected.get("sha256") or len(appended) > 1024 * 1024:
        raise RelayError("The source conversation changed during handoff. Try again after Claude finishes.")
    rejected = None
    try:
        rows = [json.loads(line) for line in appended.splitlines() if line.strip()]
        # An exit re-writes the auto-reply ledger; compare unsettled entries with the saved one.
        baseline = (_last_ledger(path, expected["size"]) if any(isinstance(row, dict) and
                    row.get("type") == "artifact-autoreact-ledger" for row in rows) else {})
        frames = (_last_frame_count(path, expected["size"]) if any(isinstance(row, dict) and
                  row.get("type") == "frame-link" for row in rows) else 0)
        # Check every row: a failing row can itself be a JSON null.
        invalid = [row for row in rows if not _idle_transcript_metadata(row, transaction, baseline, frames)]
        valid = bool(rows) and not invalid
        rejected = invalid[0] if invalid else None
        leaves = {row['leafUuid'] for row in rows if isinstance(row, dict) and
            row.get('type') == 'last-prompt' and 'leafUuid' in row} if valid else set()
        if valid and leaves:
            valid = _prefix_has_checkpoint_leaves(path, expected['size'], transaction['sessionId'], leaves)
        items = _data_flow_items(rows) if valid else set()
        if valid and items and not _prefix_mentions(path, expected['size'], items):
            # A record about something new means the conversation moved on during the handoff.
            valid = False
            rejected = next(row for row in rows if isinstance(row, dict) and row.get("type") == "data-flow-records")
    except (ValueError, AttributeError, TypeError, RecursionError):
        valid = False
    if not valid:
        raise RelayError("The source conversation changed during handoff%s. Try again after Claude finishes."
            % _entry_hint(rejected))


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
    for path in root.glob("*/local_*.json"):
        try:
            record = read_json(path, {})
        except RelayError:
            continue
        if isinstance(record, dict) and record.get("cliSessionId") == cli_id:
            return _conversation_title(account, record.get("sessionId"))
    return None


def _selected_cli(account):
    """The CLI session behind the conversation open in this account's front window."""
    session_id = (account or {}).get("selectedSessionId")
    if not isinstance(session_id, str) or not session_id.startswith("local_") or not account.get("desktopProfileDir") \
            or not account.get("desktopAccountUuid"):
        return None
    root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
    for path in root.glob("*/" + session_id + ".json"):
        record = read_json(path, {})
        if isinstance(record, dict):
            return record.get("cliSessionId")
    return None


def _moving_draft_issue(source, target, cli_id):
    """Unsent text or background work that a move of this conversation would strand.

    Claude saves each conversation's draft separately, so the destination's
    reload keeps drafts in its other conversations; only the moving
    conversation's own copies matter.
    """
    def place(capital):
        # Looked up only once there is something to report: the lookup can scan the whole catalog.
        title = _title_for_cli(source, cli_id)
        return "“%s”" % title if title else ("This conversation" if capital else "this conversation")
    if source.get("unsentDraft"):
        return "%s has unsent text in %s. Send it or cut it, then switch." % (place(True), source["label"])
    if source.get("backgroundWork"):
        return "%s shows background work in %s. Relay will wait until it finishes." % (source["label"], place(False))
    if (target.get("unsentDraft") or target.get("backgroundWork")) and _selected_cli(target) == cli_id:
        if target.get("unsentDraft"):
            return "The copy of %s in %s has unsent text. Send it or cut it, then switch." % (place(False), target["label"])
        return "The copy of %s in %s is working in the background. Relay will wait until it finishes." % (
            place(False), target["label"])
    return None


def _work_issue(account, cli_id, pid, *, title_account=None, tasks=True):
    """A message naming the conversation and account when stopping this engine would kill work.

    The conversation's task folder is shared by every copy, so only the source's check
    (tasks=True) looks at it; another account's copy reports only its own commands.
    """
    description = describe_work(running_work(pid, cli_id, tasks=tasks))
    if not description:
        return None
    title = _title_for_cli(title_account or account, cli_id)
    place = "“%s”" % title if title else "This conversation"
    label = (account or {}).get("label") or "the other account"
    return "%s has %s in %s. Relay won’t stop running work; it can switch once that finishes." % (
        place, description, label)


def _remote_reason(record):
    """Why Move all leaves a conversation open, from Claude's own Remote Control flags for it.

    These flags only ever keep a conversation open; they never prove Remote Control is off.
    """
    if record.get("steeredByRemoteClient") is True:
        return "a phone is using it through Remote Control"
    if record.get("remoteControlUserEnabled") is True:
        return "its Remote Control is on"
    return None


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


_LINEAGE_ITEM = {"id": (str,), "type": (str,), "via": (str,)}
_MONITOR_ENTRY = {"state": (str,), "title": (str,), "writtenAtMs": (int,)}
_LEDGER_ENTRY = {"everBaselined": (bool,), "everHadThreads": (bool,), "savedAt": (int,),
                 "stampHighWater": (str, type(None)), "threads": (list,), "turnTimestamps": (list,),
                 "interrupted": (bool,)}


def _shaped(value, shape):
    """A dict whose keys are known and whose values have exactly the expected types."""
    return isinstance(value, dict) and set(value) <= set(shape) and all(
        type(item) in shape[key] for key, item in value.items())


def _entry_hint(row):
    """Name the native entry type that stopped a move, never its contents."""
    kind = row.get("type") if isinstance(row, dict) else None
    if isinstance(kind, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", kind):
        return " (new “%s” entry)" % kind
    return ""


def _last_entry(path, size, kind, usable, limit=8 * 1024 * 1024):
    """The last usable entry of one type saved before size (searched from the end), or None."""
    marker = json.dumps(kind).encode()
    with path.open("rb") as stream:
        end, carry = size, b""
        while end > 0 and size - end < limit:
            start = max(0, end - 1024 * 1024)
            stream.seek(start)
            lines = (stream.read(end - start) + carry).split(b"\n")
            carry = lines.pop(0) if start > 0 else b""
            for line in reversed(lines):
                if marker not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("type") == kind and usable(row):
                    return row
            end = start
    return None


def _last_ledger(path, size, limit=8 * 1024 * 1024):
    """Artifact entries of the last auto-reply ledger saved before size (searched from the end)."""
    row = _last_entry(path, size, "artifact-autoreact-ledger", lambda r: isinstance(r.get("artifacts"), dict), limit)
    return row["artifacts"] if row else {}


def _last_frame_count(path, size):
    """The artifact count the last frame-link saved before size recorded; 0 when there is none."""
    row = _last_entry(path, size, "frame-link", lambda r: type(r.get("artifactCount")) is int)
    return row["artifactCount"] if row else 0


def _settled_or_unchanged(entry, before):
    """No pending comments or interrupted reply, or exactly the state already saved."""
    if entry.get("threads", []) == [] and entry.get("turnTimestamps", []) == [] and \
            entry.get("interrupted", False) is False:
        return True
    strip = lambda value: {k: v for k, v in value.items() if k != "savedAt"}
    return isinstance(before, dict) and strip(entry) == strip(before)


# Claude Code 2.1.330's provenance log: which tool call, reply or notice produced what. Each record
# names its item; an engine stopped while idle re-flushes records about items already in the history.
_DATA_FLOW_FIELDS = {"event_id": str, "tool_use_id": str, "response_id": str, "tool_name": str, "mcp_tool_name": str,
                     "mark_sent_by": str, "listed": list, "touched": dict, "server": dict, "source": dict,
                     "no_message": bool}
_DATA_FLOW_ITEMS = ("event_id", "tool_use_id", "response_id")


def _data_flow_shaped(row):
    if type(row.get("v")) is not int or ("snapshot" in row and type(row["snapshot"]) is not bool):
        return False
    records = row.get("records")
    if not isinstance(records, list):
        return False
    for record in records:
        if not isinstance(record, dict) or set(record) - set(_DATA_FLOW_FIELDS):
            return False
        if any(type(value) is not _DATA_FLOW_FIELDS[key] for key, value in record.items()):
            return False
        if not any(key in record for key in _DATA_FLOW_ITEMS):
            return False
        if not all(isinstance(item, str) for item in record.get("listed", [])):
            return False
    return True


def _data_flow_items(rows):
    """Every item the appended provenance records name: they must all be in the history already."""
    items = set()
    for row in rows:
        if isinstance(row, dict) and row.get("type") == "data-flow-records":
            for record in row["records"]:
                items.update(record[key] for key in _DATA_FLOW_ITEMS if key in record)
                items.update(record.get("listed", []))
    return items


def _prefix_mentions(path, size, items):
    """Whether each item appears, as a JSON string, in the transcript's first `size` bytes."""
    if len(items) > 256:
        return False
    needles, found = {json.dumps(item).encode(): item for item in items}, set()
    with path.open("rb") as stream:
        remaining_bytes = size
        while remaining_bytes and len(found) < len(needles):
            line = stream.readline(remaining_bytes)
            if not line:
                break
            remaining_bytes -= len(line)
            found.update(item for needle, item in needles.items() if needle in line)
    return found == set(items)


def _idle_transcript_metadata(row, transaction, ledger_baseline=None, frame_count=0):
    """Only inspected native metadata can extend an idle handoff transcript."""
    if not isinstance(row, dict) or row.get("sessionId") != transaction["sessionId"]:
        return False
    kind = row.get("type")
    if not isinstance(kind, str):
        return False
    fields = {
        "last-prompt": {"lastPrompt", "leafUuid"},
        "custom-title": {"customTitle"},
        "cost-state": {"totalCostUSD", "totalAPIDuration", "totalAPIDurationWithoutRetries",
            "totalToolDuration", "totalLinesAdded", "totalLinesRemoved", "totalDuration",
            "startTime", "modelUsage", "hasUnknownModelCost"},
        "relocated": {"relocatedCwd"},
        "agent-name": {"agentName"},
        "atis-latch": {"atis"},
        "mode": {"mode"},
        "permission-mode": {"permissionMode"},
        "bridge-session": {"bridgeSessionId", "lastSequenceNum", "ownerAccountUuid", "ownerOrganizationUuid",
            "noHistoryBackfill"},
        "ai-title": {"aiTitle"},
        "session-owner": {"accountUuid", "organizationUuid"},
        "tools-used": {"tools"},
        "artifact-comment-monitor": {"v", "artifacts"},
        "artifact-autoreact-ledger": {"v", "accountUuid", "artifacts"},
        "derived-from": {"v", "sessions"},
        "data-flow-records": {"v", "records", "snapshot"},
        "data-flow-incomplete": {"v", "codes"},
        "frame-link": {"artifactCount", "timestamp"},
    }.get(kind)
    if fields is None or set(row) - fields - {"type", "sessionId"}:
        return False
    if kind == "data-flow-records":
        # Shape only here; verify_handoff_transcript checks every item it names is already in the history.
        return _data_flow_shaped(row)
    if kind == "data-flow-incomplete":
        # Claude Code 2.1.330 notes provenance it couldn't complete: numeric codes, no text.
        codes = row.get("codes")
        return type(row.get("v")) is int and isinstance(codes, list) and all(type(code) is int for code in codes)
    if kind == "frame-link":
        # Part of the metadata block Claude Code 2.1.330 writes with each turn and again on exit. On exit it
        # repeats the last artifact count; a higher count means something new was made.
        count = row.get("artifactCount")
        return type(count) is int and count == frame_count and isinstance(row.get("timestamp"), str)
    if kind == 'mode':
        # This is the SDK's coordinator execution flag, not edit permissions.
        return row.get('mode') == 'normal'
    if kind == 'permission-mode':
        expected = transaction.get('permissionMode')
        return isinstance(expected, str) and bool(expected) and row.get('permissionMode') == expected
    if kind == "relocated":
        directory = row.get("relocatedCwd")
        return (isinstance(directory, str) and Path(directory).is_absolute() and
            Path(directory).resolve() == Path(transaction["cwd"]).resolve())
    if kind == "tools-used":
        tools = row.get("tools")
        return isinstance(tools, list) and all(isinstance(tool, str) for tool in tools)
    if kind in {"artifact-comment-monitor", "artifact-autoreact-ledger", "derived-from"}:
        # Claude Code 2.1.32x flushes artifact watch state and session lineage on exit.
        # Exact shapes only: pending comments or an interrupted auto-reply are activity.
        if type(row.get("v")) is not int:
            return False
        if kind == "derived-from":
            sessions = row.get("sessions")
            return isinstance(sessions, list) and all(_shaped(item, _LINEAGE_ITEM) for item in sessions)
        if kind == "artifact-autoreact-ledger" and not isinstance(row.get("accountUuid"), str):
            return False
        artifacts = row.get("artifacts")
        shape = _LEDGER_ENTRY if kind == "artifact-autoreact-ledger" else _MONITOR_ENTRY
        if not isinstance(artifacts, dict) or not all(isinstance(key, str) for key in artifacts):
            return False
        if not all(_shaped(entry, shape) for entry in artifacts.values()):
            return False
        return kind != "artifact-autoreact-ledger" or all(
            _settled_or_unchanged(entry, (ledger_baseline or {}).get(key)) for key, entry in artifacts.items())
    if kind != "cost-state":
        typed = {"lastSequenceNum": int, "noHistoryBackfill": bool}
        return all(type(value) is typed[key] if key in typed else isinstance(value, str)
            for key, value in row.items() if key not in {"type", "sessionId"})
    return True


def _prefix_has_checkpoint_leaves(path, size, session_id, leaves):
    # last-prompt.leafUuid participates in native resume checkpoint selection.
    # It must refer to actual main-conversation history already verified above.
    if len(leaves) > 256 or any(str(uuid.UUID(leaf)) != leaf for leaf in leaves):
        return False
    needles, found = [leaf.encode() for leaf in leaves], set()
    with path.open('rb') as stream:
        remaining_bytes = size
        while remaining_bytes:
            line = stream.readline(remaining_bytes)
            if not line:
                return False
            remaining_bytes -= len(line)
            if not any(needle in line for needle in needles):
                continue
            row = json.loads(line)
            if (isinstance(row, dict) and row.get('sessionId') == session_id and
                    row.get('isSidechain') is not True and row.get('type') != 'progress' and
                    isinstance(row.get('uuid'), str) and
                    row.get('uuid') in leaves):
                found.add(row['uuid'])
    return found == leaves


def _verify_source_branch(transaction):
    if 'sourceLastAssistantUuidPresent' not in transaction:
        return
    record = read_json(Path(transaction['sourceRecordPath']), {})
    if (not isinstance(record, dict) or record.get('sessionId') != transaction['sourceNativeSessionId'] or
            record.get('cliSessionId') != transaction['sessionId'] or
            ('lastAssistantUuid' in record) != transaction['sourceLastAssistantUuidPresent'] or
            record.get('lastAssistantUuid') != transaction.get('sourceLastAssistantUuid')):
        raise RelayError('The selected source conversation branch changed during handoff. Its saved history was kept.')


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
            for account in state["accounts"]:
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
                # "log": this Claude hides its per-conversation Remote Control switch; the app skips
                # the switch steps and the engine checks Claude's Remote Control log instead.
                from remote_access import switch_readable
                account["remoteControlMethod"] = (("switch" if switch_readable(account) else "log")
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
        from remote_access import provision_account as provision_remote
        # Return the created identity even if optional workspace provisioning
        # needs repair; retrying Add must never create a duplicate profile.
        try:
            provision_account(self, account["id"])
        except (RelayError, OSError):
            self.mutate(lambda s: [a.update(toolSetupIssue='Sync shared tools in Relay Settings to finish setup.')
                for a in s['accounts'] if a['id'] == account['id']])
        try:
            provision_remote(self, account["id"])
        except (RelayError, OSError):
            self.mutate(lambda s: [a.update(remoteSetupIssue='Review Remote Control in Relay Settings to finish setup.')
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
        from remote_access import record_observation
        for observation in payload.get("profiles", []):
            account = self.account(observation.get("id"))
            if account and account.get("desktopObserved"):
                record_observation(self, account, session_id=account.get("selectedSessionId"),
                    pid=observation.get("pid"), enabled=observation.get("remoteControlEnabled"),
                    connecting=observation.get("remoteControlConnecting") is True)
        counts = {account["id"]: self._carry_count(account) for account in
                  (self.account(o.get("id")) for o in payload.get("profiles", [])) if account}
        if counts:
            self.mutate(lambda state: [a.update(carryCount=counts[a["id"]]) for a in state["accounts"] if a["id"] in counts])
        self.synchronize_history()
        foreground = payload.get("activeAccountId")
        if foreground and any(o.get("id") == foreground and o.get("signedIn") is True
                              for o in payload.get("profiles", [])):
            from workspace import record_focus
            record_focus(self, foreground)

    def selected_record(self, account):
        session_id = account.get("selectedSessionId")
        if not session_id or not session_id.startswith("local_"):
            raise RelayError("Open a local Claude Code conversation first. Cloud and SSH sessions are not supported by this adapter.")
        uuid.UUID(session_id.removeprefix("local_"))
        account_uuid = account.get("desktopAccountUuid")
        if not account_uuid:
            raise RelayError("This desktop account has not finished signing in.")
        root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account_uuid
        paths = list(root.glob("*/" + session_id + ".json"))
        if len(paths) != 1:
            raise RelayError("Relay could not identify the current account’s saved conversation.")
        record = read_json(paths[0], {})
        if not isinstance(record, dict):
            raise RelayError("Relay could not read this conversation’s saved record. It was kept intact.")
        cli_id = record.get("cliSessionId")
        if not cli_id:
            raise RelayError("This conversation has no saved local Claude Code session yet.")
        uuid.UUID(cli_id)
        # Worktrees and linked side sessions need a richer lifecycle contract.
        if any(record.get(k) for k in ("sshConfig", "wslConfig", "sshRemoteProcessId", "sshReattach", "remoteControlSpawn")):
            raise RelayError("This conversation runs on another machine. Relay currently moves local Code conversations only.")
        if any(record.get(k) for k in ("worktreePath", "worktreeLazy", "parentSessionId", "sideSessionNotes",
                                      "spawnedFrom", "displayParentSessionId", "forkedFromSessionId")):
            raise RelayError("Automatic desktop handoff currently supports independent local folders. This conversation has a worktree or linked sessions.")
        if account.get("backgroundWork"):
            title = _conversation_title(account, session_id)
            place = "“%s”" % title if title else "this conversation"
            raise RelayError("%s shows background work in %s. Relay will wait until it finishes." % (account["label"], place),
                             retryable=True)
        return paths[0], record

    def live_cli(self, account, cli_id, allowed_target=None):
        records = []
        targets = []
        source_root = Path(account["configDir"])
        others = sorted({self.default} | {Path(a["configDir"]) for a in self.state()["accounts"]}, key=str)
        # The source first, then the destination, so a work message names where the work runs.
        roots = list(dict.fromkeys([source_root] + ([allowed_target] if allowed_target else []) + others))
        for root in roots:
            for path in (root / "sessions").glob("*.json"):
                record = read_json(path, {})
                if record.get("sessionId") != cli_id or not process_alive(record.get("pid")):
                    continue
                expected = record.get("procStart")
                actual = subprocess.run(["/bin/ps", "-p", str(record["pid"]), "-o", "lstart="],
                    env=dict(os.environ, TZ="UTC", LC_ALL="C"), capture_output=True, text=True, timeout=3).stdout.strip()
                if not expected or " ".join(actual.split()) != " ".join(str(expected).split()):
                    raise RelayError("The session process changed since Claude recorded it. No process will be stopped.")
                if record.get("entrypoint") != "claude-desktop":
                    raise RelayError("This conversation is also open in another profile or terminal. Close that copy first.")
                if record.get("status") != "idle":
                    raise RelayError("Claude is still working. Relay will wait until the turn finishes.", retryable=True)
                if root == source_root:
                    issue = _work_issue(account, cli_id, record["pid"])
                elif root == allowed_target:
                    copy_owner = next((a for a in self.state()["accounts"] if Path(a["configDir"]) == root), None)
                    issue = _work_issue(copy_owner, cli_id, record["pid"], title_account=account, tasks=False)
                else:
                    issue = None
                if issue:
                    raise RelayError(issue, retryable=True)
                if root == Path(account["configDir"]):
                    records.append(record)
                elif root == allowed_target:
                    targets.append(record)
                # Other managed Desktop copies may have preloaded the same
                # history. Verified idle observers are protected by the
                # preparing/completed prompt guard; never retire their process.
        if len(targets) > 1:
            raise RelayError("More than one process is using the destination conversation. Close the extra copy first.")
        if len(records) > 1:
            raise RelayError("More than one process is using this conversation. Close the extra one first.")
        if records and records[0].get("status") != "idle":
            raise RelayError("Claude is still working. Relay will wait until the turn finishes.", retryable=True)
        return records[0] if records else None

    def preflight_handoff(self, source_id, target_id):
        """Readiness before temporarily disconnecting a native Remote Control lease."""
        source, target = self.account(source_id), self.account(target_id)
        if not source or not target or source_id == target_id or not target.get('loggedIn') or target.get('duplicateOf'):
            raise RelayError('Connect a different Claude subscription before switching.')
        _, record = self.selected_record(source)
        issue = _moving_draft_issue(source, target, record['cliSessionId'])
        if issue:
            raise RelayError(issue, retryable=True)
        self.live_cli(source, record['cliSessionId'], allowed_target=Path(target['configDir']))
        return self.snapshot()

    def prepare_handoff(self, source_id, target_id, source_remote_enabled=None):
        if source_remote_enabled is not None and type(source_remote_enabled) is not bool:
            raise RelayError('The original Remote Control setting could not be verified. No session was stopped.')
        self.reconcile_guard()
        if not desktop_version_supported(desktop_version()):
            raise RelayError("This Claude app version has not been validated for desktop handoff. Automatic switching is off.")
        source, target = self.account(source_id), self.account(target_id)
        if not source or not target or source_id == target_id or not target.get("loggedIn") or target.get("duplicateOf"):
            raise RelayError("Connect a different Claude subscription before switching.")
        if self.state().get("remoteAccess", {}).get("version") == 1:
            from remote_access import assert_handoff_safe
            assert_handoff_safe(self, source)
        for account in (source, target):
            if account.get('toolSetupIssue') or account.get('remoteSetupIssue'):
                raise RelayError('Finish workspace setup for %s in Relay Settings before switching.' % account['label'])
            if account.get("continuityIssues"):
                raise RelayError("Review the shared memory folders for %s in Relay before switching." % account["label"])
            bundle = Path(account.get("desktopExecutable", str(EXECUTABLE))).parents[2]
            if not desktop_version_supported(desktop_version(bundle)):
                raise RelayError("One Claude profile has an unvalidated app version. Its conversation was kept open.")
            environment = read_json(Path(account["desktopProfileDir"]) / "ccd-environment-config.json", {})
            if environment.get("envVars") or environment.get("scopedEnvVars"):
                raise RelayError("This Claude profile has saved Code environment overrides. Relay cannot verify its conversation storage without reading encrypted settings; use a profile without those overrides for handoff.")
        if not target.get("desktopPid") or not process_alive(target["desktopPid"]):
            raise RelayError("Open the other Claude account before moving this conversation.")
        if not self.state()["desktop"].get("integrationInstalled"):
            raise RelayError("Finish desktop setup before moving a conversation.")
        path, record = self.selected_record(source)
        cli_id = record["cliSessionId"]
        issue = _moving_draft_issue(source, target, cli_id)
        if issue:
            raise RelayError(issue, retryable=True)
        existing_guard = read_json(self.root / "conversation-guards" / (cli_id + ".json"), {})
        if existing_guard.get("phase") in {"complete", "cancelled"} and existing_guard.get("permittedConfig") != source["configDir"]:
            raise RelayError("This conversation has already continued in the other account. Open its current copy from Relay.")
        # Browsing mirrored history can preload an idle destination engine
        # before a handoff journal exists. It is reusable after identity/status
        # checks; active work, terminal writers and duplicate engines still fail.
        process = self.live_cli(source, cli_id, allowed_target=Path(target["configDir"]))
        transcripts = list((self.default / "projects").glob("*/" + cli_id + ".jsonl"))
        if len(transcripts) != 1 or transcripts[0].is_symlink() or transcripts[0].stat().st_nlink != 1:
            raise RelayError("The saved transcript could not be verified. The source conversation was kept open.")
        transcript = transcripts[0]
        stat = transcript.stat()
        if stat.st_size == 0:
            raise RelayError("Wait for Claude to save this conversation before switching.")
        target_records = Path(target["desktopProfileDir"]) / "claude-code-sessions" / str(target.get("desktopAccountUuid", ""))
        existing = [read_json(p, {}) for p in target_records.glob("*/local_*.json")]
        existing = [r for r in existing if r.get("cliSessionId") == cli_id and not r.get("isArchived")]
        if len(existing) > 1:
            raise RelayError("More than one destination view uses this conversation. Close the extra copy first.")
        native_target = existing[0].get("sessionId") if existing else "local_" + cli_id
        try:
            uuid.UUID(native_target.removeprefix("local_"))
        except (ValueError, TypeError, AttributeError):
            raise RelayError("The destination’s saved conversation identity could not be verified.")
        # The user-facing native import verifies the transcript again; Relay never changes it.
        transaction = {"id": uuid.uuid4().hex, "phase": "preparing", "sessionId": cli_id,
            "source": source_id, "target": target_id, "sourcePid": process.get("pid") if process else None,
            "sourceProcStart": process.get("procStart") if process else None,
            "sourceRecordPath": str(path), "transcriptPath": str(transcript), "transcriptSize": stat.st_size,
            "transcriptMtime": stat.st_mtime_ns, "cwd": record["cwd"], "model": record.get("model"),
            "transcriptFingerprint": transcript_fingerprint(transcript),
            "effort": record.get("effort"), "nativeSessionId": native_target,
            "permissionMode": record.get("permissionMode"),
            "bypassChosenInApp": record.get("bypassChosenInApp") is True,
            "sourceNativeSessionId": record["sessionId"], "startedAt": time.time(),
            "sourceLastAssistantUuidPresent": 'lastAssistantUuid' in record,
            "sourceLastAssistantUuid": record.get('lastAssistantUuid'),
            "sourceRemoteWasEnabled": source_remote_enabled,
            "targetAccountUuid": target.get("desktopAccountUuid")}
        from session_tools import needs_refresh
        transaction['targetToolsConfiguredAt'] = target.get('toolsConfiguredAt')
        transaction['targetToolsConfigurationGeneration'] = target.get('toolsConfigurationGeneration')
        transaction['targetToolsNeedRefresh'] = needs_refresh(self, transaction)
        recovery = self.root / "history-backups" / cli_id / (transaction["transcriptFingerprint"]["sha256"] + ".jsonl")
        recovery.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not recovery.exists():
            with recovery.open("xb") as output, transcript.open("rb") as source_stream:
                os.fchmod(output.fileno(), 0o600)
                shutil.copyfileobj(source_stream, output)
                output.flush()
                os.fsync(output.fileno())
        if transcript_fingerprint(recovery)["sha256"] != transaction["transcriptFingerprint"]["sha256"]:
            raise RelayError("The conversation changed while its recovery copy was saved. Try again after Claude finishes.")
        transaction["recoveryPath"] = str(recovery)
        with locked(self.root / "handoff.lock", blocking=False):
            previous = read_json(self.guard_path, {})
            if previous.get("phase") == "preparing":
                raise RelayError("Another handoff is already in progress.")
            atomic_json(self.guard_path, transaction)
            self.save_session_guard(transaction)
        return dict(self.snapshot(), handoff=transaction)

    def commit_handoff(self, transaction_id):
        with locked(self.root / "handoff.lock"), locked(self.root / 'shared-tools.lock'):
            transaction = read_json(self.guard_path, {})
            if transaction.get("id") != transaction_id or transaction.get("phase") != "preparing":
                raise RelayError("This handoff is no longer current.")
            source, target = self.account(transaction["source"]), self.account(transaction["target"])
            if not source or not target or target.get("desktopAccountUuid") != transaction.get("targetAccountUuid"):
                raise RelayError("The target account changed during handoff. Your source conversation is still available.")
            issue = _moving_draft_issue(source, target, transaction["sessionId"])
            if issue:
                raise RelayError(issue + " Both accounts were kept open.", retryable=True)
            if self.state().get('remoteAccess', {}).get('version') == 1:
                if not source or source.get('selectedSessionId') != transaction.get('sourceNativeSessionId'):
                    raise RelayError('The source conversation changed during handoff. No process was stopped.', retryable=True)
                from remote_access import assert_handoff_safe
                assert_handoff_safe(self, source)
            records = Path(target["desktopProfileDir"]) / "claude-code-sessions" / target["desktopAccountUuid"]
            imported = [read_json(p, {}) for p in records.glob("*/" + transaction["nativeSessionId"] + ".json")]
            imported = [r for r in imported if r.get("cliSessionId") == transaction["sessionId"]]
            if len(imported) != 1:
                raise RelayError("Claude has not confirmed the imported conversation yet. The source session was kept open.")
            destination = imported[0]
            if Path(destination.get("cwd", "/")).resolve() != Path(transaction["cwd"]).resolve():
                raise RelayError("The destination opened a different project folder. The original session was kept open.")
            for key, label in (("model", "model"), ("effort", "effort level"), ("permissionMode", "permission mode")):
                if transaction.get(key) and destination.get(key) != transaction[key]:
                    raise RelayError("Select the same %s in the destination Claude window, then retry the handoff. The original session was kept open." % label)
            process = self.live_cli(source, transaction["sessionId"], allowed_target=Path(target["configDir"]))
            _verify_source_branch(transaction)
            from session_tools import assert_target_fresh
            assert_target_fresh(self, transaction)
            transcript = Path(transaction["transcriptPath"])
            verify_handoff_transcript(transaction)
            if process:
                if process.get("pid") != transaction.get("sourcePid"):
                    raise RelayError("Claude restarted this session during handoff. No process was stopped.")
                if process.get("procStart") != transaction.get("sourceProcStart"):
                    raise RelayError("Claude restarted this session during handoff. No process was stopped.")
                command = subprocess.run(["/bin/ps", "-p", str(process["pid"]), "-o", "comm="],
                    capture_output=True, text=True, timeout=3).stdout.strip()
                if not command.lower().endswith("/claude"):
                    raise RelayError("The source process identity could not be verified. No process was stopped.")
                if self.state().get('remoteAccess', {}).get('version') == 1:
                    assert_handoff_safe(self, source)
                # A command can start after the checks above; this is the last look before stopping.
                issue = _work_issue(source, transaction["sessionId"], process["pid"])
                if issue:
                    raise RelayError(issue, retryable=True)
                os.kill(process["pid"], signal.SIGTERM)
                deadline = time.monotonic() + 8
                while process_alive(process["pid"]) and time.monotonic() < deadline:
                    time.sleep(0.1)
                if process_alive(process["pid"]):
                    raise RelayError("Claude is still closing the source session. Relay will not enable a second writer.")
            _verify_source_branch(transaction)
            verify_handoff_transcript(transaction)
            transaction.update(phase="complete", completedAt=time.time(), permittedConfig=target["configDir"])
            atomic_json(self.guard_path, transaction)
            self.save_session_guard(transaction)
            target_limited = remaining(self.usages().get(target["id"], {}), time.time()) == 0

            def finish(state):
                state.update(preferredAccountId=target["id"], workspace={
                    "accountId": target["id"], "nativeSessionId": transaction["nativeSessionId"],
                    "cliSessionId": transaction["sessionId"], "updatedAt": time.time()})
                # Relay paused automatic switching after failed attempts; a move
                # that completes shows the cause is gone. A user's "off" stays off,
                # and a move into an account at its limit must not bounce straight back.
                if state.get("automaticSwitchingPaused") and not target_limited:
                    state.pop("automaticSwitchingPaused")
                    state["automaticSwitching"] = True
            self.mutate(finish)
        return dict(self.snapshot(), handoff=transaction)

    STOP_SECONDS = 8
    # The conversation kinds a single switch refuses (selected_record); move_all keeps them too.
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

    def _still_idle(self, record):
        """Re-read an engine's record just before stopping it: same process, still idle, still Claude Code."""
        fresh = self._verified_engine(Path(record["recordPath"]))
        if not fresh or fresh["pid"] != record["pid"] or fresh.get("procStart") != record.get("procStart") \
                or fresh.get("status") != "idle":
            return None
        command = subprocess.run(["/bin/ps", "-p", str(fresh["pid"]), "-o", "comm="],
            capture_output=True, text=True, timeout=3).stdout.strip()
        return fresh if command.lower().endswith("/claude") else None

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

    def _catalog(self, account):
        """The account's saved conversation records, by CLI session."""
        records = {}
        if not account.get("desktopProfileDir") or not account.get("desktopAccountUuid"):
            return records
        root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
        for path in root.glob("*/local_*.json"):
            try:
                record = read_json(path, {})
            except RelayError:
                continue
            if isinstance(record, dict) and isinstance(record.get("cliSessionId"), str):
                records.setdefault(record["cliSessionId"], record)
        return records

    def _carry_count(self, account):
        """How many other conversations a switch from this account would take along: the ones it owns, and
        idle ones open in it that no other account owns. Busy ones stay, and the one on screen is the switch's own."""
        try:
            journal = read_json(self.guard_path, {})
        except RelayError:
            journal = {}
        configs = {account["configDir"], str(Path(account["configDir"]).resolve())}
        carried, busy = set(), set()
        for path in (self.root / "conversation-guards").glob("*.json"):
            if self._owner(path.stem, journal) in configs:
                carried.add(path.stem)
        for path in (Path(account["configDir"]) / "sessions").glob("*.json"):
            try:
                record = read_json(path, {})
            except RelayError:
                continue
            session = record.get("sessionId") if isinstance(record, dict) else None
            if not isinstance(session, str) or not process_alive(record.get("pid")):
                continue
            if record.get("status") != "idle":
                busy.add(session)
            elif record.get("entrypoint") == "claude-desktop" and self._owner(session, journal) in {None} | configs:
                carried.add(session)
        carried -= busy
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

    def move_all(self, source_id, target_id):
        """Hand every idle conversation the source account owns to the target account.

        Each conversation is handled like a single switch: claim it with a
        "preparing" record (neither account accepts prompts), re-read its engine
        and check for running work, then stop it. Every claimed conversation
        ends complete or restored, even if a later check fails. A conversation
        the target already owns only has the source's leftover copy closed;
        ones a third account owns are left alone. Kept ones come back with the reason.
        """
        source, target = self.account(source_id), self.account(target_id)
        if not source or not target or source_id == target_id:
            raise RelayError("Choose two different connected accounts.")
        for account in (source, target):
            version = account.get("desktopVersion")
            if version and not desktop_version_supported(version):
                raise RelayError("Claude %s in %s hasn’t been checked with Relay yet, so moves are paused until Relay "
                                 "is updated." % (version, account["label"]))
        if self.state().get("remoteAccess", {}).get("version") == 1:
            from remote_access import assert_handoff_safe, switch_readable
            # Where Claude shows a switch per conversation, Relay can read only the one on screen,
            # which is rarely one this stops; each conversation's own flags decide below instead.
            if not switch_readable(source):
                assert_handoff_safe(self, source)
        with locked(self.root / "handoff.lock"):
            journal = read_json(self.guard_path, {})
            if journal.get("phase") == "preparing":
                raise RelayError("Another switch is in progress. Try again when it finishes.", retryable=True)
            source_configs = {source["configDir"], str(Path(source["configDir"]).resolve())}
            target_configs = {target["configDir"], str(Path(target["configDir"]).resolve())}
            catalog = self._catalog(source)

            def title(cli_id):
                record = catalog.get(cli_id) or {}
                name = record.get("title") if isinstance(record.get("title"), str) else ""
                if not name.strip() and isinstance(record.get("cwd"), str):
                    name = Path(record["cwd"]).name
                return name.strip()[:80] or "Untitled conversation"

            engines = {}
            for account in self.state()["accounts"]:
                for record in self._desktop_engines(account["configDir"]):
                    engines.setdefault(record["sessionId"], []).append((account, record))
            visible = _selected_cli(source)
            from remote_access import on_screen_state
            screen = on_screen_state(source)
            moved, kept, started, pinned = [], [], [], set()
            now = time.time()
            claim = {"phase": "preparing", "source": source["id"], "target": target["id"], "movedAt": now}
            done = {"phase": "complete", "permittedConfig": target["configDir"], "source": source["id"],
                    "target": target["id"], "movedAt": now}
            try:
                for cli_id, holders in engines.items():
                    mine = [record for account, record in holders if account["id"] == source["id"]]
                    if not mine:
                        continue
                    owner = self._owner(cli_id, journal)
                    # Already the target's: the source refuses its prompts, so only the copy left there closes.
                    leftover = owner in target_configs
                    if not leftover and owner not in (None, "moving", "unreadable") and owner not in source_configs:
                        continue  # Owned by a third account: not the source's to give away.
                    reason = {"moving": "Relay is already moving it",
                              "unreadable": "its handoff record couldn’t be read"}.get(owner)
                    record = catalog.get(cli_id) or {}
                    for keys, why in self.EXCLUDED_KINDS:
                        if not reason and any(record.get(key) for key in keys):
                            reason = why
                    third = [account["label"] for account, _ in holders if account["id"] not in (source["id"], target["id"])]
                    if not reason and third:
                        reason = "it’s also open in %s" % third[0]
                    if not reason and any(r.get("entrypoint") != "claude-desktop" for r in mine):
                        reason = "it’s open in a terminal"
                    # The target may be replying in a conversation it owns; that doesn't hold back its leftover.
                    replying = mine if leftover else [r for _, r in holders]
                    if not reason and any(r.get("status") != "idle" for r in replying):
                        reason = "Claude is still replying"
                    if not reason and cli_id == visible and source.get("unsentDraft"):
                        reason = "it has unsent text"
                    if not reason and cli_id == visible and source.get("backgroundWork"):
                        reason = "its window shows background work"
                    if not reason and cli_id == visible and screen in {"connected", "connecting"}:
                        reason = "its Remote Control is connected"
                    reason = reason or _remote_reason(record)
                    for engine in mine:
                        reason = reason or describe_work(running_work(engine["pid"], cli_id))
                    if reason:
                        kept.append({"title": title(cli_id), "reason": reason})
                        continue
                    # Claim first: while the record says preparing, neither account accepts a prompt.
                    # A leftover's record already refuses prompts in the source, so it needs no claim.
                    previous = None if leftover else self._guard_bytes(cli_id)
                    if not leftover:
                        atomic_json(self.root / "conversation-guards" / (cli_id + ".json"), claim)
                    try:
                        fresh = [self._still_idle(engine) for engine in mine]
                        problem = None if all(fresh) else "Claude started replying"
                        for engine in fresh if not problem else []:
                            problem = problem or describe_work(running_work(engine["pid"], cli_id))
                        if problem:
                            if not leftover:
                                self._restore_guard(cli_id, previous)
                            kept.append({"title": title(cli_id), "reason": problem})
                            continue
                        for engine in fresh:
                            os.kill(engine["pid"], signal.SIGTERM)
                    except BaseException:
                        if not leftover:
                            self._restore_guard(cli_id, previous)
                        raise
                    started.append((cli_id, fresh, previous, not leftover))
            finally:
                # Every claimed conversation ends complete or restored, even when a later check failed.
                deadline = time.monotonic() + self.STOP_SECONDS
                while time.monotonic() < deadline and any(process_alive(e["pid"]) for _, fresh, _, _ in started for e in fresh):
                    time.sleep(0.1)
                for cli_id, fresh, previous, claimed in started:
                    if any(process_alive(engine["pid"]) for engine in fresh):
                        if claimed:
                            self._restore_guard(cli_id, previous)
                        kept.append({"title": title(cli_id), "reason": "it didn’t stop"})
                    else:
                        if claimed:
                            atomic_json(self.root / "conversation-guards" / (cli_id + ".json"), done)
                            pinned.add(cli_id)
                        moved.append(title(cli_id))
            # Earlier switches that left conversations with the source now name the target.
            kept_ids = {cli_id for cli_id, holders in engines.items()
                        if any(account["id"] == source["id"] for account, _ in holders)} - pinned
            for path in (self.root / "conversation-guards").glob("*.json"):
                if path.stem in pinned or path.stem in kept_ids or self._owner(path.stem, {}) not in source_configs:
                    continue
                atomic_json(path, done)
                pinned.add(path.stem)
            # An idle copy already open in the target may have loaded the conversation before the
            # source's last turns. Stop it so the next prompt there starts from the transcript,
            # unless Claude says a phone can reach it there.
            target_catalog = self._catalog(target)
            for cli_id in pinned:
                if _remote_reason(target_catalog.get(cli_id) or {}):
                    continue
                for account, engine in engines.get(cli_id, []):
                    if account["id"] == target["id"] and engine.get("entrypoint") == "claude-desktop":
                        fresh = self._still_idle(engine)
                        if fresh and not describe_work(running_work(fresh["pid"], cli_id, tasks=False)):
                            os.kill(fresh["pid"], signal.SIGTERM)
            if journal.get("sessionId") in pinned:
                atomic_json(self.guard_path, dict(journal, **done))
            self.mutate(lambda state: state.update(preferredAccountId=target["id"]))
        return {"moved": sorted(moved), "kept": kept, "owners": len(pinned)}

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
        if transaction.get("id") != transaction_id or transaction.get("phase") != "preparing":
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

    def cancel_handoff(self, transaction_id):
        with locked(self.root / "handoff.lock"):
            transaction = read_json(self.guard_path, {})
            if transaction.get("id") == transaction_id and transaction.get("phase") == "preparing":
                transaction["phase"] = "cancelled"
                source = self.account(transaction["source"])
                transaction["permittedConfig"] = source["configDir"] if source else str(self.default)
                atomic_json(self.guard_path, transaction)
                self.save_session_guard(transaction)
                if source:
                    self.mutate(lambda s: s.update(workspace={"accountId": source["id"],
                        "nativeSessionId": transaction.get("sourceNativeSessionId", source.get("selectedSessionId")),
                        "cliSessionId": transaction["sessionId"], "updatedAt": time.time()}))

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
    if current.get("sessionId") == session_id:
        transaction = current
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
    elif action == "remote-access":
        from remote_access import configure
        configure(store, payload.get("enabled"))
    elif action == "prepare":
        return store.prepare_handoff(payload["source"], payload["target"], payload.get('sourceRemoteWasEnabled'))
    elif action == "handoff-preflight":
        return store.preflight_handoff(payload["source"], payload["target"])
    elif action == "refresh-target-tools":
        from session_tools import refresh_target
        refresh_target(store, payload['id'])
    elif action == "commit":
        return store.commit_handoff(payload["id"])
    elif action == "reload-blockers":
        return dict(store.snapshot(), reloadBlockers=store.reload_blockers(payload.get("id")))
    elif action == "move-all":
        result = store.move_all(payload.get("source"), payload.get("target"))
        return dict(store.snapshot(), moveAll=result)
    elif action == "import-status":
        return store.import_status(payload["id"])
    elif action == "cancel":
        store.cancel_handoff(payload["id"])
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
