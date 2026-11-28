from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "Engine") not in sys.path:
    sys.path.insert(0, str(REPO / "Engine"))
import storage  # noqa: E402

ENV_KEEP = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "TMPDIR", "LANG", "LC_ALL")
# The runner resolves the binary once and exports it here, so every launch in a run,
# the background probe's included, uses the same Claude Code.
BIN_ENV = "RELAY_CLAUDE_BIN"


def claude_bin() -> str:
    """$RELAY_CLAUDE_BIN when set, else the installed claude, with symbolic links resolved."""
    return storage.find_claude()


def pin_problem(value: str | None) -> str | None:
    """Why $RELAY_CLAUDE_BIN can't be pinned, or None. storage.find_claude falls back to the installed claude when
    the variable names no executable file, which would quietly test the wrong version."""
    if not value or (os.path.isfile(value) and os.access(value, os.X_OK)):
        return None
    return f"{BIN_ENV} is set to {value}, which isn't an executable file. Fix it or unset it."


def base_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in ENV_KEEP if key in os.environ}
    env["TERM"] = "xterm-256color"
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


def plan_env(plan_dir: Path) -> dict[str, str]:
    env = base_env()
    env["CLAUDE_CONFIG_DIR"] = str(plan_dir)
    return env


def clean_env_command(env: dict[str, str], binary: str, args: list[str]) -> list[str]:
    """The binary with its arguments, run by `env -i` with `env` and nothing else of this process's environment."""
    return ["/usr/bin/env", "-i", *[f"{k}={v}" for k, v in env.items()], binary, *args]


def claude_version(binary: str | None = None) -> str:
    out = subprocess.run(clean_env_command(base_env(), binary or claude_bin(), ["--version"]), check=True,
                         text=True, capture_output=True, timeout=20).stdout
    return out.split()[0]


def plan_command(plan_dir: Path, args: list[str]) -> list[str]:
    return clean_env_command(plan_env(plan_dir), claude_bin(), args)


def session_args(session_id: str, overlay: Path, resume: bool, model: str = "haiku",
                 permission_mode: str = "default") -> list[str]:
    return ["--resume" if resume else "--session-id", session_id, "--settings", str(overlay),
            "--model", model, "--permission-mode", permission_mode]


def auth_status(plan_dir: Path, timeout: float = 20.0) -> dict:
    try:
        result = subprocess.run(plan_command(plan_dir, ["auth", "status", "--json"]),
                                text=True, capture_output=True, timeout=timeout)
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise ValueError("auth status did not return an object")
        return data
    except Exception as e:  # any failure means we cannot confirm a sign-in
        return {"loggedIn": False, "error": f"{type(e).__name__}: {e}"}


def signin_command(plan_dir: Path) -> str:
    return (f"CLAUDE_CONFIG_DIR={shlex.quote(str(plan_dir))} "
            f"{shlex.quote(claude_bin())} auth login --claudeai")
