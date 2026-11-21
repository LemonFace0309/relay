"""Retire only a stale, verified idle destination SDK during guarded handoff.

Claude Desktop owns restarting its SDK. This helper never launches a process,
reads credentials or transcripts, or stops the GUI or another conversation.
"""
from __future__ import annotations

import calendar
from email.utils import parsedate
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import time
import uuid

from storage import RelayError, atomic_json, identifier, locked, read_json
from remote_access import assert_handoff_safe


MAX_RUNTIME_RECORDS = 4096
MAX_RUNTIME_BYTES = 64 * 1024
EXIT_TIMEOUT = 8.0
POLL_INTERVAL = 0.1


def _failure(message):
    return RelayError(message, retryable=True)


def _uuid(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError) as error:
        raise _failure("The handoff conversation could not be verified. No session was stopped.") from error


def _namespace(store, account):
    try:
        account_id = identifier(account.get("id"))
        directory = Path(account["configDir"])
        desktop = Path(account["desktopProfileDir"])
        expected = Path(store.default) if account.get("isDefault") else Path(store.profiles) / account_id
        original = getattr(store, "original_desktop", None)
        expected_desktop = Path(original) if account.get("isDefault") and original else (
            desktop if account.get("isDefault") else Path(store.root) / "desktop-profiles" / account_id)
        if (not directory.is_absolute() or not desktop.is_absolute() or not directory.is_dir() or not desktop.is_dir() or
                directory.is_symlink() or desktop.is_symlink() or directory.resolve() != expected.resolve() or
                desktop.resolve() != expected_desktop.resolve() or (directory / "sessions").is_symlink()):
            raise ValueError()
        return directory.resolve(), desktop.resolve()
    except (KeyError, TypeError, ValueError, OSError, RelayError) as error:
        raise _failure("The destination account's private session location could not be verified. No session was stopped.") from error


def _scope(store, transaction, selection=False):
    if not isinstance(transaction, dict):
        raise _failure("This handoff is no longer current.")
    session = _uuid(transaction.get("sessionId"))
    native = transaction.get("nativeSessionId")
    if not isinstance(native, str) or not native.startswith("local_"):
        raise _failure("The destination conversation could not be verified. No session was stopped.")
    _uuid(native[6:])
    state = store.state()
    accounts = state.get("accounts", [])
    if not isinstance(accounts, list) or any(not isinstance(item, dict) for item in accounts):
        raise _failure("The handoff account registry could not be verified. No session was stopped.")
    matches = [item for item in accounts if isinstance(item, dict) and item.get("id") == transaction.get("target")]
    sources = [item for item in accounts if isinstance(item, dict) and item.get("id") == transaction.get("source")]
    if (len(matches) != 1 or len(sources) != 1 or transaction.get("source") == transaction.get("target") or
            not matches[0].get("loggedIn") or matches[0].get("duplicateOf")):
        raise _failure("The handoff accounts changed. No session was stopped.")
    target = matches[0]
    _namespace(store, target)
    if transaction.get("targetAccountUuid") != target.get("desktopAccountUuid") or not target.get("desktopAccountUuid"):
        raise _failure("The destination account changed during handoff. No session was stopped.")
    if selection and target.get("selectedSessionId") != native:
        raise _failure("The destination selected a different conversation. No session was stopped.")
    return target, accounts, session


def _configuration(account, transaction, captured=False):
    current = account.get("toolsConfiguredAt")
    generation = account.get("toolsConfigurationGeneration")
    expected = transaction.get("targetToolsConfiguredAt", current)
    expected_generation = transaction.get("targetToolsConfigurationGeneration", generation)
    if current is None and expected is None and not captured:
        return None
    if (not isinstance(current, (int, float)) or isinstance(current, bool) or not math.isfinite(current) or current <= 0 or
            not isinstance(expected, (int, float)) or isinstance(expected, bool) or not math.isfinite(expected) or expected <= 0 or
            current != expected or generation != expected_generation):
        raise _failure("The destination tool configuration changed during handoff. Retry the handoff before refreshing its session.")
    if generation is not None and (not isinstance(generation, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", generation)):
        raise _failure("The destination tool configuration could not be verified. No session was stopped.")
    if captured and ("targetToolsConfiguredAt" not in transaction or
            "targetToolsConfigurationGeneration" not in transaction or generation is None):
        raise _failure("This handoff has no verified tool configuration snapshot. Retry the handoff.")
    return float(expected)


def _process(pid, timeout=2.0):
    """Ask ps for executable identity only; never inspect arguments or environment."""
    if type(pid) is not int or pid < 2:
        raise _failure("The destination session process could not be verified. No session was stopped.")
    try:
        result = subprocess.run(["/bin/ps", "-ww", "-p", str(pid), "-o", "lstart=,comm="],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout,
            env={"TZ": "UTC", "LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise _failure("The destination session process could not be verified. No session was stopped.") from error
    raw = result.stdout.strip()
    if result.returncode in (0, 1) and not raw:
        return None
    parts = raw.split(None, 5)
    if result.returncode or len(parts) != 6 or "\n" in raw:
        raise _failure("The destination session process could not be verified. No session was stopped.")
    started = " ".join(parts[:5])
    parsed = parsedate(started)
    if parsed is None:
        raise _failure("The destination session start time could not be verified. No session was stopped.")
    return {"pid": pid, "procStart": started, "startedAt": calendar.timegm(parsed), "executable": parts[5]}


def _sdk_executable(store, account, executable):
    _, desktop = _namespace(store, account)
    try:
        path = Path(executable)
        if not path.is_absolute() or path.parts[-4:] != ("claude.app", "Contents", "MacOS", "claude"):
            return False
        relative = path.resolve().relative_to((desktop / "claude-code").resolve())
        return (len(relative.parts) == 6 and bool(re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", relative.parts[0])) and
                bool(re.fullmatch(r"[A-Za-z0-9_-]{8,128}", relative.parts[1])) and
                relative.parts[2:] == ("claude.app", "Contents", "MacOS", "claude"))
    except (OSError, ValueError, TypeError):
        return False


def _runtime(path):
    try:
        descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > MAX_RUNTIME_BYTES:
                raise ValueError()
            raw = stream.read(MAX_RUNTIME_BYTES + 1)
            after = os.fstat(stream.fileno())
            if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError()
        if len(raw) > MAX_RUNTIME_BYTES:
            raise ValueError()
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()
        return value, info.st_mtime
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError, RecursionError) as error:
        raise _failure("Claude's private session records could not be verified. No session was stopped.") from error


def _bound_target(store, transaction, target, accounts, session):
    candidates = []
    gui_pids = {item.get("desktopPid") for item in accounts if type(item.get("desktopPid")) is int}
    for account in accounts:
        directory, _ = _namespace(store, account)
        for count, path in enumerate((directory / "sessions").glob("*.json")):
            if count >= MAX_RUNTIME_RECORDS:
                raise _failure("Claude has too many session records to verify this handoff. No session was stopped.")
            loaded = _runtime(path)
            if not loaded:
                continue
            record, modified = loaded
            try:
                matches = str(uuid.UUID(record.get("sessionId"))) == session
            except (ValueError, TypeError, AttributeError):
                matches = False
            if not matches:
                continue
            process = _process(record.get("pid"))
            if process is None:
                continue
            expected = record.get("procStart")
            if not isinstance(expected, str) or process["procStart"] != " ".join(expected.split()):
                raise _failure("The conversation's session process changed. No session was stopped.")
            if record.get("entrypoint") != "claude-desktop":
                raise _failure("This conversation is open in a terminal or an unverified session. Close that copy before switching.")
            if record.get("status") != "idle":
                raise _failure("Claude is still working in this conversation. Relay will wait before refreshing tools.")
            if process["pid"] in gui_pids or process["pid"] == os.getpid() or not _sdk_executable(store, account, process["executable"]):
                raise _failure("The conversation's Desktop SDK executable could not be verified. No session was stopped.")
            if account["id"] == target["id"]:
                candidates.append(dict(process, recordPath=str(path), recordMtime=modified, configDir=str(directory)))
    if len(candidates) > 1:
        raise _failure("More than one SDK is bound to the destination conversation. Close the extra copy before switching.")
    if candidates and candidates[0]["pid"] == transaction.get("sourcePid"):
        raise _failure("The destination session overlaps the source process. No session was stopped.")
    return candidates[0] if candidates else None


def needs_refresh(store, transaction):
    """Return false without inspecting runtimes when no tool change was stamped."""
    target, accounts, session = _scope(store, transaction)
    configured = _configuration(target, transaction)
    if configured is None:
        return False
    process = _bound_target(store, transaction, target, accounts, session)
    latest, _, _ = _scope(store, transaction)
    _configuration(latest, transaction)
    return bool(process and process["startedAt"] < configured)


def _same_process(expected, actual):
    return bool(actual and all(actual.get(key) == expected.get(key) for key in ("pid", "procStart", "executable")))


def _fresh(process, transaction, configured):
    marker = transaction.get("targetToolsRefresh")
    if marker is None:
        return bool(process and process["startedAt"] >= configured)
    if (not isinstance(marker, dict) or type(marker.get("retiredPid")) is not int or marker["retiredPid"] < 2 or
            not isinstance(marker.get("retiredProcStart"), str) or not marker["retiredProcStart"].strip() or
            marker.get("generation") != transaction.get("targetToolsConfigurationGeneration") or
            not isinstance(marker.get("startedAt"), (int, float)) or isinstance(marker["startedAt"], bool) or
            not math.isfinite(marker["startedAt"]) or marker["startedAt"] < configured or
            not isinstance(marker.get("completedAt"), (int, float)) or isinstance(marker["completedAt"], bool) or
            not math.isfinite(marker["completedAt"]) or marker["completedAt"] < marker["startedAt"]):
        raise _failure("The destination tool refresh evidence could not be verified. Relay kept the source conversation open.")
    return bool(process and (process["pid"], process["procStart"]) !=
        (marker["retiredPid"], " ".join(marker["retiredProcStart"].split())) and process["recordMtime"] >= marker["startedAt"])


def _wait_for_exit(process):
    deadline = time.monotonic() + EXIT_TIMEOUT
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _failure("Claude is still closing the destination SDK. Relay kept the handoff guarded; retry after it exits.")
        actual = _process(process["pid"], timeout=min(2.0, remaining))
        if actual is None or actual["procStart"] != process["procStart"]:
            return
        time.sleep(min(POLL_INTERVAL, max(0.0, deadline - time.monotonic())))


def refresh_target(store, transaction_id):
    """SIGTERM one stale idle destination SDK, then leave native resume to Claude."""
    with locked(Path(store.root) / "handoff.lock"), locked(Path(store.root) / "shared-tools.lock"):
        path = Path(getattr(store, "guard_path", Path(store.root) / "handoff.json"))
        transaction = read_json(path, {})
        if transaction.get("id") != transaction_id or transaction.get("phase") != "preparing":
            raise _failure("This handoff is no longer current. No session was stopped.")
        target, accounts, session = _scope(store, transaction, selection=True)
        assert_handoff_safe(store, target)
        configured = _configuration(target, transaction, captured=transaction.get("targetToolsNeedRefresh") is True)
        if transaction.get("targetToolsNeedRefresh") is not True or configured is None:
            return transaction
        process = _bound_target(store, transaction, target, accounts, session)
        if process is None or _fresh(process, transaction, configured):
            return transaction
        if transaction.get("targetToolsRefresh") is not None:
            raise _failure("The destination is still loading the updated tools. Relay kept the source conversation open; wait for the destination session, then retry.")
        # Repeat metadata, selection, generation, Remote OFF, and kernel identity
        # checks immediately before the one permitted signal.
        current = read_json(path, {})
        if current != transaction:
            raise _failure("The handoff changed while its destination SDK was checked. No session was stopped.")
        target, accounts, session = _scope(store, current, selection=True)
        _configuration(target, current, captured=True)
        verified = _bound_target(store, current, target, accounts, session)
        if not _same_process(process, verified):
            raise _failure("The destination SDK changed before refresh. No session was stopped.")
        with locked(Path(store.state_lock)):
            target, _, _ = _scope(store, current, selection=True)
            _configuration(target, current, captured=True)
            assert_handoff_safe(store, target)
            if not _same_process(process, _process(process["pid"])):
                raise _failure("The destination SDK changed before refresh. No session was stopped.")
            started = time.time()
            try:
                os.kill(process["pid"], signal.SIGTERM)
            except ProcessLookupError:
                pass
            except OSError as error:
                raise _failure("The destination SDK could not be closed. Relay kept the handoff guarded.") from error
        _wait_for_exit(process)
        completed = time.time()
        transaction.update(targetToolsRetiredPid=process["pid"], targetToolsRetiredProcStart=process["procStart"],
                           targetToolsRetiredAt=completed, targetToolsRefresh={"retiredPid": process["pid"],
                               "retiredProcStart": process["procStart"], "startedAt": started,
                               "completedAt": completed, "generation": transaction["targetToolsConfigurationGeneration"]})
        atomic_json(path, transaction)
        if hasattr(store, "save_session_guard"):
            store.save_session_guard(transaction)
        return transaction


def assert_target_fresh(store, transaction):
    """After retirement, commit requires a newly bound, verified destination SDK."""
    if transaction.get("targetToolsNeedRefresh") is not True:
        if transaction.get("targetToolsConfigurationGeneration") is not None:
            target, _, _ = _scope(store, transaction)
            _configuration(target, transaction, captured=True)
        return
    target, accounts, session = _scope(store, transaction, selection=True)
    configured = _configuration(target, transaction, captured=True)
    process = _bound_target(store, transaction, target, accounts, session)
    latest, _, _ = _scope(store, transaction, selection=True)
    _configuration(latest, transaction, captured=True)
    if not _fresh(process, transaction, configured):
        raise _failure("The destination is still loading the updated tools. Relay kept the source conversation open; wait for the destination session, then retry.")
