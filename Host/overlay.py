"""The settings overlay every session gets with --settings: Relay's hook on each event it reads, Relay's status
line, and no automatic continue at the usage limit, so Relay alone reacts to a limit. Charles's own
~/.claude/settings.json is never touched."""
from __future__ import annotations

from pathlib import Path
import shlex

from Host.config import HostConfig
from storage import atomic_json  # Engine/storage.py

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse",
               "PostToolUseFailure", "Notification", "Stop", "StopFailure", "SubagentStop", "PreCompact",
               "SessionEnd")
TOOL_EVENTS = ("PreToolUse", "PermissionRequest", "PostToolUse", "PostToolUseFailure")
HELD_EVENTS = ("PreToolUse", "PermissionRequest")  # these may wait up to the hold for a screen's answer
QUICK_TIMEOUT = 30


def hook_command(cfg: HostConfig, mode: str) -> str:
    parts = [cfg.python, "-I", str(cfg.hook_script), mode, "--root", str(cfg.host)]
    if mode == "hook":
        parts += ["--hold", f"{cfg.hold_seconds:g}"]
    return shlex.join(parts)


def overlay(cfg: HostConfig) -> dict:
    command = hook_command(cfg, "hook")
    hooks = {}
    for event in HOOK_EVENTS:
        timeout = int(cfg.hold_seconds) + 300 if event in HELD_EVENTS else QUICK_TIMEOUT
        group = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
        if event in TOOL_EVENTS:
            group["matcher"] = "*"
        hooks[event] = [group]
    return {"hooks": hooks, "statusLine": {"type": "command", "command": hook_command(cfg, "statusline")},
            "autoContinueAtUsageLimit": False}


def write_overlay(cfg: HostConfig) -> Path:
    atomic_json(cfg.overlay, overlay(cfg))
    return cfg.overlay
