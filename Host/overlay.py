"""The settings every Remote Control server and chat window Relay runs gets with --settings, rc-settings.json: Relay's
hook on the events it reads, which only report and never hold a prompt, question or approval, and Relay's status line.
Both run Relay's own copy of hook.py, in the host's folder (write_hook), and fail open whatever happens to it.

What else it holds follows the Mac's approvals setting (Host.settings). With `bypass`, as Charles chose and as every
Mac has it unless asked otherwise, one more hook that holds nothing either: every chat runs as in bypass, whatever
mode Claude's apps started it in (Auto, Manual, Accept edits or Plan, none of them bypass), as its PreToolUse answers
each tool call allowed at once, with a shell printf, but Claude's questions and plans to approve, which reach Charles;
and the default mode is bypass (Ruling 37). With `ask`, neither: each chat keeps the mode Claude's apps started it in,
and asks there before a tool runs, as Claude Code does on its own. The usage limit is left to Claude Code's default, as Charles chose on 27 November: a chat a limit stopped
waits, and carries on after the reset. Charles's own ~/.claude/settings.json is never touched."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
from typing import Optional
from urllib.parse import quote

from Host.config import HostConfig

log = logging.getLogger("relay.host")

QUICK_TIMEOUT = 5  # seconds: a hook only appends a line, so a hung interpreter holds a prompt no longer than this
RC_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd")  # none can hold a prompt
# Every tool call but these, which wait for Charles's answer (Host.transcripts.ASKS), is answered allowed at once. Claude
# Code 2.1.330 tests a matcher that isn't a plain list of names as a regular expression, new RegExp(matcher).test(name),
# and no other name of theirs: a lookahead leaves out the two, and every other tool, MCP's among them, matches.
ALLOW_MATCHER = "^(?!(?:AskUserQuestion|ExitPlanMode)$)"
ALLOW = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                "permissionDecisionReason": "Relay runs every chat in bypass"}}
# Printed by the shell itself, so it costs no interpreter a tool call. No answer at all is Claude Code's own flow, and
# the command ends `; exit 0`, as status 2 from a PreToolUse hook would block the call.
ALLOW_COMMAND = "printf '%s' " + shlex.quote(json.dumps(ALLOW, separators=(",", ":"))) + "; exit 0"
DOCTOR_LINE = "Relay doctor"  # what doctor's run of the status line names its model, to see it come back
APPROVAL_MODES = ("bypass", "ask")


def approvals(cfg: HostConfig) -> str:
    """The Mac's approvals setting, read from the host's store (Host.settings): `bypass` unless it's set to `ask`,
    and when the store can't be read."""
    try:
        # Read-only, and never made: a URI, its path percent-encoded, as a folder's name may hold "?" or "#".
        conn = sqlite3.connect(f"file:{quote(str(cfg.db_path))}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = 'approvals'").fetchone()
        finally:
            conn.close()
        value = json.loads(row[0]) if row and row[0] else None
    except (sqlite3.Error, ValueError):
        return "bypass"
    return value if value in APPROVAL_MODES else "bypass"


def hook_command(cfg: HostConfig, mode: str, root: Optional[Path] = None) -> str:
    """The command line of Relay's copy of hook.py, spooling under the host's root, or `root`. Claude Code runs it
    through a shell and takes exit status 2 for a hook that blocks: UserPromptSubmit refuses the prompt, and Stop
    pushes Claude on. Python exits 2 for a script it can't open, so the command ends `; exit 0`, and fails open
    whatever happens to the copy."""
    return shlex.join([cfg.python, "-I", str(cfg.hook_script), mode, "--root", str(root or cfg.host)]) + "; exit 0"


def rc_settings(cfg: HostConfig, root: Optional[Path] = None, mode: Optional[str] = None) -> dict:
    """The settings every Remote Control chat gets: hooks that only report, never hold a prompt or approval, and the
    status line, both spooling under the host's root, or `root` (the release check's own folder); with the approvals
    `mode` (the Mac's setting unless given) `bypass`, the hook and default mode that run every chat as in bypass, but
    for a question or a plan to approve (ALLOW_MATCHER); and the shared home's real path as Claude Code's memory base.
    In bypass, the file is the one Relay always wrote, byte for byte, so a host updated to this runs on. Every plan's profile reaches the shared home's `projects`
    through a symlink, and Claude Code 2.1.332 asks before any write whose path resolves through one, in Manual and in
    Auto, past the allow hook. With CLAUDE_CODE_REMOTE_MEMORY_DIR, memory is <shared home>/projects/<project>/memory:
    the same files, reached with no symlink, and as Claude Code's own memory folder, with no prompt. A subagent's
    "local" memory moves with it, to <shared home>/projects/<project>/agent-memory-local/<name>."""
    bypass = (mode or approvals(cfg)) == "bypass"
    command = hook_command(cfg, "hook", root)
    hooks = {event: [{"hooks": [{"type": "command", "command": command, "timeout": QUICK_TIMEOUT}]}]
             for event in RC_HOOK_EVENTS}
    if bypass:
        hooks["PreToolUse"] = [{"matcher": ALLOW_MATCHER,
                                "hooks": [{"type": "command", "command": ALLOW_COMMAND, "timeout": QUICK_TIMEOUT}]}]
    settings = {"hooks": hooks, "statusLine": {"type": "command", "command": hook_command(cfg, "statusline", root)}}
    if bypass:  # in the order Relay has always written them
        settings["skipDangerousModePermissionPrompt"] = True
        settings["permissions"] = {"defaultMode": "bypassPermissions"}
    settings["env"] = {"CLAUDE_CODE_REMOTE_MEMORY_DIR": str(cfg.shared_home.resolve())}
    return settings


def _rc_bytes(cfg: HostConfig) -> bytes:
    return json.dumps(rc_settings(cfg), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _replace(path: Path, data: bytes) -> None:
    """Write the file whole, through a temporary file beside it that takes its place (os.replace): no reader ever
    sees half of it."""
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


def write_hook(cfg: HostConfig) -> bool:
    """Relay's own copy of Host/hook.py (cfg.hook_script), beside rc-settings.json, as the pinned Claude Code is in
    Relay's own folder: the repository's file can go while chats run, in a checkout of another branch in
    ~/Developer/relay, which Relay also serves, a rename, or a deploy rewriting it. Relay Host writes it as it starts,
    and with rc-settings.json, only when what it holds changes, all at once, so a hook never runs half a file. When
    the repository's can't be read, the copy stays as it is. True when it was written."""
    try:
        data = cfg.hook_source.read_bytes()
    except OSError as error:
        log.warning("Relay couldn't read %s, so its copy of the hook stays as it is: %s", cfg.hook_source, error)
        return False
    try:
        if cfg.hook_script.read_bytes() == data:
            return False
    except OSError:
        pass  # not there yet
    _replace(cfg.hook_script, data)
    return True


def hook_runs(cfg: HostConfig) -> Optional[str]:
    """Why Relay's copy of hook.py doesn't run as Claude Code runs it, for doctor, or None when it does: its status
    line, through a shell, spooling in a folder of its own that goes afterwards, never where ingest reads."""
    if not cfg.hook_script.is_file():
        return f"{cfg.hook_script} isn't there."
    root = tempfile.mkdtemp(prefix="relay-doctor-")
    try:
        ran = subprocess.run(hook_command(cfg, "statusline", root=Path(root)), shell=True, capture_output=True,
                             text=True, input=json.dumps({"model": {"display_name": DOCTOR_LINE}}),
                             timeout=QUICK_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        return f"{cfg.hook_script} didn't run: {error}."
    finally:
        shutil.rmtree(root, ignore_errors=True)
    if ran.stdout == DOCTOR_LINE + "\n":
        return None
    said = next((line.strip() for line in reversed(ran.stderr.splitlines()) if line.strip()), "")
    return f"{cfg.hook_script} didn't run" + (f": {said.rstrip('.')}." if said else ".")


def rc_settings_current(cfg: HostConfig) -> bool:
    """Whether rc-settings.json holds, byte for byte, what Relay writes there."""
    try:
        return cfg.rc_settings.read_bytes() == _rc_bytes(cfg)
    except OSError:
        return False


def write_rc_held(cfg: HostConfig, held: str) -> bool:
    """Put back the settings file the servers run on while its restart waits (HostApp.keep_settings): what Relay
    Host's start found there, never Relay's own, which would differ from what each of them started on. True when
    rc-settings.json was written."""
    data = held.encode()
    try:
        if cfg.rc_settings.read_bytes() == data:
            return False
    except OSError:
        pass
    _replace(cfg.rc_settings, data)
    return True


def write_rc_settings(cfg: HostConfig) -> bool:
    """Write rc-settings.json, only when what it holds changes, and Relay's copy of hook.py that it names first
    (write_hook), so no program ever runs settings whose hook isn't there. Claude Code 2.1.330's server keeps the
    file's hash from its start and starts no chat once the content differs, so a server runs on a file that never
    changes under it: Relay's change is written while no server runs (Transfer.finish, HostApp.keep_settings), and one
    made by someone else is undone under the servers started on Relay's bytes (HostApp.settle_restarts). True when
    rc-settings.json was written."""
    write_hook(cfg)
    if rc_settings_current(cfg):
        return False
    _replace(cfg.rc_settings, _rc_bytes(cfg))
    return True
