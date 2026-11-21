"""Small, bounded official Claude Code hook and status line handlers."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from storage import Store, RelayError, identifier, locked, read_json

EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd", "PreToolUse",
          "PostToolUse", "PostToolUseFailure", "SubagentStart", "SubagentStop", "PostModelSwitch")


def input_json():
    # Hook payloads can contain file contents and prompts. Never write the raw input to disk.
    data = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        return {}
    try:
        value = json.loads(data)
        return value if isinstance(value, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def handle_event(store, data):
    name = data.get("hook_event_name")
    if name not in EVENTS:
        return
    run = identifier(os.environ["RELAY_RUN_ID"])
    generation = identifier(os.environ["RELAY_GENERATION"])
    event = {"event": name, "at": time.time(), "generation": generation}
    for source, target in (("session_id", "sessionId"), ("transcript_path", "transcriptPath"),
                           ("cwd", "cwd"), ("permission_mode", "permissionMode"), ("model", "model"),
                           ("agent_id", "agentId"), ("tool_use_id", "toolId"), ("error", "error"),
                           ("prompt_id", "promptId"), ("to_model", "toModel")):
        value = data.get(source)
        if isinstance(value, str) and len(value) < 4096:
            event[target] = value
    effort = data.get("effort")
    if isinstance(effort, dict) and effort.get("level") in {"low", "medium", "high", "xhigh", "max"}:
        event["effort"] = effort["level"]
    tool_input = data.get("tool_input")
    if isinstance(tool_input, dict) and tool_input.get("run_in_background"):
        event["background"] = True
    response = data.get("tool_response")
    if isinstance(response, dict) and (response.get("isAsync") or response.get("status") == "running"):
        event["background"] = True
    if isinstance(data.get("background_tasks"), list):
        event["backgroundCount"] = sum(1 for t in data["background_tasks"]
            if isinstance(t, dict) and t.get("status") not in {"completed", "failed", "killed"})
    path = store.events / run / (generation + ".jsonl")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with locked(path.with_suffix(".lock")):
        fd = os.open(str(path), os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as stream:
            stream.write(json.dumps(event, allow_nan=False, separators=(",", ":")) + "\n")


def handle_statusline(store, data):
    account_id = os.environ.get("RELAY_ACCOUNT_ID", "")
    account = store.account(identifier(account_id))
    if account and (account.get("identity") or "") == os.environ.get("RELAY_ACCOUNT_IDENTITY", ""):
        store.write_usage(account, data)
    chain = os.environ.get("RELAY_CHAIN_FILE")
    previous = read_json(Path(chain), {}) if chain else {}
    if isinstance(previous.get("command"), str) and previous["command"]:
        try:
            result = subprocess.run(previous["command"], shell=True, executable="/bin/sh",
                input=json.dumps(data), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=3, env={k: v for k, v in os.environ.items() if not k.startswith("RELAY_")})
            if result.returncode == 0 and result.stdout:
                sys.stdout.write(result.stdout[:65536])
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
    label = account.get("label", "Claude") if account else "Claude"
    model = data.get("model", {})
    display = model.get("display_name", "Claude Code") if isinstance(model, dict) else "Claude Code"
    parts = ["Relay", label, display]
    limits = data.get("rate_limits", {})
    if isinstance(limits, dict):
        for key, name in (("five_hour", "5h"), ("seven_day", "7d")):
            window = limits.get(key)
            if isinstance(window, dict) and isinstance(window.get("used_percentage"), (int, float)):
                parts.append("%s %.0f%%" % (name, window["used_percentage"]))
    print(" · ".join(str(p) for p in parts))
