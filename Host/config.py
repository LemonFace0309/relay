"""Where Relay Host keeps everything: the mini's layout, or a development root from $RELAY_HOST_ROOT."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
from typing import Mapping, Optional

from Host import REPO

ROOT_ENV = "RELAY_HOST_ROOT"
DEFAULT_PORT = 7788
HOLD_SECONDS = 1500.0      # how long a held approval waits for a screen before Claude's own dialog takes over
HEARTBEAT_SECONDS = 15.0   # the event stream's ": ping"
POLL_SECONDS = 0.25        # the daemon loop and the event stream's database poll
PYTHON = "/usr/bin/python3"
TMUX_SESSION = "relay"
TMUX_FALLBACK = "/opt/homebrew/bin/tmux"  # launchd's PATH has no /opt/homebrew/bin
MINI_SUPPORT = Path.home() / "Library" / "Application Support" / "Claude Relay"


class HostConfig:
    """Paths and knobs. `HostConfig(root)` is the development layout: `<root>/host`, `<root>/relay` (the store
    with the plan folders), `<root>/home` (the shared Claude home) and `<root>/claude-app` (the Claude app's data)."""

    def __init__(self, root: Optional[Path] = None, *, host: Optional[Path] = None,
                 store_root: Optional[Path] = None, shared_home: Optional[Path] = None,
                 socket: Optional[str] = None, api_port: int = DEFAULT_PORT, claude_bin: Optional[str] = None,
                 tmux_bin: Optional[str] = None, projects_root: Optional[Path] = None,
                 hold_seconds: float = HOLD_SECONDS, heartbeat: float = HEARTBEAT_SECONDS,
                 poll_interval: float = POLL_SECONDS, python: str = PYTHON,
                 launch_agents: Optional[Path] = None, claude_app: Optional[Path] = None):
        self.root = Path(root) if root is not None else None
        if self.root is None and (host is None or store_root is None or shared_home is None):
            raise ValueError("HostConfig needs a root, or host, store_root and shared_home")
        self.host = Path(host) if host is not None else self.root / "host"
        self.store_root = Path(store_root) if store_root is not None else self.root / "relay"
        self.shared_home = Path(shared_home) if shared_home is not None else self.root / "home"
        # The Claude app's own data: its record of each conversation it runs.
        self.claude_app = Path(claude_app) if claude_app is not None else (
            self.root / "claude-app" if self.root is not None else Path.home() / "Library" / "Application Support" / "Claude")
        self.spool = self.host / "spool"
        self.requests = self.host / "requests"
        self.control = self.host / "control"
        self.logs = self.host / "logs"
        self.db_path = self.host / "host.db"
        self.overlay = self.host / "overlay.json"
        self.rc_settings = self.host / "rc-settings.json"
        self.check_root = self.host / "check"
        self.releases = self.host / "claude"
        self.lock_path = self.host / "sessions.lock"
        self.socket = socket or ("relay-dev-" + hashlib.sha1(str(self.root).encode()).hexdigest()[:8])
        self.tmux_session = TMUX_SESSION
        self.api_port = int(api_port)
        self.claude_bin = claude_bin
        self.tmux_bin = tmux_bin or shutil.which("tmux") or TMUX_FALLBACK
        self.projects_root = Path(projects_root) if projects_root is not None else Path.home() / "Developer"
        self.hold_seconds = float(hold_seconds)
        self.heartbeat = float(heartbeat)
        self.poll_interval = float(poll_interval)
        self.python = python
        self.launch_agents = (Path(launch_agents) if launch_agents is not None
                              else Path.home() / "Library" / "LaunchAgents")
        self.repo = REPO
        self.hook_script = REPO / "Host" / "hook.py"

    @classmethod
    def mini(cls, **overrides) -> "HostConfig":
        """The layout on the mini: Relay's Application Support folder and the real ~/.claude."""
        fields = dict(host=MINI_SUPPORT / "host", store_root=MINI_SUPPORT,
                      shared_home=Path.home() / ".claude", socket="relay")
        fields.update(overrides)
        return cls(None, **fields)

    def claude(self) -> str:
        """The claude binary: the configured one, else $RELAY_CLAUDE_BIN, else the installed one."""
        if self.claude_bin:
            return self.claude_bin
        import storage  # Engine/storage.py
        return storage.find_claude()

    def plan_dir(self, plan_id: str) -> Path:
        return self.store_root / "profiles" / plan_id

    def ensure(self) -> "HostConfig":
        for path in (self.host, self.spool, self.requests, self.control, self.logs):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self


def load(environ: Optional[Mapping[str, str]] = None) -> HostConfig:
    """The development layout when $RELAY_HOST_ROOT is set, else the mini's. Reads only; creates nothing."""
    env = os.environ if environ is None else environ
    overrides = {}
    if env.get("RELAY_HOST_SOCKET"):
        overrides["socket"] = env["RELAY_HOST_SOCKET"]
    if env.get("RELAY_HOST_PORT"):
        overrides["api_port"] = int(env["RELAY_HOST_PORT"])
    if env.get("RELAY_HOST_PROJECTS"):
        overrides["projects_root"] = Path(env["RELAY_HOST_PROJECTS"]).expanduser()
    if env.get("RELAY_CLAUDE_BIN"):
        overrides["claude_bin"] = env["RELAY_CLAUDE_BIN"]
    root = env.get(ROOT_ENV)
    if root:
        return HostConfig(Path(os.path.realpath(os.path.expanduser(root))), **overrides)
    return HostConfig.mini(**overrides)
