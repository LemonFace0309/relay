"""Own one terminal CLI at a time and resume only a verified durable session."""
from __future__ import annotations
from contextlib import ExitStack
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import shlex
import signal
import subprocess
import sys
import termios
import time
import tty
import uuid

from arguments import LaunchArguments, merge_settings
from hooks import EVENTS
from storage import (Store, RelayError, account_environment, atomic_json, choose_account,
                     AUTH_ENV, find_claude, identifier, live_session, locked, read_json, remaining)


def notice(message):
    os.write(sys.stdout.fileno(), ("\r\n\033[2mRelay · " + message + "\033[0m\r\n").encode())


def transcript_ready(store, run):
    value = run.get("transcriptPath")
    session_id = run.get("sessionId")
    if not value or not session_id or not run.get("promptId"):
        return False
    path = Path(value).expanduser().resolve()
    try:
        path.relative_to((store.default / "projects").resolve())
        if path.name != session_id + ".jsonl" or path.stat().st_size == 0:
            return False
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 8 * 1024 * 1024))
            lines = stream.read().splitlines()
        for line in reversed(lines):
            try:
                data = json.loads(line)
                if data.get("sessionId") == session_id and data.get("type") == "user":
                    message = data.get("message", {})
                    content = message.get("content", "") if isinstance(message, dict) else message
                    texts = [content] if isinstance(content, str) else [p.get("text", "") for p in content
                        if isinstance(p, dict) and p.get("type") == "text"] if isinstance(content, list) else []
                    # Tool results also use type=user; they do not replace the human prompt.
                    if texts and not data.get("isMeta"):
                        return data.get("promptId") == run["promptId"]
            except (ValueError, AttributeError):
                continue
    except (OSError, ValueError):
        return False
    return False


def latest_session(store, cwd):
    history = store.default / "history.jsonl"
    if history.exists():
        with history.open("rb") as stream:
            stream.seek(max(0, history.stat().st_size - 2 * 1024 * 1024))
            for line in reversed(stream.read().splitlines()):
                try:
                    row = json.loads(line)
                    if str(Path(row.get("project", "")).resolve()) == str(cwd):
                        return str(uuid.UUID(row["sessionId"]))
                except (ValueError, KeyError, TypeError):
                    continue
    raise RelayError("No saved conversation was found here. Start a new Relay session or use --resume with its UUID.")


def configured_settings(account, cwd, extra):
    result = {}
    # Collect the status line Claude would have selected, including ancestor project settings.
    sources = [Path(account["configDir"]) / "settings.json"]
    for parent in list(cwd.parents)[::-1] + [cwd]:
        sources.extend([parent / ".claude/settings.json", parent / ".claude/settings.local.json"])
    for path in sources:
        if path.exists():
            value = read_json(path, {})
            if isinstance(value, dict):
                result = merge_settings(result, value)
    managed = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    if managed.exists():
        result = merge_settings(result, read_json(managed, {}))
    return merge_settings(result, extra)


def verify_subscription_settings(settings):
    environment = settings.get("env", {})
    if isinstance(environment, dict) and any(k in AUTH_ENV and v not in (None, "") for k, v in environment.items()):
        raise RelayError("This project or its settings select an API credential or a different provider. Use the original claude command for that project; Relay routes subscription logins only.")
    if settings.get("apiKeyHelper") or settings.get("forceLoginMethod") in {"console", "gateway"}:
        raise RelayError("This configuration selects API billing or an organization gateway. Use claude for this configuration.")


def overlay(store, account, run_id, generation, cwd, launch):
    directory = store.events / run_id
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = Path(__file__).resolve().with_name("relay.py")
    command = shlex.join([sys.executable, str(entry)])
    effective = configured_settings(account, cwd, launch.settings)
    verify_subscription_settings(effective)
    if effective.get("disableAllHooks"):
        raise RelayError("Hooks are disabled in this project. Enable them before using automatic handoff.")
    chain = directory / (generation + "-statusline.json")
    previous = effective.get("statusLine", {})
    atomic_json(chain, previous if isinstance(previous, dict) else {})
    added = {"hooks": {event: [{"hooks": [{"type": "command", "command": command + " hook",
                        "timeout": 5}]}] for event in EVENTS},
             "statusLine": {"type": "command", "command": command + " statusline",
                            "padding": previous.get("padding", 0) if isinstance(previous, dict) else 0}}
    # Only explicit CLI settings are copied. Claude still resolves all ordinary settings itself.
    combined = merge_settings(launch.settings, added)
    combined["statusLine"] = added["statusLine"]
    path = directory / (generation + "-settings.json")
    atomic_json(path, combined)
    env = account_environment(account)
    env.update(RELAY_HOME=str(store.root), RELAY_DEFAULT_CONFIG=str(store.default),
               RELAY_ACCOUNT_ID=account["id"], RELAY_RUN_ID=run_id,
               RELAY_GENERATION=generation, RELAY_CHAIN_FILE=str(chain),
               RELAY_ACCOUNT_IDENTITY=account.get("identity") or "")
    # Explicit test executable is forwarded only to our hook, never used as an auth secret.
    if os.environ.get("RELAY_CLAUDE_BIN"):
        env["RELAY_CLAUDE_BIN"] = os.environ["RELAY_CLAUDE_BIN"]
    return path, env


class TurnState:
    def __init__(self):
        self.tools = set()
        self.agents = set()
        self.background = False
        self.failure = None
        self.completion = None

    def apply(self, event, run, tried):
        name = event.get("event")
        if name == "SessionStart" and not event.get("agentId"):
            for key in ("sessionId", "transcriptPath", "cwd", "permissionMode", "model"):
                if event.get(key):
                    run[key] = event[key]
            run["phase"] = "ready"
        # Child hook events are useful for the barrier, but must never drive the main session.
        if name == "SubagentStart":
            if event.get("agentId"):
                self.agents.add(event["agentId"])
            return
        if name == "SubagentStop":
            self.agents.discard(event.get("agentId"))
            return
        if event.get("agentId") or (event.get("sessionId") and event["sessionId"] != run.get("sessionId")):
            return
        for key in ("cwd", "permissionMode", "effort"):
            if event.get(key):
                run[key] = event[key]
        if name == "UserPromptSubmit":
            run["phase"] = "working"
            run["lastPromptAt"] = event["at"]
            run["promptId"] = event.get("promptId")
            self.completion = None
            if event.get("permissionMode"):
                run["permissionMode"] = event["permissionMode"]
        elif name == "PreToolUse" and event.get("toolId"):
            self.tools.add(event["toolId"])
        elif name in {"PostToolUse", "PostToolUseFailure"}:
            self.tools.discard(event.get("toolId"))
        elif name == "Stop":
            run["phase"] = "ready"
            tried.clear()
            self.failure = None
            self.completion = event
        elif name == "StopFailure":
            run["phase"] = "limited" if event.get("error") == "rate_limit" else "needsAttention"
            self.failure = event if event.get("error") == "rate_limit" else None
            if event.get("error") != "rate_limit":
                run["message"] = "Claude stopped. Check the terminal before continuing."
        elif name == "PostModelSwitch" and event.get("toModel"):
            run["model"] = event["toModel"]
        if event.get("background"):
            self.background = True
        if "backgroundCount" in event:
            self.background = event["backgroundCount"] > 0

    @property
    def can_restart(self):
        return not self.tools and not self.agents and not self.background


class Supervisor:
    def __init__(self, store, cwd, args, account_id=None):
        self.store = store
        self.cwd = Path(cwd).expanduser().resolve()
        if not self.cwd.is_dir():
            raise RelayError("The project folder no longer exists.")
        self.launch = LaunchArguments(args)
        if self.launch.continue_latest:
            self.launch.session_id = latest_session(store, self.cwd)
            self.launch.initial = [v for v in self.launch.initial if v not in {"-c", "--continue"}]
            self.launch.initial[0:0] = ["--resume", self.launch.session_id]
        self.account_id = account_id
        self.run_id = uuid.uuid4().hex
        self.run = {"id": self.run_id, "pid": os.getpid(), "cwd": str(self.cwd),
            "sessionId": self.launch.session_id, "phase": "starting", "startedAt": time.time(),
            "updatedAt": time.time(), "switchCount": 0}
        self.tried = set()
        self.stop_signal = None
        self.child = None
        self.master = None
        self.session_locks = None
        self.locked_sessions = set()

    def publish(self):
        self.run["updatedAt"] = time.time()
        atomic_json(self.store.runs / (self.run_id + ".json"), self.run)

    def resized(self, *_):
        if self.master is not None and os.isatty(sys.stdin.fileno()):
            try:
                size = fcntl.ioctl(sys.stdin.fileno(), termios.TIOCGWINSZ, b"\0" * 8)
                fcntl.ioctl(self.master, termios.TIOCSWINSZ, size)
            except OSError:
                pass

    def stopping(self, signum, _):
        self.stop_signal = signum
        if self.child:
            try:
                os.kill(self.child, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def read_events(self, path, offset, turn):
        try:
            with path.open("rb") as stream:
                stream.seek(offset)
                data = stream.read(1024 * 1024)
                complete = data.rfind(b"\n")
                if complete < 0:
                    return offset
                for line in data[:complete].splitlines():
                    try:
                        event = json.loads(line)
                        if event.get("generation") == self.run.get("generation"):
                            if event.get("event") == "SessionStart" and not event.get("agentId") and event.get("sessionId"):
                                session_id = str(uuid.UUID(event["sessionId"]))
                                if session_id not in self.locked_sessions and self.session_locks is not None:
                                    if live_session(self.store, session_id, self.child):
                                        raise RelayError("The newly selected conversation is already running elsewhere.")
                                    self.session_locks.enter_context(locked(self.store.root / "locks" / (session_id + ".lock"), blocking=False))
                                    self.locked_sessions.add(session_id)
                            turn.apply(event, self.run, self.tried)
                    except (ValueError, TypeError, AttributeError):
                        continue
                return offset + complete + 1
        except FileNotFoundError:
            return offset

    def switch_candidate(self, account, turn):
        available = remaining(self.store.usages().get(account["id"], {}), time.time())
        trigger = turn.failure or (turn.completion if available is not None and available <= 0 else None)
        if not trigger or time.time() - trigger["at"] < 0.4:
            return None
        # Consume exactly one failure event, even if no candidate is currently available.
        turn.failure = None
        turn.completion = None
        self.run["resumeFailedTurn"] = trigger["event"] == "StopFailure"
        self.store.mark_limited(account["id"])
        state = self.store.state()
        if not state.get("automaticSwitching", True):
            self.run["message"] = "Automatic switching is off."
            return None
        if not turn.can_restart:
            self.run["message"] = "Background work is still active. Finish or stop it before changing accounts."
            notice(self.run["message"])
            return None
        if not transcript_ready(self.store, self.run):
            self.run["message"] = "The conversation has not been saved yet. Relay left this session open."
            notice(self.run["message"])
            return None
        self.tried.add(account["id"])
        # A login may have changed outside Relay. Refresh identity before routing to it.
        self.store.refresh_auth()
        state = self.store.state()
        target = choose_account(state, self.store.usages(), self.tried, time.time())
        if not target:
            self.run["message"] = "No other account is available. This conversation is still open."
            notice(self.run["message"])
            return None
        self.run["phase"] = "switching"
        self.run["message"] = "Resuming with " + target["label"]
        self.publish()
        return target

    def drive(self, account, args):
        generation = uuid.uuid4().hex
        self.run.update(accountId=account["id"], generation=generation, phase="starting")
        self.run.pop("message", None)
        settings, env = overlay(self.store, account, self.run_id, generation, self.cwd, self.launch)
        command = [find_claude(), "--settings", str(settings)]
        if not account.get("isDefault") and "--strict-mcp-config" not in args:
            # Fetch portable server definitions anew; never rewrite a live account's .claude.json.
            global_config = read_json(self.store.default.parent / ".claude.json", {})
            definitions = global_config.get("mcpServers", {})
            if isinstance(definitions, dict) and definitions:
                shared_mcp = self.store.events / self.run_id / (generation + "-mcp.json")
                atomic_json(shared_mcp, {"mcpServers": definitions})
                command.extend(["--mcp-config", str(shared_mcp)])
        command += args
        event_file = self.store.events / self.run_id / (generation + ".jsonl")
        offset = 0
        turn = TurnState()
        pid, master = pty.fork()
        if pid == 0:
            try:
                os.chdir(str(self.cwd))
                os.execvpe(command[0], command, env)
            except Exception:
                os.write(2, b"Relay could not start Claude Code.\n")
                os._exit(127)
        self.child, self.master = pid, master
        self.run["childPid"] = pid
        self.resized()
        self.publish()
        next_account = None
        stop_started = None
        exit_status = None
        exited_at = None
        last_publish = 0
        stdin_open = True
        output_open = True
        try:
            while True:
                offset = self.read_events(event_file, offset, turn)
                if not next_account and exit_status is None and not self.stop_signal:
                    pending_prompt = self.run.get("promptId")
                    next_account = self.switch_candidate(account, turn)
                    if next_account:
                        # Auth checks can yield time for remote prompts or new tool activity.
                        offset = self.read_events(event_file, offset, turn)
                        if (not turn.can_restart or self.run.get("promptId") != pending_prompt or
                                self.run.get("phase") != "switching" or not transcript_ready(self.store, self.run)):
                            next_account = None
                            self.run["message"] = "Claude started more work. Relay left this session open."
                            self.publish()
                            continue
                        notice("%s reached its limit. Resuming the same conversation with %s…" % (account["label"], next_account["label"]))
                        try:
                            os.killpg(pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        stop_started = time.monotonic()
                # Keep input in the terminal's buffer throughout handoff. Startup may ask for trust.
                input_ready = stdin_open and not next_account
                readers = ([master] if output_open else []) + ([sys.stdin.fileno()] if input_ready else [])
                ready, _, _ = select.select(readers, [], [], 0.08)
                for fd in ready:
                    if fd == master:
                        try:
                            data = os.read(master, 65536)
                        except OSError as error:
                            if error.errno == errno.EIO:
                                data = b""
                            else:
                                raise
                        if data:
                            view = memoryview(data)
                            while view:
                                view = view[os.write(sys.stdout.fileno(), view):]
                        else:
                            output_open = False
                    else:
                        data = os.read(fd, 65536)
                        if not data:
                            stdin_open = False
                            if not next_account:
                                self.stopping(signal.SIGHUP, None)
                        elif not next_account:
                            try:
                                view = memoryview(data)
                                while view:
                                    view = view[os.write(master, view):]
                            except OSError as error:
                                if error.errno != errno.EIO:
                                    raise
                if exit_status is None:
                    waited, status = os.waitpid(pid, os.WNOHANG)
                    if waited:
                        exit_status = os.waitstatus_to_exitcode(status)
                        exited_at = time.monotonic()
                if exit_status is not None and (not output_open or time.monotonic() - exited_at > 0.3):
                    break
                if next_account and stop_started and time.monotonic() - stop_started > 6:
                    # Never start the destination while the source is still alive.
                    next_account = None
                    stop_started = None
                    self.run.update(phase="needsAttention", message="Claude hasn’t finished closing. Relay will not start a second writer.")
                    notice(self.run["message"])
                if self.stop_signal:
                    if stop_started is None:
                        stop_started = time.monotonic()
                    elif time.monotonic() - stop_started > 3 and exit_status is None:
                        try:
                            os.killpg(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                if time.monotonic() - last_publish > 0.75:
                    self.publish()
                    last_publish = time.monotonic()
        finally:
            self.child, self.master = None, None
            os.close(master)
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            if exit_status is None:
                try:
                    os.killpg(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    waited, _ = os.waitpid(pid, os.WNOHANG)
                    if waited:
                        break
                    time.sleep(0.05)
                else:
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    os.waitpid(pid, 0)
        if self.stop_signal:
            return None, 128 + self.stop_signal
        if next_account:
            self.read_events(event_file, offset, turn)
            if not transcript_ready(self.store, self.run) or live_session(self.store, self.run["sessionId"], pid):
                raise RelayError("Claude closed, but its saved conversation could not be verified. Resume it manually; no second session was started.")
            return next_account, 0
        return None, (128 - exit_status) if exit_status is not None and exit_status < 0 else (exit_status or 0)

    def run_session(self):
        if not os.isatty(sys.stdin.fileno()) or not os.isatty(sys.stdout.fileno()):
            raise RelayError("Open Relay in an interactive terminal. Use claude -p for non-interactive work.")
        self.store.refresh_auth()
        state = self.store.state()
        account = self.store.account(self.account_id) if self.account_id else choose_account(state, self.store.usages(), set(), time.time())
        if account and not account.get("loggedIn"):
            account = None
        if not account:
            raise RelayError("No account is ready. Sign in or wait for a usage window to reset in the Relay menu.")
        if self.launch.is_resume and live_session(self.store, self.launch.session_id):
            raise RelayError("This conversation is already running in Claude Code. Close that session before resuming it here.")
        lock_path = self.store.root / "locks" / (self.launch.session_id + ".lock")
        old_terminal = termios.tcgetattr(sys.stdin.fileno())
        previous_signals = {s: signal.getsignal(s) for s in (signal.SIGWINCH, signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
        with ExitStack() as session_locks:
            session_locks.enter_context(locked(lock_path, blocking=False))
            self.session_locks = session_locks
            self.locked_sessions.add(self.launch.session_id)
            try:
                signal.signal(signal.SIGWINCH, self.resized)
                for signum in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                    signal.signal(signum, self.stopping)
                tty.setraw(sys.stdin.fileno())
                args = self.launch.initial
                while True:
                    target, exit_code = self.drive(account, args)
                    if not target:
                        return exit_code
                    self.run["switchCount"] += 1
                    self.run.pop("lastPromptAt", None)
                    self.cwd = Path(self.run["cwd"]).resolve()
                    args = self.launch.resumed(self.run["sessionId"], self.run.get("permissionMode"),
                        model=self.run.get("model"), effort=self.run.get("effort"),
                        continue_turn=self.run.get("resumeFailedTurn", True))
                    account = target
            finally:
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_terminal)
                for signum, handler in previous_signals.items():
                    signal.signal(signum, handler)
                self.run["phase"] = "closed"
                self.publish()
