"""The settings overlay every session gets with --settings: Relay's hook on each event it reads, and Relay's status
line. The usage limit is left to Claude Code's default, as Charles chose on 27 November: a chat a limit stopped waits,
and carries on after the reset. Charles's own ~/.claude/settings.json is never touched."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import tempfile
from typing import Optional

from Host.config import HostConfig
from storage import atomic_json  # Engine/storage.py

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse",
               "PostToolUseFailure", "Notification", "Stop", "StopFailure", "SubagentStop", "PreCompact",
               "SessionEnd")
TOOL_EVENTS = ("PreToolUse", "PermissionRequest", "PostToolUse", "PostToolUseFailure")
HELD_EVENTS = ("PreToolUse", "PermissionRequest")  # these may wait up to the hold for a screen's answer
QUICK_TIMEOUT = 30
RC_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd")  # none can hold a prompt


def hook_command(cfg: HostConfig, mode: str, root: Optional[Path] = None) -> str:
    """Host/hook.py's command line, spooling under the host's root, or `root`."""
    parts = [cfg.python, "-I", str(cfg.hook_script), mode, "--root", str(root or cfg.host)]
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
    return {"hooks": hooks, "statusLine": {"type": "command", "command": hook_command(cfg, "statusline")}}


def write_overlay(cfg: HostConfig) -> Path:
    atomic_json(cfg.overlay, overlay(cfg))
    return cfg.overlay


def rc_settings(cfg: HostConfig) -> dict:
    """The settings every Remote Control chat gets: hooks that only report, never hold a prompt or approval."""
    command = hook_command(cfg, "hook")
    hooks = {event: [{"hooks": [{"type": "command", "command": command, "timeout": QUICK_TIMEOUT}]}]
             for event in RC_HOOK_EVENTS}
    return {"hooks": hooks, "statusLine": {"type": "command", "command": hook_command(cfg, "statusline")},
            "skipDangerousModePermissionPrompt": True}


def _rc_bytes(cfg: HostConfig) -> bytes:
    return json.dumps(rc_settings(cfg), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def rc_settings_current(cfg: HostConfig) -> bool:
    """Whether rc-settings.json holds, byte for byte, what Relay writes there."""
    try:
        return cfg.rc_settings.read_bytes() == _rc_bytes(cfg)
    except OSError:
        return False


def write_rc_settings(cfg: HostConfig) -> bool:
    """Write rc-settings.json, only when what it holds changes. Claude Code 2.1.330's server keeps the file's hash from
    its start and starts no chat once the content differs, so a server runs on a file that never changes under it:
    Relay's change is written while no server runs (Transfer.finish, HostApp.keep_settings), and one made by someone
    else is undone under the servers started on Relay's bytes (HostApp.settle_restarts). True when it was written."""
    if rc_settings_current(cfg):
        return False
    data, path = _rc_bytes(cfg), cfg.rc_settings
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True
