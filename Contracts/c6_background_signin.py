from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import plistlib
import subprocess
import time
from pathlib import Path

from Contracts import claude
from Contracts.background_probe import PLAN_IDS, PROBE_SECONDS
from Contracts.report import ERROR, Context, ContractResult, outcome
from Contracts.tmux_session import BG_SOCKET, Tmux

ID = "C6"
LABEL = "dev.relay.contracts"
# Earlier versions bootstrapped the agent from here, and launchd loads this folder at every login.
LEGACY_PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
REPO = Path(__file__).resolve().parents[1]
WAIT_SECONDS = PROBE_SECONDS + 60
EXIT_WAIT_SECONDS = 30


def plist_path(root: Path) -> Path:
    """Outside every LaunchAgents folder, so launchd never loads it on its own at login."""
    return Path(root) / "bg" / f"{LABEL}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], text=True, capture_output=True, timeout=30)


def _bootout() -> None:
    try:
        _launchctl("bootout", f"{_domain()}/{LABEL}")
    except Exception:
        pass


def cleanup_agent(root: Path) -> None:
    """Boot out the agent and delete its plist in both places. Safe to run at any time."""
    _bootout()
    for path in (LEGACY_PLIST, plist_path(root)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _running() -> bool:
    try:
        out = _launchctl("print", f"{_domain()}/{LABEL}")
    except Exception:
        return False
    return out.returncode == 0 and "state = running" in out.stdout


def _kill_bg_server() -> None:
    for binary in ("/opt/homebrew/bin/tmux", "tmux"):
        try:
            Tmux(BG_SOCKET, binary=binary).kill_server()
            return
        except Exception:
            continue


def _load(path: Path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {"error": "not an object"}
    except FileNotFoundError:
        return None
    except ValueError as e:
        return {"error": f"unreadable: {type(e).__name__}"}


def _plist(root: Path, bg: Path, binary: str) -> dict:
    home = str(Path.home())
    return {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", "-B", "-m", "Contracts.background_probe", "--root", str(root)],
        "WorkingDirectory": str(REPO),
        "EnvironmentVariables": {"HOME": home,
                                 "PATH": f"/opt/homebrew/bin:{home}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                 claude.BIN_ENV: binary},
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "RunAtLoad": True,
        "KeepAlive": False,
        "StandardOutPath": str(bg / "probe.log"),
        "StandardErrorPath": str(bg / "probe.log"),
    }


def _days_until(stamp) -> float | None:
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        return round((when - datetime.now(timezone.utc)).total_seconds() / 86400, 1)
    except (ValueError, TypeError):
        return None


def _summary(auth: dict, result: dict) -> dict:
    return {"loggedIn": auth.get("loggedIn"), "authMethod": auth.get("authMethod"),
            "loginExpiresAt": auth.get("loginExpiresAt"), "expires_in_days": _days_until(auth.get("loginExpiresAt")),
            "statusError": auth.get("statusError"), "stopped": result.get("stopped"),
            "reason": result.get("reason"), "failure": result.get("failure"),
            "failure_details": result.get("failure_details"), "reply_ok": result.get("reply_ok"),
            "credentials_file": result.get("credentials_file"), "pane": result.get("pane"),
            "error": result.get("error") or auth.get("error")}


def _reset_probe_log(bg: Path) -> None:
    """Empty probe.log, so the tail C6 reports is this run's probe output only."""
    (bg / "probe.log").write_text("")


def run(ctx: Context) -> ContractResult:
    sb = ctx.sandbox
    bg = sb.root / "bg"
    bg.mkdir(parents=True, exist_ok=True)
    plist = plist_path(sb.root)
    binary = ctx.claude_bin or claude.claude_bin()
    observed: dict = {"path_approach": "plist EnvironmentVariables PATH, HOME and RELAY_CLAUDE_BIN; "
                                       "the probe resolves tmux absolutely",
                      "plist": str(plist), "run_claude_version": ctx.claude_version or claude.claude_version(binary),
                      "missing": []}
    cleanup_agent(sb.root)  # first, so a leftover agent can't write into this run's files
    for old in bg.glob("*.json"):
        old.unlink()
    _reset_probe_log(bg)
    try:
        with open(plist, "wb") as f:
            plistlib.dump(_plist(sb.root, bg, binary), f)
        boot = _launchctl("bootstrap", _domain(), str(plist))
        if boot.returncode != 0:
            observed["bootstrap_error"] = f"launchctl bootstrap failed ({boot.returncode}): {boot.stderr.strip()[-300:]}"
        else:
            names = [f"{p}.result.json" for p in PLAN_IDS]
            deadline = time.monotonic() + WAIT_SECONDS
            while time.monotonic() < deadline and not all((bg / n).exists() for n in names):
                time.sleep(1.0)
            observed["missing"] = [n for n in names if not (bg / n).exists()]
            if not observed["missing"]:
                exit_deadline = time.monotonic() + EXIT_WAIT_SECONDS
                while _running() and time.monotonic() < exit_deadline:
                    time.sleep(1.0)
                observed["probe_exited"] = not _running()
    finally:
        _bootout()
        _kill_bg_server()
        try:
            plist.unlink()
        except FileNotFoundError:
            pass
    log = bg / "probe.log"
    if log.exists():
        observed["probe_log"] = log.read_text(errors="replace")[-1500:]
    observed["probe"] = _load(bg / "probe.json") or {}
    for plan_id in PLAN_IDS:
        observed[plan_id] = _summary(_load(bg / f"{plan_id}.auth.json") or {},
                                     _load(bg / f"{plan_id}.result.json") or {})
    status, notes = judge(observed)
    return ContractResult(ID, status, observed, notes)


def judge(observed: dict) -> tuple[str, str]:
    if observed.get("bootstrap_error"):
        return ERROR, observed["bootstrap_error"]
    if observed["missing"]:
        return ERROR, f"probe did not write {observed['missing']} within {WAIT_SECONDS}s"
    errors = []
    probe = observed["probe"]
    if probe.get("error"):
        errors.append(f"probe: {probe['error']}")
    elif probe.get("claudeVersion") != observed["run_claude_version"]:
        errors.append(f"the background ran Claude Code {probe.get('claudeVersion')}, "
                      f"but this run is {observed['run_claude_version']}")
    errors += [f"plan {p}: {observed[p]['error']}" for p in PLAN_IDS if observed[p]["error"]]
    if errors:
        return ERROR, ("probe reported an error: " + "; ".join(errors))[:1000]
    problems = []
    for p in PLAN_IDS:
        s = observed[p]
        if s["loggedIn"] is not True:
            problems.append(f"plan {p}: not signed in from the background ({s['reason'] or 'loggedIn is not true'})")
        elif s["stopped"] is not True:
            failure = f": {s['failure']}" if s["failure"] else ""
            problems.append(f"plan {p}: session did not stop ({s['reason'] or 'no reason recorded'}{failure})")
        elif s["reply_ok"] is not True:
            problems.append(f"plan {p}: reply not BG")
        if not s["loginExpiresAt"]:
            problems.append(f"plan {p}: loginExpiresAt missing")
        if s["credentials_file"] is not False:
            problems.append(f"plan {p}: .credentials.json exists (Keychain not used)")
    return outcome(problems, [])
