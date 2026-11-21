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

from Contracts.claude import auth_status, plan_command, session_args  # noqa: E402
from Contracts.events import wait_for  # noqa: E402
from Contracts.sandbox import make_plan, make_sandbox, seed_trust  # noqa: E402
from Contracts.tmux_session import BG_SOCKET, Tmux  # noqa: E402

PROMPT = "Reply with the single word BG."
AUTH_FIELDS = ("loggedIn", "authMethod", "loginExpiresAt")
TMUX_FALLBACK = "/opt/homebrew/bin/tmux"


def _tmux_binary() -> str:
    """launchd's PATH lacks /opt/homebrew/bin, so resolve tmux to an absolute path."""
    return shutil.which("tmux") or TMUX_FALLBACK


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _probe_plan(sb, tmux: Tmux, plan_id: str, plan: Path, bg: Path) -> None:
    status = auth_status(plan)
    if status.get("error"):
        _write(bg / f"{plan_id}.auth.json", {"error": str(status["error"])[:300]})
        raise RuntimeError(f"auth status failed: {status['error']}"[:300])
    _write(bg / f"{plan_id}.auth.json", {k: status.get(k) for k in AUTH_FIELDS})
    sid = str(uuid.uuid4())
    events = sb.events / f"{sid}.jsonl"
    window = f"bg{plan_id}"
    seed_trust(plan, sb.project)
    tmux.start(window, plan_command(plan, session_args(sid, sb.overlay, resume=False)), sb.project)
    try:
        wait_for(events, "SessionStart", timeout=90)
        time.sleep(1.0)
        t0 = time.time()
        tmux.paste(window, PROMPT)
        tmux.enter(window)
        stop = wait_for(events, "Stop", after=t0, timeout=120)
        reply = str(stop.get("data", {}).get("last_assistant_message", ""))
        _write(bg / f"{plan_id}.result.json",
               {"stopped": True, "reply_ok": "BG" in reply, "credentials_file": (plan / ".credentials.json").exists()})
    finally:
        try:
            tmux.stop(window)
        except Exception:
            pass


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="Contracts.background_probe")
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args(argv)
    sb = make_sandbox(args.root)
    bg = sb.root / "bg"
    bg.mkdir(parents=True, exist_ok=True)
    tmux = Tmux(BG_SOCKET, binary=_tmux_binary())
    try:
        tmux.ensure_server()
    except Exception as e:
        for plan_id in ("a", "b"):
            _write(bg / f"{plan_id}.result.json", {"error": f"{type(e).__name__}: {e}"})
        return 1
    try:
        for plan_id in ("a", "b"):
            try:
                _probe_plan(sb, tmux, plan_id, make_plan(sb, plan_id), bg)
            except Exception as e:
                _write(bg / f"{plan_id}.result.json", {"error": f"{type(e).__name__}: {e}"})
    finally:
        try:
            tmux.kill_server()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
