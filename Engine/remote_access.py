"""Native Remote Control preferences and conservative Desktop handoff checks.

Claude owns authentication, eligibility, remote registration, and connections.
This module never starts a server, reads credentials, or stores remote URLs or
bridge IDs. A saved bridge binding is history, not evidence of a live connection.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time
import uuid

from storage import RelayError, atomic_json, finite_number, locked, process_alive, read_json


SCHEMA_VERSION = 1
DESKTOP_PREFERENCE = "ccRemoteControlDefaultEnabled"
VERIFIED_DESKTOP_VERSIONS = {"6.6395.1"}
OBSERVATION_MAX_AGE = 5
# Claude 6.28899.x hides each conversation's Remote Control switch from Accessibility and ignores
# presses on it, so its own Remote Control log decides instead (see assert_handoff_safe).
REMOTE_CONTROL_LOG = Path.home() / "Library/Logs/Claude/remote-control.log"
_STATE_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)? \[\w+\] state \S+ → \S+ .*\bsessions=(\d+)\b")


def switch_readable(account):
    """Claude builds whose per-conversation Remote Control switch Relay can read and set."""
    return account.get("desktopVersion") in VERIFIED_DESKTOP_VERSIONS


def _process_start(pid):
    if type(pid) is not int:
        return None
    try:
        output = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True,
                                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}, timeout=3).stdout
        return time.mktime(time.strptime(" ".join(output.split()), "%a %b %d %H:%M:%S %Y"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _logged_remote_sessions(since, limit=512 * 1024):
    """Connected Remote Control sessions in Claude's latest state line, if written since `since`."""
    try:
        with REMOTE_CONTROL_LOG.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - limit))
            lines = stream.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        match = _STATE_LINE.match(line)
        if match:
            stamp = time.mktime(time.strptime(match.group(1), "%Y-%m-%d %H:%M:%S"))
            return int(match.group(2)) if since is not None and stamp >= since else None
    return None


def _steered_from_phone(account):
    """Claude's own flag for a conversation currently driven by a remote client."""
    root = Path(account.get("desktopProfileDir", "")) / "claude-code-sessions" / str(account.get("desktopAccountUuid"))
    for path in root.glob("*/" + str(account.get("selectedSessionId")) + ".json"):
        try:
            record = read_json(path, {})
        except RelayError:
            return True
        return isinstance(record, dict) and record.get("steeredByRemoteClient") is True
    return False


def _account(store, value):
    account_id = value.get("id") if isinstance(value, dict) else value
    account = store.account(account_id)
    if not account:
        raise RelayError("This account is no longer connected.")
    return account


def _policy(store):
    policy = store.state().get("remoteAccess")
    if (isinstance(policy, dict) and policy.get("version") == SCHEMA_VERSION and
            type(policy.get("enabled")) is bool):
        return policy["enabled"]
    return None


def _object(path):
    """Read strictly and retain bytes for a check before an atomic replacement."""
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    except OSError as error:
        raise RelayError("Remote Control settings could not be read. Existing files were kept intact.") from error
    try:
        data = json.loads(original)
        if not isinstance(data, dict):
            raise ValueError("object required")
        json.dumps(data, allow_nan=False)
    except (ValueError, UnicodeError, TypeError) as error:
        raise RelayError("Remote Control settings are invalid. Existing files were kept intact.") from error
    return data, original


def _preferences(config):
    preferences = config.get("preferences", {})
    value = preferences.get(DESKTOP_PREFERENCE) if isinstance(preferences, dict) else None
    if not isinstance(preferences, dict) or (value is not None and type(value) is not bool):
        raise RelayError("Claude Desktop preferences are invalid. Existing files were kept intact.")
    return preferences


def _version(store, account):
    return account.get("desktopVersion") or store.state().get("desktop", {}).get("version")


def _running(account):
    # The Desktop integration must refresh process ownership before configuring.
    return process_alive(account.get("desktopPid"))


def _settings_path(account):
    # Resolve the existing shared settings link, so atomic_json never replaces it.
    return (Path(account["configDir"]) / "settings.json").resolve()


def _desktop_path(account):
    return Path(account["desktopProfileDir"]) / "claude_desktop_config.json"


def _file_plan(store, accounts, enabled):
    plans, desktop_paths = {}, set()
    # Provisioning a single new account must also reject another account's
    # existing native profile. Sharing Code settings never shares this file.
    for managed in store.state()["accounts"]:
        if not managed.get("desktopProfileDir"):
            continue
        path = _desktop_path(managed)
        resolved = path.resolve()
        if path.is_symlink() or resolved in desktop_paths:
            raise RelayError("Claude Desktop profiles must keep separate preferences for each account.")
        desktop_paths.add(resolved)
    for account in accounts:
        path = _settings_path(account)
        settings, original = _object(path)
        settings["remoteControlAtStartup"] = enabled
        plans[path] = (original, settings)
        if not account.get("desktopProfileDir"):
            continue
        path = _desktop_path(account)
        config, original = _object(path)
        preferences = _preferences(config)
        if _version(store, account) not in VERIFIED_DESKTOP_VERSIONS or _running(account):
            continue
        config["preferences"] = dict(preferences, **{DESKTOP_PREFERENCE: enabled})
        plans[path] = (original, config)
    return plans


def _unchanged(path, expected):
    try:
        actual = path.read_bytes()
    except FileNotFoundError:
        actual = None
    except OSError as error:
        raise RelayError("Remote Control settings changed during configuration. Refresh and try again.") from error
    if actual != expected:
        raise RelayError("Remote Control settings changed during configuration. Refresh and try again.")


def _apply(store, accounts, enabled):
    plans = _file_plan(store, accounts, enabled)
    # Validate every file before changing the first one. Each replacement is
    # atomic; a failed filesystem write can still require a later retry.
    for path, (original, _) in plans.items():
        _unchanged(path, original)
    for path, (original, value) in plans.items():
        if original is not None and json.loads(original) == value:
            continue
        _unchanged(path, original)
        try:
            atomic_json(path, value)
        except OSError as error:
            raise RelayError("Remote Control preferences could not all be saved. Refresh and try again.") from error


def configure(store, enabled):
    """Save a default for every account, including future accounts.

    Call refresh_desktop first. Running or unverified Desktop versions require
    their native Settings UI; the result names those accounts via desktopNeedsUI.
    This changes defaults for new sessions, never an existing connection.
    """
    if type(enabled) is not bool:
        raise RelayError("Remote Control must be enabled or disabled with a Boolean value.")
    with locked(store.root / "remote-access.lock"):
        _apply(store, store.state()["accounts"], enabled)
        def update(state):
            state.update(remoteAccess={"version": SCHEMA_VERSION, "enabled": enabled})
            for account in state['accounts']:
                account.pop('remoteSetupIssue', None)
        store.mutate(update)
    return status(store)


def provision_account(store, account):
    """Apply the saved default after a new Desktop profile is created."""
    account = _account(store, account)
    with locked(store.root / "remote-access.lock"):
        enabled = _policy(store)
        if enabled is not None:
            _apply(store, [account], enabled)
        if account.get('remoteSetupIssue'):
            store.mutate(lambda s: [a.pop('remoteSetupIssue', None) for a in s['accounts'] if a['id'] == account['id']])
    return status(store, account)


def _local_session(value):
    if not isinstance(value, str) or not value.startswith("local_"):
        return False
    try:
        uuid.UUID(value.removeprefix("local_"))
        return True
    except ValueError:
        return False


def record_observation(store, account, *, session_id, pid, enabled, connecting=False, now=None):
    """Accept only a fresh native AX switch reading for the selected local session.

    The caller checks the Remote Control switch in that session's Environment
    card. Pass enabled=None when the switch cannot be verified, clearing an old
    reading. Do not derive enabled from persisted session or bridge metadata.
    """
    account = _account(store, account)
    if enabled is None:
        store.mutate(lambda state: [item.pop("remoteControlObservation", None)
            for item in state["accounts"] if item["id"] == account["id"]])
        return status(store, account, now=now)
    observed = time.time() if now is None else now
    if (type(enabled) is not bool or type(connecting) is not bool or not finite_number(observed) or
            not _local_session(session_id) or session_id != account.get("selectedSessionId") or
            type(pid) is not int or pid != account.get("desktopPid") or not _running(account) or
            account.get("desktopObserved") is not True or not account.get("desktopAccountUuid")):
        raise RelayError("The current session’s Remote Control switch could not be verified. Refresh Claude first.")
    observation = {"version": SCHEMA_VERSION, "sessionId": session_id, "pid": pid,
        "accountUuid": account["desktopAccountUuid"], "enabled": enabled,
        "connecting": connecting, "observedAt": observed}

    def update(state):
        for item in state["accounts"]:
            if item["id"] != account["id"]:
                continue
            if any(item.get(key) != account.get(key) for key in
                   ("selectedSessionId", "desktopPid", "desktopAccountUuid", "desktopObserved")):
                raise RelayError("The current Claude session changed before its Remote Control switch was saved.")
            item["remoteControlObservation"] = observation
    store.mutate(update)
    return status(store, account, now=observed)


def _runtime(account, now):
    result = {"state": "unknown", "handoffBlocked": True}
    observation = account.get("remoteControlObservation")
    if not isinstance(observation, dict):
        return result
    observed = observation.get("observedAt")
    if (observation.get("version") != SCHEMA_VERSION or not finite_number(observed) or
            not finite_number(now) or not 0 <= now - observed <= OBSERVATION_MAX_AGE or
            observation.get("sessionId") != account.get("selectedSessionId") or
            not _local_session(observation.get("sessionId")) or
            observation.get("pid") != account.get("desktopPid") or not _running(account) or
            observation.get("accountUuid") != account.get("desktopAccountUuid") or
            account.get("desktopObserved") is not True or
            type(observation.get("enabled")) is not bool or type(observation.get("connecting")) is not bool):
        return result
    state = "connecting" if observation["connecting"] else "connected" if observation["enabled"] else "off"
    return {"state": state, "handoffBlocked": state != "off", "observedAt": observed}


def _account_status(store, account, enabled, now):
    cli_value, cli_source, desktop_value, issue = None, "default", None, None
    disabled = False
    try:
        settings, _ = _object(_settings_path(account))
        disabled = settings.get("disableRemoteControl") is True
        if type(settings.get("remoteControlAtStartup")) is bool:
            cli_value, cli_source = settings["remoteControlAtStartup"], "user"
        else:
            legacy = (store.default.parent / ".claude.json" if account.get("isDefault") else
                      Path(account["configDir"]) / ".claude.json")
            old, _ = _object(legacy)
            if type(old.get("remoteControlAtStartup")) is bool:
                cli_value, cli_source = old["remoteControlAtStartup"], "legacy"
    except RelayError:
        issue = "invalid-cli-settings"
    desktop_state, desktop_source = "not-configured", "default"
    if account.get("desktopProfileDir"):
        try:
            config, _ = _object(_desktop_path(account))
            desktop_value = _preferences(config).get(DESKTOP_PREFERENCE)
        except RelayError:
            issue = "invalid-desktop-settings"
        desktop_state = ("unsupported-version" if _version(store, account) not in VERIFIED_DESKTOP_VERSIONS
                         else "running" if _running(account) else "saved")
        desktop_source = "desktop" if desktop_value is not None else cli_source
    needs_ui = enabled is not None and bool(account.get("desktopProfileDir")) and (
        desktop_state == "unsupported-version" or issue is not None or desktop_value is not enabled)
    return {"accountId": account["id"], "cliAtStartup": cli_value, "cliSettingSource": cli_source,
        "desktopAtStartup": desktop_value if desktop_value is not None else cli_value,
        "desktopPreferenceSource": desktop_source, "desktopConfigState": desktop_state,
        "desktopNeedsUI": needs_ui, "disabledByUserSettings": disabled,
        "configurationIssue": issue, "eligibility": "native-check-required",
        "runtime": _runtime(account, now)}


def status(store, account=None, *, now=None):
    """Return only preference Booleans and validated runtime state, never raw files."""
    now = time.time() if now is None else now
    enabled = _policy(store)
    if account is not None:
        return _account_status(store, _account(store, account), enabled, now)
    return {"version": SCHEMA_VERSION, "enabled": enabled, "phoneVerified": False,
        "accounts": [_account_status(store, item, enabled, now) for item in store.state()["accounts"]]}


def on_screen_state(account, *, now=None):
    """The Remote Control state of the conversation on screen, from a reading under five seconds old.

    "connected", "connecting" or "off"; "unknown" without a fresh reading.
    """
    return _runtime(account, time.time() if now is None else now)["state"]


def assert_handoff_safe(store, account, *, now=None):
    """Require verified Remote Control off immediately before preparing/committing."""
    account = _account(store, account)
    if account.get("desktopVersion") and not switch_readable(account):
        # The log cannot say which app wrote a line, so it only counts when exactly one running
        # app relies on it, and only for lines written since that app started.
        switchless = [a for a in store.state()["accounts"]
                      if a.get("desktopPid") and a.get("desktopVersion") and not switch_readable(a)]
        sessions = (_logged_remote_sessions(_process_start(account.get("desktopPid")))
                    if len(switchless) == 1 and switchless[0]["id"] == account["id"] else None)
        if sessions is None:
            raise RelayError("Relay couldn’t confirm that no phone is connected through Remote Control. "
                             "Relay kept the source conversation open.", retryable=True)
        if sessions > 0 or _steered_from_phone(account):
            raise RelayError("A phone is connected through Remote Control. Disconnect it in the Claude app, "
                             "then switch again. Relay kept the source conversation open.", retryable=True)
        return
    runtime = _runtime(account, time.time() if now is None else now)
    if runtime["state"] in {"connected", "connecting"}:
        raise RelayError("This conversation has Remote Control on. Turn it off in Claude before moving accounts. Relay kept the source conversation open.", retryable=True)
    if runtime["state"] != "off":
        raise RelayError("Verify this conversation’s Remote Control switch is off in Claude before moving accounts.", retryable=True)
