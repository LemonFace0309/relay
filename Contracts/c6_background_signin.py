from __future__ import annotations

import json
import os
import plistlib
import subprocess
import time
from pathlib import Path

from Contracts.report import Context, ContractResult
from Contracts.tmux_session import BG_SOCKET, Tmux

ID = "C6"
LABEL = "dev.relay.contracts"
PLIST = Path.home() / "Library/LaunchAgents/dev.relay.contracts.plist"
REPO = Path(__file__).resolve().parents[1]
WAIT_SECONDS = 300
EXIT_WAIT_SECONDS = 30
PLAN_IDS = ("a", "b")


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], text=True, capture_output=True, timeout=30)


def _bootout() -> None:
    try:
        _launchctl("bootout", f"{_domain()}/{LABEL}")
    except Exception:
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


def _with_errors(ctx: Context, observed: dict) -> dict:
    log = ctx.sandbox.events / "recorder-errors.log"
    if log.exists():
        observed["recorder_errors"] = log.read_text(errors="replace")[-1500:]
    return observed


def _plist(root: Path, bg: Path) -> dict:
    home = str(Path.home())
    return {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", "-B", "-m", "Contracts.background_probe", "--root", str(root)],
        "WorkingDirectory": str(REPO),
        "EnvironmentVariables": {"HOME": home,
                                 "PATH": f"/opt/homebrew/bin:{home}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "RunAtLoad": True,
        "KeepAlive": False,
        "StandardOutPath": str(bg / "probe.log"),
        "StandardErrorPath": str(bg / "probe.log"),
    }


def _summary(auth: dict, result: dict) -> dict:
    return {"loggedIn": auth.get("loggedIn"), "authMethod": auth.get("authMethod"),
            "loginExpiresAt": auth.get("loginExpiresAt"), "stopped": result.get("stopped"),
            "reply_ok": result.get("reply_ok"), "credentials_file": result.get("credentials_file"),
            "error": result.get("error") or auth.get("error")}


def run(ctx: Context) -> ContractResult:
    sb = ctx.sandbox
    bg = sb.root / "bg"
    bg.mkdir(parents=True, exist_ok=True)
    observed: dict = {"path_approach": "plist EnvironmentVariables PATH+HOME, and probe resolves tmux absolutely"}
    for old in bg.glob("*.json"):
        old.unlink()
    _bootout()
    try:
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        with open(PLIST, "wb") as f:
            plistlib.dump(_plist(sb.root, bg), f)
        boot = _launchctl("bootstrap", _domain(), str(PLIST))
        if boot.returncode != 0:
            return ContractResult(ID, "ERROR", _with_errors(ctx, observed),
                                  f"launchctl bootstrap failed ({boot.returncode}): {boot.stderr.strip()[-300:]}")
        names = [f"{p}.result.json" for p in PLAN_IDS]
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and not all((bg / n).exists() for n in names):
            time.sleep(1.0)
        missing = [n for n in names if not (bg / n).exists()]
        log = bg / "probe.log"
        if log.exists():
            observed["probe_log"] = log.read_text(errors="replace")[-1500:]
        if missing:
            return ContractResult(ID, "ERROR", _with_errors(ctx, observed),
                                  f"probe did not write {missing} within {WAIT_SECONDS}s")
        exit_deadline = time.monotonic() + EXIT_WAIT_SECONDS
        while _running() and time.monotonic() < exit_deadline:
            time.sleep(1.0)
        observed["probe_exited"] = not _running()
    finally:
        _bootout()
        _kill_bg_server()
        try:
            PLIST.unlink()
        except FileNotFoundError:
            pass

    problems = []
    errored = False
    for plan_id in PLAN_IDS:
        auth = _load(bg / f"{plan_id}.auth.json") or {}
        result = _load(bg / f"{plan_id}.result.json") or {}
        observed[plan_id] = _summary(auth, result)
        if result.get("error") or auth.get("error"):
            errored = True
            continue
        s = observed[plan_id]
        if s["loggedIn"] is not True:
            problems.append(f"plan {plan_id}: loggedIn is not true")
        if not s["loginExpiresAt"]:
            problems.append(f"plan {plan_id}: loginExpiresAt missing")
        if s["stopped"] is not True:
            problems.append(f"plan {plan_id}: session did not stop")
        if s["reply_ok"] is not True:
            problems.append(f"plan {plan_id}: reply not BG")
        if s["credentials_file"] is not False:
            problems.append(f"plan {plan_id}: .credentials.json exists (Keychain not used)")
    if errored:
        text = "; ".join(f"plan {p}: {observed[p]['error']}" for p in PLAN_IDS if observed[p].get("error"))
        return ContractResult(ID, "ERROR", _with_errors(ctx, observed), f"probe reported an error: {text}"[:1000])
    return ContractResult(ID, "FAIL" if problems else "PASS", _with_errors(ctx, observed), "; ".join(problems))
