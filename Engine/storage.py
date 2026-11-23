"""Private local metadata. Claude Code alone owns credentials and refresh tokens."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid


class RelayError(Exception):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise RelayError("Invalid local identifier.")
    return value


def read_json(path: Path, default=None):
    try:
        with path.open() as stream:
            return json.load(stream)
    except FileNotFoundError:
        return default
    except (ValueError, OSError) as error:
        raise RelayError("Couldn’t read %s. The file was kept intact." % path.name) from error


def atomic_json(path: Path, value, before_replace=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def locked(path: Path, blocking=True):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError as error:
            raise RelayError("This conversation is already open in Relay.") from error
        yield fd
    finally:
        os.close(fd)


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def live_window(window, now):
    if not isinstance(window, dict) or not finite_number(window.get("used_percentage")):
        return None
    reset = window.get("resets_at")
    if finite_number(reset) and reset <= now:
        return None
    return window


USAGE_CARRY_SECONDS = 900


def _carried_window(previous, name, now):
    """Keep an omitted window briefly, never longer than 15 minutes after it was last seen.

    The carried copy keeps its own observedAt, so frequent readings of the other
    window cannot make an old limit look current. Files from before observedAt
    existed age from the time they were written.
    """
    window = live_window(previous.get(name), now) if isinstance(previous, dict) else None
    if not window:
        return None
    observed = window.get("observedAt", previous.get("updatedAt"))
    if not finite_number(observed) or not 0 <= now - observed <= USAGE_CARRY_SECONDS:
        return None
    return dict(window, observedAt=observed)


USAGE_DIALOG_KEEP_SECONDS = 8 * 86400


def _dialog_windows(previous, now):
    """The last Usage dialog's windows that haven't reset, kept for the panel only.

    Routing never reads these: a weekly 100% kept for days once hid an early reset.
    """
    dialog = previous.get("dialog") if isinstance(previous, dict) else None
    kept = {}
    for name in ("five_hour", "seven_day"):
        window = live_window(dialog.get(name), now) if isinstance(dialog, dict) else None
        observed = window.get("observedAt") if window else None
        # A 5-hour window with no reset time ("Starts with your first message") says nothing after five hours.
        limit = 5 * 3600 if name == "five_hour" and not finite_number(window and window.get("resets_at")) \
            else USAGE_DIALOG_KEEP_SECONDS
        if window and finite_number(observed) and 0 <= now - observed <= limit:
            kept[name] = window
    return kept


def remaining(usage, now):
    windows = [live_window(usage.get(key), now) for key in ("five_hour", "seven_day")]
    known = [100 - min(100, max(0, window["used_percentage"])) for window in windows if window]
    return min(known) if known else None


def eligible(account, usage, now):
    if not account.get("loggedIn") or account.get("duplicateOf") or account.get("authError"):
        return False
    if account.get("blockedUntil", 0) > now:
        return False
    available = remaining(usage, now)
    return available is None or available > 0


def choose_account(state, usage, tried, now):
    candidates = [a for a in state.get("accounts", []) if a["id"] not in tried
                  and eligible(a, usage.get(a["id"], {}), now)]
    preferred = state.get("preferredAccountId")
    # Stay on the preferred account; no unnecessary shuffling as percentages change.
    return next((a for a in candidates if a["id"] == preferred), candidates[0] if candidates else None)


AUTH_ENV = {
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
    "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR", "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CONFIG_DIR",
    "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_CONFIG_DIR",
    "CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SIMPLE", "SKIP_PROMPT_HISTORY",
    "CLAUDE_CODE_SKIP_PROMPT_HISTORY",
}


def account_environment(account):
    env = {k: v for k, v in os.environ.items() if k not in AUTH_ENV and not k.startswith("RELAY_")}
    # The default profile must use the exact original default Keychain namespace.
    if not account.get("isDefault"):
        env["CLAUDE_CONFIG_DIR"] = account["configDir"]
    return env


def find_claude():
    explicit = os.environ.get("RELAY_CLAUDE_BIN")
    paths = ([explicit] if explicit else []) + [str(Path.home() / ".local/bin/claude"),
            "/opt/homebrew/bin/claude", "/usr/local/bin/claude", shutil.which("claude")]
    for path in paths:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return str(Path(path).resolve())
    raise RelayError("Install Claude Code first, then choose Refresh in Relay.")


class Store:
    shared_directories = ("projects", "file-history", "tasks", "todos", "plans", "skills", "agents",
                          "rules", "commands", "plugins", "hooks", "output-styles", "shell-snapshots",
                          "agent-memory", "agent-memory-local")
    shared_files = ("history.jsonl", "CLAUDE.md", "settings.json", "keybindings.json", "mcp.json")

    def __init__(self, root=None, default=None):
        self.root = Path(root or os.environ.get("RELAY_HOME") or
                         Path.home() / "Library/Application Support/Claude Relay").expanduser().resolve()
        self.default = Path(default or os.environ.get("RELAY_DEFAULT_CONFIG") or
                            Path.home() / ".claude").expanduser().resolve()
        self.profiles = self.root / "profiles"
        self.usage = self.root / "usage"
        self.runs = self.root / "runs"
        self.events = self.root / "events"
        self.state_path = self.root / "state.json"
        self.state_lock = self.root / "state.lock"

    def initialize(self):
        for path in (self.root, self.profiles, self.usage, self.runs, self.events, self.root / "locks"):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(path, 0o700)
        with locked(self.state_lock):
            if not self.state_path.exists():
                atomic_json(self.state_path, {"version": 1, "accounts": [],
                    "automaticSwitching": True, "preferredAccountId": None})
        return self.state()

    def state(self):
        state = read_json(self.state_path)
        if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("accounts"), list):
            raise RelayError("Relay’s account file is missing or unsupported. It has not been overwritten.")
        return state

    def mutate(self, update):
        with locked(self.state_lock):
            state = self.state()
            result = update(state)
            atomic_json(self.state_path, state)
            return result

    def account(self, account_id):
        return next((a for a in self.state()["accounts"] if a["id"] == account_id), None)

    def prepare_profile(self, account_id):
        path = self.profiles / identifier(account_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Check every destination before creating links. Never merge someone else's directory.
        for name in self.shared_directories + self.shared_files:
            link = path / name
            target = self.default / name
            if os.path.lexists(link):
                if not link.is_symlink() or link.resolve() != target.resolve():
                    raise RelayError("The new profile already contains %s. No files were replaced." % name)
        self.default.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in self.shared_directories + self.shared_files:
            target = self.default / name
            if name in self.shared_directories:
                target.mkdir(mode=0o700, exist_ok=True)
            elif name == "history.jsonl" and not target.exists():
                target.touch(mode=0o600)
            link = path / name
            if not os.path.lexists(link):
                link.symlink_to(target, target_is_directory=name in self.shared_directories)
        config = path / ".claude.json"
        if not config.exists():
            # Bootstrap only portable settings. Account caches and identity never cross profiles.
            source = read_json(self.default.parent / ".claude.json", {})
            portable = {k: source[k] for k in ("projects", "theme", "editorMode") if k in source}
            portable["hasCompletedOnboarding"] = True
            atomic_json(config, portable)
        return path

    def portable_conflicts(self, path):
        conflicts = []
        for name in self.shared_directories + self.shared_files:
            link, target = Path(path) / name, self.default / name
            if os.path.lexists(link) and (not link.is_symlink() or link.resolve() != target.resolve()):
                conflicts.append(name)
            elif name in self.shared_directories and target.exists() and not target.is_dir():
                conflicts.append(name)
        return conflicts

    def probe_auth(self, account):
        result = subprocess.run([find_claude(), "auth", "status", "--json"],
            env=account_environment(account), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=20, cwd=str(self.root))
        try:
            data = json.loads(result.stdout)
        except ValueError as error:
            raise RelayError("Claude Code couldn’t report this account’s sign-in. Try signing in again.") from error
        if not isinstance(data, dict):
            raise RelayError("Unexpected sign-in response from Claude Code.")
        # Explicit whitelist: never persist the complete auth output.
        signed_in = data.get("loggedIn") is True and data.get("authMethod") == "claude.ai"
        identity = (str(data.get("email") or "").lower() + ":" + str(data.get("orgId") or ""))
        plan = data.get("planTier")
        return {"loggedIn": signed_in, "email": data.get("email") if signed_in else None,
                "subscriptionType": data.get("subscriptionType") if signed_in else None,
                "plan": str(plan) if signed_in and isinstance(plan, (str, int, float)) else None,
                "identity": hashlib.sha256(identity.encode()).hexdigest() if signed_in else None,
                "authCheckedAt": time.time(), "authError": None if signed_in else "Sign in to a Claude subscription"}

    def refresh_auth(self, only=None):
        accounts = self.state()["accounts"]
        results = {}
        for account in accounts:
            if only is None or account["id"] == only:
                try:
                    results[account["id"]] = self.probe_auth(account)
                except (subprocess.TimeoutExpired, OSError, RelayError):
                    results[account["id"]] = {"loggedIn": False, "authError": "Sign-in check failed. Try Refresh.",
                                              "authCheckedAt": time.time()}
        def update(state):
            for account in state["accounts"]:
                result = results.get(account["id"])
                if result:
                    old_identity = account.get("identity")
                    if old_identity and old_identity != result.get("identity"):
                        (self.usage / (account["id"] + ".json")).unlink(missing_ok=True)
                        account.pop("blockedUntil", None)
                    account.update(result)
                account.pop("duplicateOf", None)
            seen = {}
            for account in state["accounts"]:
                identity = account.get("identity")
                if identity and account.get("loggedIn"):
                    if identity in seen:
                        account["duplicateOf"] = seen[identity]
                    else:
                        seen[identity] = account["id"]
        self.mutate(update)
        return self.state()

    def import_default(self):
        account_id = "default"
        if not self.account(account_id):
            account = {"id": account_id, "label": "Personal", "configDir": str(self.default),
                       "isDefault": True, "loggedIn": False, "createdAt": time.time()}
            def add(state):
                if not any(a["id"] == account_id for a in state["accounts"]):
                    state["accounts"].insert(0, account)
                    state["preferredAccountId"] = account_id
            self.mutate(add)
        self.refresh_auth(account_id)
        return self.account(account_id)

    def add_account(self, label="Account 2"):
        account_id = uuid.uuid4().hex[:12]
        path = self.prepare_profile(account_id)
        account = {"id": account_id, "label": label.strip()[:40] or "Account", "configDir": str(path),
                   "isDefault": False, "loggedIn": False, "createdAt": time.time()}
        self.mutate(lambda state: state["accounts"].append(account))
        return account

    def remove_account(self, account_id):
        for path in self.runs.glob("*.json"):
            run = read_json(path, {})
            if run.get("accountId") == account_id and process_alive(run.get("pid")):
                raise RelayError("Close this account’s Relay terminal sessions before removing it.")
        def remove(state):
            state["accounts"] = [a for a in state["accounts"] if a["id"] != account_id]
            if state.get("preferredAccountId") == account_id:
                state["preferredAccountId"] = state["accounts"][0]["id"] if state["accounts"] else None
        self.mutate(remove)
        # Keep Claude-managed login and durable files intact. Removing is reversible.

    def usages(self):
        values = {}
        for account in self.state()["accounts"]:
            try:
                values[account["id"]] = read_json(self.usage / (account["id"] + ".json"), {})
            except RelayError:
                values[account["id"]] = {}
        return values

    def write_usage(self, account, data):
        limits = data.get("rate_limits")
        if not isinstance(limits, dict):
            return
        now = time.time()
        snapshot = {"accountId": account["id"], "updatedAt": now, "source": "Claude Code"}
        for name in ("five_hour", "seven_day"):
            window = limits.get(name)
            if isinstance(window, dict) and finite_number(window.get("used_percentage")):
                cleaned = {"used_percentage": min(100, max(0, window["used_percentage"])), "observedAt": now}
                if finite_number(window.get("resets_at")):
                    cleaned["resets_at"] = window["resets_at"]
                snapshot[name] = cleaned
        read = {name for name in ("five_hour", "seven_day") if name in snapshot}
        listed = data.get("listed")
        # Claude's Usage dialog names every window it lists and shows each one; its button shows one.
        full = isinstance(listed, list) and bool(read) and set(listed) == read
        if not read:
            # A real empty rate_limits object means the previous windows have reset.
            snapshot["windowsUnknown"] = True
        path = self.usage / (account["id"] + ".json")
        with locked(self.usage / (account["id"] + ".lock")):
            if not snapshot.get("windowsUnknown"):
                # Claude's Usage control reports one window at a time. A reading
                # that omits a window keeps the last one that is still in force.
                try:
                    previous = read_json(path, {})
                except RelayError:
                    previous = {}
                for name in ("five_hour", "seven_day"):
                    # A full dialog read lists every window there is; one it leaves out isn't carried.
                    carried = None if name in snapshot or full else _carried_window(previous, name, now)
                    if carried:
                        snapshot[name] = carried
                if full:
                    snapshot["listed"] = sorted(read)
                    snapshot["dialog"] = {name: dict(snapshot[name]) for name in sorted(read)}
                else:
                    kept = _dialog_windows(previous, now)
                    if kept:
                        snapshot["dialog"] = kept
                    # Claude showing a window the dialog didn't list means the list is out of date.
                    earlier = previous.get("listed") if isinstance(previous, dict) else None
                    if isinstance(earlier, list) and read <= set(earlier):
                        snapshot["listed"] = earlier
            atomic_json(path, snapshot)

    def mark_limited(self, account_id):
        now = time.time()
        usage = self.usages().get(account_id, {})
        resets = [w["resets_at"] for key in ("five_hour", "seven_day")
                  for w in [live_window(usage.get(key), now)]
                  if w and w.get("used_percentage", 0) >= 100 and finite_number(w.get("resets_at"))]
        # Both windows must recover; choose the latest exhausted window's reset.
        until = max(resets) if resets else now + 60
        self.mutate(lambda state: [a.update(blockedUntil=until) for a in state["accounts"] if a["id"] == account_id])

    def snapshot(self):
        state = self.state()
        runs = []
        for path in self.runs.glob("*.json"):
            try:
                run = read_json(path, {})
                if not process_alive(run.get("pid")) and run.get("phase") != "closed":
                    run["phase"] = "closed"
                runs.append(run)
            except RelayError:
                continue
        runs.sort(key=lambda r: r.get("updatedAt", 0), reverse=True)
        return dict(state, usage=self.usages(), runs=runs[:20], root=str(self.root),
                    claudeInstalled=bool_safe_claude(), now=time.time())


def bool_safe_claude():
    try:
        find_claude()
        return True
    except RelayError:
        return False


def process_alive(pid):
    if not isinstance(pid, int) or pid < 2:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def live_session(store, session_id, exclude_pid=None):
    directories = {store.default} | {Path(a["configDir"]) for a in store.state()["accounts"]}
    for directory in directories:
        for path in (directory / "sessions").glob("*.json"):
            try:
                record = read_json(path, {})
                pid = record.get("pid")
                if record.get("sessionId") != session_id or pid == exclude_pid or not process_alive(pid):
                    continue
                command = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "comm="],
                    capture_output=True, text=True, timeout=2).stdout.lower()
                if "claude" in command:
                    return True
            except (RelayError, OSError, subprocess.TimeoutExpired):
                continue
    return False
