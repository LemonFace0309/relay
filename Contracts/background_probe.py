from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from Contracts.claude import auth_status, claude_bin, claude_version, plan_command, session_args  # noqa: E402
from Contracts.events import wait_for  # noqa: E402
from Contracts.sandbox import make_plan, make_sandbox, seed_trust  # noqa: E402
from Contracts.tmux_session import BG_SOCKET, Tmux  # noqa: E402

PROMPT = "Reply with the single word BG."
AUTH_FIELDS = ("loggedIn", "authMethod", "loginExpiresAt")
TMUX_FALLBACK = "/opt/homebrew/bin/tmux"
PLAN_IDS = ("a", "b")
START_TIMEOUT = 90
END_TIMEOUT = 120
# The longest the probe can take: the version check, then for each plan the sign-in check,
# the session's start and end, and stopping it.
PROBE_SECONDS = 20 + len(PLAN_IDS) * (20 + START_TIMEOUT + 1 + END_TIMEOUT + 30)


def _tmux_binary() -> str:
    """launchd's PATH lacks /opt/homebrew/bin, so resolve tmux to an absolute path."""
    return shutil.which("tmux") or TMUX_FALLBACK


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _pane_tail(tmux: Tmux, window: str) -> str:
    try:
        return tmux.capture(window)[-1000:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


def _probe_plan(sb, tmux: Tmux, plan_id: str, plan: Path, bg: Path) -> None:
    """Writes <plan>.result.json. A sign-in or session that fails is recorded as stopped: false
    with a reason, which C6 reports as FAIL. Only an exception here becomes an error."""
    out = bg / f"{plan_id}.result.json"

    def result(**fields) -> None:
        _write(out, {"credentials_file": (plan / ".credentials.json").exists(), **fields})

    status = auth_status(plan)
    auth = {k: status.get(k) for k in AUTH_FIELDS}
    if status.get("error"):
        auth["statusError"] = str(status["error"])[:300]
    _write(bg / f"{plan_id}.auth.json", auth)
    if status.get("loggedIn") is not True:
        reason = (f"auth status failed: {status['error']}" if status.get("error")
                  else f"auth status reports loggedIn={status.get('loggedIn')!r}")
        result(stopped=False, reason=reason[:300])
        return
    sid = str(uuid.uuid4())
    events = sb.events / f"{sid}.jsonl"
    window = f"bg{plan_id}"
    seed_trust(plan, sb.project)
    tmux.start(window, plan_command(plan, session_args(sid, sb.overlay, resume=False)), sb.project)
    try:
        try:
            wait_for(events, "SessionStart", timeout=START_TIMEOUT)
        except TimeoutError:
            result(stopped=False, reason=f"SessionStart not seen within {START_TIMEOUT}s",
                   pane=_pane_tail(tmux, window))
            return
        time.sleep(1.0)
        t0 = time.time()
        tmux.paste(window, PROMPT)
        tmux.enter(window)
        try:
            end = wait_for(events, ("Stop", "StopFailure"), after=t0, timeout=END_TIMEOUT)
        except TimeoutError:
            result(stopped=False, reason=f"neither Stop nor StopFailure within {END_TIMEOUT}s",
                   pane=_pane_tail(tmux, window))
            return
        data = end.get("data") if isinstance(end.get("data"), dict) else {}
        if end.get("event") == "StopFailure":
            result(stopped=False, reason="StopFailure", failure=str(data.get("error"))[:100],
                   failure_details=str(data.get("error_details") or "")[:300])
            return
        reply = str(data.get("last_assistant_message", ""))
        result(stopped=True, reply_ok="BG" in reply)
    finally:
        try:
            tmux.stop(window)
        except Exception:
            pass


def _fail_all(bg: Path, error: str) -> int:
    for plan_id in PLAN_IDS:
        _write(bg / f"{plan_id}.result.json", {"error": error[:300]})
    return 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="Contracts.background_probe")
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args(argv)
    sb = make_sandbox(args.root)
    bg = sb.root / "bg"
    bg.mkdir(parents=True, exist_ok=True)
    try:
        info = {"claudeBin": claude_bin(), "claudeVersion": claude_version()}
    except Exception as e:
        info = {"error": f"claude --version failed: {type(e).__name__}: {e}"[:300]}
    _write(bg / "probe.json", info)
    if "error" in info:
        return _fail_all(bg, info["error"])
    tmux = Tmux(BG_SOCKET, binary=_tmux_binary())
    try:
        tmux.ensure_server()
    except Exception as e:
        return _fail_all(bg, f"{type(e).__name__}: {e}")
    try:
        for plan_id in PLAN_IDS:
            try:
                _probe_plan(sb, tmux, plan_id, make_plan(sb, plan_id), bg)
            except Exception as e:
                _write(bg / f"{plan_id}.result.json", {"error": f"{type(e).__name__}: {e}"[:300]})
    finally:
        try:
            tmux.kill_server()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
