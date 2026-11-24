"""Hook and status-line recorder for the contract suite.

Claude Code runs this for every hook event and for the status line. It appends
each event to events/<session_id>.jsonl and, when a contract has left control
files under events/control/, answers permission requests, questions and plan
approvals. Standard library only: it runs under `python3 -I`.

The permission mode "allow" is scoped: it approves a file tool only when every path
it names resolves inside the sandbox root (the events folder's parent), and a Bash
command only when it is on that session's own "bash" list. It denies anything else
with a message.
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time
import traceback
from pathlib import Path


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name) or "unknown"


def record(events: Path, kind: str, data: dict, now: float) -> Path:
    events = Path(events)
    events.mkdir(parents=True, exist_ok=True)
    session = data.get("session_id") if isinstance(data, dict) else None
    path = events / f"{_safe(session) if session else 'unknown'}.jsonl"
    event = data.get("hook_event_name") if kind == "hook" and isinstance(data, dict) else None
    line = json.dumps({"t": now, "kind": kind, "event": event or kind, "data": data}) + "\n"
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return path


# Each file tool and the input fields that name its paths.
FILE_TOOLS = {"Read": ("file_path",), "Write": ("file_path",), "Edit": ("file_path",),
              "MultiEdit": ("file_path",), "NotebookEdit": ("notebook_path",),
              "NotebookRead": ("notebook_path",), "Glob": ("path",), "Grep": ("path",), "LS": ("path",)}
SEARCH_TOOLS = ("Glob", "Grep", "LS")  # these default to the working directory
WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _writable(path: str, root: str) -> bool:
    """Where contracts write: the project, the shared plans folder and the shared CLAUDE.md. Never the harness's
    control files, the settings overlay, Claude's settings, or the project's own .claude folders and .mcp.json, which
    later sessions load because the project is trusted: any of them would let a session change its own rules."""
    home, project = os.path.join(root, "home"), os.path.join(root, "project")
    if _inside(path, project):
        relative = os.path.relpath(path, project)
        return ".claude" not in relative.split(os.sep) and relative != ".mcp.json"
    return _inside(path, os.path.join(home, "plans")) or path == os.path.join(home, "CLAUDE.md")


def _tool_paths(tool: str, tool_input: dict, cwd) -> list:
    paths = [str(tool_input[f]) for f in FILE_TOOLS[tool] if tool_input.get(f)]
    pattern = str(tool_input.get("pattern") or "")
    if tool == "Glob" and pattern.startswith(("/", "~")):
        paths.append(pattern.split("*", 1)[0].split("?", 1)[0].split("[", 1)[0].split("{", 1)[0] or "/")
    if not paths and tool in SEARCH_TOOLS and cwd:
        paths.append(str(cwd))
    return paths


def scoped_allow(events: Path, data: dict, config: dict) -> dict:
    """The decision for mode "allow": reads anywhere in the sandbox, writes where contracts write, and the
    session's own Bash commands only."""
    root = os.path.realpath(str(Path(events).parent))
    tool = data.get("tool_name")
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if tool == "Bash":
        allowed = config.get("bash") if isinstance(config.get("bash"), list) else []
        if tool_input.get("command") in allowed:
            return permission_output("allow")
        return permission_output("deny", "Relay contracts: this Bash command is not on this session's "
                                         "allow list. Use the file tools on paths inside %s." % root)
    if tool not in FILE_TOOLS:
        return permission_output("deny", "Relay contracts: %s is not allowed in this session. "
                                         "Only file tools on paths inside %s are." % (tool, root))
    pattern = str(tool_input.get("pattern") or "")
    if tool == "Glob" and ".." in pattern.replace("\\", "/").split("/"):
        # Only the pattern's working directory is checked, so a parent segment could match outside the sandbox.
        return permission_output("deny", "Relay contracts: a Glob pattern may not contain \"..\", so %s was "
                                         "denied." % pattern)
    cwd = data.get("cwd")
    paths = _tool_paths(tool, tool_input, cwd)
    if not paths:
        return permission_output("deny", "Relay contracts: %s named no path." % tool)
    for path in paths:
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            if not cwd:
                return permission_output("deny", "Relay contracts: %s used a relative path with no "
                                                 "working directory." % tool)
            path = os.path.join(str(cwd), path)
        real = os.path.realpath(path)
        if not _inside(real, root):
            return permission_output("deny", "Relay contracts: %s resolves outside %s, so %s was denied."
                                             % (path, root, tool))
        if tool in WRITE_TOOLS and not _writable(real, root):
            return permission_output("deny", "Relay contracts: only the project, home/plans and home/CLAUDE.md "
                                             "take writes, so %s to %s was denied." % (tool, path))
    return permission_output("allow")


def permission_output(behavior: str, message: str | None = None) -> dict:
    decision = {"behavior": behavior}
    if behavior == "deny" and message:
        decision["message"] = message
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}


def question_output(tool_input: dict, labels: list) -> dict:
    answers = {q["question"]: label for q, label in zip(tool_input["questions"], labels)}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": {**tool_input, "answers": answers}}}


def plan_output(tool_input: dict) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": tool_input}}


def _read_control(events: Path, session: str, suffix: str):
    path = Path(events) / "control" / f"{_safe(session)}.{suffix}.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _take_decision(events: Path, session: str):
    path = Path(events) / "control" / f"{_safe(session)}.decision.json"
    try:
        decision = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    try:
        path.unlink()
    except OSError:
        pass
    return decision if isinstance(decision, dict) else None


def decide(events: Path, data: dict, poll: float = 0.2, limit: float = 1700.0) -> dict | None:
    session = data.get("session_id") or "unknown"
    event = data.get("hook_event_name")
    if event == "PermissionRequest":
        config = _read_control(events, session, "permission")
        if not isinstance(config, dict):
            return None
        mode = config.get("mode")
        if mode == "allow":
            return scoped_allow(events, data, config)
        if mode == "deny":
            return permission_output(mode, config.get("message"))
        if mode == "hold":
            deadline = time.time() + limit
            while True:
                decision = _take_decision(events, session)
                if decision is not None:
                    return permission_output(decision.get("behavior", "deny"), decision.get("message"))
                if time.time() >= deadline:
                    return None
                time.sleep(poll)
        return None
    if event == "PreToolUse":
        tool_input = data.get("tool_input") or {}
        if data.get("tool_name") == "AskUserQuestion":
            answers = _read_control(events, session, "answers")
            if isinstance(answers, dict) and isinstance(answers.get("labels"), list):
                return question_output(tool_input, answers["labels"])
        elif data.get("tool_name") == "ExitPlanMode":
            plan = _read_control(events, session, "plan")
            if isinstance(plan, dict) and plan.get("approve") is True:
                return plan_output(tool_input)
    return None


def _log_error(events, kind: str) -> None:
    try:
        if events is None:
            sys.stderr.write(f"[{time.time()}] {kind}\n{traceback.format_exc()}\n")
            return
        events.mkdir(parents=True, exist_ok=True)
        with open(events / "recorder-errors.log", "a") as f:
            f.write(f"[{time.time()}] {kind}\n{traceback.format_exc()}\n")
    except Exception:
        pass


def main(argv: list, stdin=sys.stdin, stdout=sys.stdout, now=time.time) -> int:
    kind = "unknown"
    events = None
    try:
        kind = argv[0]
        events = Path(argv[argv.index("--events") + 1])
        text = stdin.read()
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                data = {"raw": text}
        except ValueError:
            data = {"raw": text}
        received = now()
        record(events, kind, data, received)
        if kind == "hook":
            out = decide(events, data)
            if out is not None:
                stdout.write(json.dumps(out) + "\n")
                stdout.flush()  # the answer goes out before the decision is logged
                if data.get("hook_event_name") == "PermissionRequest":
                    decision = out["hookSpecificOutput"]["decision"]
                    record(events, "decision", {"session_id": data.get("session_id"), "request_t": received,
                                                "tool_name": data.get("tool_name"), **decision}, now())
        elif kind == "statusline":
            model = data.get("model")
            name = model.get("display_name") if isinstance(model, dict) else None
            stdout.write(f"relay-contracts · {name}\n" if name else "relay-contracts\n")
        stdout.flush()
    except Exception:
        _log_error(events, kind)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
