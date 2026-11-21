from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "Engine"))
from storage import Store, atomic_json, read_json  # noqa: E402

ROOT_ENV = "RELAY_CONTRACTS_ROOT"
DEFAULT_ROOT = Path.home() / ".relay-contracts"

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse",
               "Notification", "Stop", "StopFailure", "SubagentStop", "PreCompact", "SessionEnd")
TOOL_EVENTS = ("PreToolUse", "PermissionRequest", "PostToolUse")
RECORDER = REPO / "Contracts" / "recorder.py"


class SandboxError(Exception):
    pass


@dataclass(frozen=True)
class Sandbox:
    root: Path
    home: Path
    relay_home: Path
    project: Path
    events: Path
    overlay: Path


def _inside(path: Path, parent: Path) -> bool:
    parent = parent.resolve()
    return path == parent or parent in path.parents


def make_sandbox(root: Path | None = None) -> Sandbox:
    chosen = Path(root) if root is not None else Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT)
    resolved = chosen.expanduser().resolve()
    for forbidden in (Path.home() / ".claude", Path.home() / "Library/Application Support/Claude Relay"):
        if _inside(resolved, forbidden):
            raise SandboxError("Refusing to use %s: it is inside %s." % (resolved, forbidden))
    sb = Sandbox(root=resolved, home=resolved / "home", relay_home=resolved / "relay",
                 project=resolved / "project", events=resolved / "events", overlay=resolved / "overlay.json")
    for directory in (sb.home, sb.relay_home, sb.project, sb.events / "control"):
        directory.mkdir(parents=True, exist_ok=True)
    claude_md = sb.home / "CLAUDE.md"
    if not claude_md.exists():
        claude_md.write_text("# Relay contracts sandbox\n")
    settings = sb.home / "settings.json"
    if not settings.exists():
        atomic_json(settings, {})
    return sb


def store(sb: Sandbox) -> Store:
    return Store(root=sb.relay_home, default=sb.home)


def make_plan(sb: Sandbox, plan_id: str) -> Path:
    return store(sb).prepare_profile(plan_id)


def seed_trust(plan_dir: Path, project: Path) -> None:
    config = Path(plan_dir) / ".claude.json"
    data = read_json(config, {})
    projects = data.setdefault("projects", {})
    projects.setdefault(str(Path(project).resolve()), {})["hasTrustDialogAccepted"] = True
    data["hasCompletedOnboarding"] = True
    atomic_json(config, data)


def _recorder_command(python: str, mode: str, events: Path) -> str:
    return " ".join(shlex.quote(part) for part in
                    (python, "-I", str(RECORDER), mode, "--events", str(events)))


def write_overlay(sb: Sandbox, python: str = "/usr/bin/python3") -> Path:
    command = _recorder_command(python, "hook", sb.events)
    hooks = {}
    for event in HOOK_EVENTS:
        entry = {"hooks": [{"type": "command", "command": command, "timeout": 1800}]}
        if event in TOOL_EVENTS:
            entry["matcher"] = "*"
        hooks[event] = [entry]
    overlay = {
        "hooks": hooks,
        "statusLine": {"type": "command", "command": _recorder_command(python, "statusline", sb.events)},
        "autoContinueAtUsageLimit": False,
        "permissions": {"allow": ["Bash(echo:*)"]},
    }
    atomic_json(sb.overlay, overlay)
    return sb.overlay
