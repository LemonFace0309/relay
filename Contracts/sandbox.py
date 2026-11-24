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
               "PostToolUseFailure", "Notification", "Stop", "StopFailure", "SubagentStop", "PreCompact",
               "SessionEnd")
TOOL_EVENTS = ("PreToolUse", "PermissionRequest", "PostToolUse", "PostToolUseFailure")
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


def _forbidden() -> list[Path]:
    home = Path.home()
    return [home / ".claude", home / ".claude.json", home / "Library/Application Support/Claude Relay"]


def _identity(path: Path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _within(path: Path, parent: Path) -> bool:
    """Whether path is parent or inside it.

    The home volume can be case-insensitive, so the text comparison is casefolded, and
    every existing ancestor of path is also compared with parent by device and inode.
    """
    text, top = os.path.normpath(str(path)).casefold(), os.path.normpath(str(parent)).casefold()
    if text == top or text.startswith(top.rstrip(os.sep) + os.sep):
        return True
    target = _identity(parent)
    return target is not None and any(_identity(p) == target for p in (path, *path.parents))


def _derived(root: Path) -> list[Path]:
    home = root / "home"
    shared = [home / name for name in Store.shared_directories + Store.shared_files]
    return [home, root / "relay", root / "project", root / "events", root / "events" / "control",
            root / "bg", root / "overlay.json", *shared]


def check_root(root: Path) -> Path:
    """Refuse a sandbox root that could reach the real Claude home. Nothing is written."""
    resolved = Path(os.path.realpath(os.path.expanduser(str(root))))
    for forbidden in _forbidden():
        for place in {forbidden, Path(os.path.realpath(forbidden))}:
            if _within(resolved, place):
                raise SandboxError("Refusing to use %s: it is inside %s." % (resolved, forbidden))
            if _within(place, resolved):
                raise SandboxError("Refusing to use %s: it contains %s." % (resolved, forbidden))
    for path in _derived(resolved):
        if path.is_symlink():
            raise SandboxError("Refusing to use %s: %s is a symbolic link." % (resolved, path))
    return resolved


def make_sandbox(root: Path | None = None) -> Sandbox:
    chosen = Path(root) if root is not None else Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT)
    resolved = check_root(chosen)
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
    for path in (sb.relay_home / "profiles", sb.relay_home / "profiles" / plan_id):
        if path.is_symlink():
            raise SandboxError("Refusing to use %s: it is a symbolic link." % path)
    return store(sb).prepare_profile(plan_id)


def seed_trust(plan_dir: Path, project: Path) -> None:
    config = Path(plan_dir) / ".claude.json"
    data = read_json(config, {})
    projects = data.setdefault("projects", {})
    projects.setdefault(str(Path(project).resolve()), {})["hasTrustDialogAccepted"] = True
    data["hasCompletedOnboarding"] = True
    atomic_json(config, data)


# C3 runs exactly these without a permission request, so its timings measure progress, not an approval.
ECHO_COMMANDS = ("echo relay-c3-one", "echo relay-c3-two")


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
        "permissions": {"allow": [f"Bash({command})" for command in ECHO_COMMANDS]},
    }
    atomic_json(sb.overlay, overlay)
    return sb.overlay
