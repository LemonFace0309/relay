"""The LaunchAgent that runs Relay Host in the mini's logged-in GUI session (design section 4.7).

LimitLoadToSessionType Aqua keeps it out of SSH logins, where the Keychain and the Simulator aren't reliably
reachable. KeepAlive restarts it, and tmux keeps every session running across restarts.
"""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import time

from Host import REPO, HostError
from Host.config import DEFAULT_PORT, ROOT_ENV, HostConfig, load

LABEL = "dev.relay.host"


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=30)


def plist_path(cfg: HostConfig) -> Path:
    return Path(cfg.launch_agents) / f"{LABEL}.plist"


def agent(cfg: HostConfig) -> dict:
    home = str(Path.home())
    env = {"HOME": home, "LANG": "en_US.UTF-8",
           "PATH": f"/opt/homebrew/bin:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
    try:
        # Read only when the host has no pinned Claude Code, at its first start or once the pinned file has gone: it
        # copies this one into its own folder and pins that, then keeps it up to date itself (Host.updater).
        env["RELAY_CLAUDE_BIN"] = cfg.claude()
    except Exception:
        pass
    if cfg.root is not None:
        env[ROOT_ENV] = str(cfg.root)
    default = load({ROOT_ENV: str(cfg.root)} if cfg.root is not None else {})
    if cfg.socket != default.socket:
        env["RELAY_HOST_SOCKET"] = cfg.socket
    if cfg.api_port != DEFAULT_PORT:
        env["RELAY_HOST_PORT"] = str(cfg.api_port)
    if Path(cfg.projects_root) != Path(default.projects_root):
        env["RELAY_HOST_PROJECTS"] = str(cfg.projects_root)
    log = str(cfg.logs / "host.log")
    return {"Label": LABEL, "ProgramArguments": [cfg.python, "-B", "-m", "Host", "serve"],
            "WorkingDirectory": str(REPO), "EnvironmentVariables": env, "LimitLoadToSessionType": "Aqua",
            "KeepAlive": True, "RunAtLoad": True, "ProcessType": "Interactive",
            # launchd kills what's left in a stopped job's process group; tmux and its sessions must outlive the host
            "AbandonProcessGroup": True,
            "StandardOutPath": log, "StandardErrorPath": log}


def write_plist(cfg: HostConfig) -> Path:
    path = plist_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as stream:
        plistlib.dump(agent(cfg), stream)
    os.replace(tmp, path)
    return path


def install(cfg: HostConfig) -> Path:
    """Write the plist and (re)start the agent in this user's GUI domain."""
    path = write_plist(cfg)
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", f"{domain}/{LABEL}")  # an older copy, if one is loaded; harmless when none is
    for attempt in range(10):
        result = launchctl("bootstrap", domain, str(path))
        if result.returncode == 0:
            return path
        time.sleep(0.5)  # launchd can take a moment to finish the bootout
    raise HostError(f"launchctl bootstrap failed ({result.returncode}): {result.stderr.strip()[-300:]}", 500)
