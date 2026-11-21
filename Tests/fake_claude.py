#!/usr/bin/python3
"""A real terminal child with official-shaped hooks; never contacts a service."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

args = sys.argv[1:]
profile = os.environ.get("CLAUDE_CONFIG_DIR", "default")
account = "b" if profile.endswith("/b") else "a"
if args[:2] == ["auth", "status"]:
    if os.environ.get("FAKE_SCENARIO") == "auth-race" and Path(os.environ["FAKE_LOG"]).exists():
        marker = Path(os.environ["FAKE_LOG"]).with_name("auth-check-started")
        marker.write_text(account)
        time.sleep(1)
        if account == "b":
            marker.with_name("auth-check-completed").touch()
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": account + "@example.test",
                      "orgId": account, "subscriptionType": "max", "planTier": "Max"}))
    sys.exit(0)

settings = json.loads(Path(args[args.index("--settings") + 1]).read_text())
session = args[args.index("--resume") + 1] if "--resume" in args else args[args.index("--session-id") + 1]
scenario = os.environ.get("FAKE_SCENARIO", "switch")
root = Path(os.environ["RELAY_DEFAULT_CONFIG"])
transcript = root / "projects" / "test" / (session + ".jsonl")
transcript.parent.mkdir(parents=True, exist_ok=True)
common = {"session_id": session, "prompt_id": str(uuid.uuid4()), "transcript_path": str(transcript),
          "cwd": os.getcwd(), "permission_mode": "plan"}

def event(name, **extra):
    payload = dict(common, hook_event_name=name, **extra)
    for group in settings["hooks"].get(name, []):
        for hook in group["hooks"]:
            subprocess.run(hook["command"], shell=True, input=json.dumps(payload), text=True,
                           stdout=subprocess.DEVNULL, check=True)

with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"account": account, "session": session, "args": args, "cwd": os.getcwd(),
                         "apiKeyPresent": "ANTHROPIC_API_KEY" in os.environ}) + "\n")
if scenario == "startup-input":
    print("TRUST_REQUIRED", flush=True)
    received = os.read(0, 4096)
    Path(os.environ["FAKE_LOG"]).with_name("input.json").write_text(json.dumps({
        "account": account, "text": received.decode(), "beforeSessionStart": True}))
event("SessionStart", source="resume" if "--resume" in args else "startup")
if account == "b" and scenario == "idle-boundary":
    print("IDLE_DESTINATION", flush=True)
    os.read(0, 4096)
    sys.exit(0)
event("UserPromptSubmit", prompt="do not persist this secret prompt")
with transcript.open("a") as stream:
    stream.write(json.dumps({"sessionId": session, "promptId": common["prompt_id"], "type": "user", "message": {
        "content": "do not persist this secret prompt"}}) + "\n")
exhausted = account == "a" and scenario not in {"text", "subagent", "auth", "startup-input"}
limits = {"five_hour": {"used_percentage": 100 if exhausted else 25, "resets_at": time.time() + 1000},
          "seven_day": {"used_percentage": 30, "resets_at": time.time() + 2000}}
subprocess.run(settings["statusLine"]["command"], shell=True,
               input=json.dumps(dict(common, rate_limits=limits)), text=True, stdout=subprocess.DEVNULL, check=True)
if account == "b" and scenario != "both":
    if scenario == "handoff-input":
        print("DESTINATION_READY", flush=True)
        received = os.read(0, 4096)
        Path(os.environ["FAKE_LOG"]).with_name("input.json").write_text(json.dumps({
            "account": account, "text": received.decode(), "beforeSessionStart": False}))
    event("Stop", background_tasks=[])
    print("RESUMED_OK", flush=True)
    sys.exit(0)
if scenario == "startup-input":
    event("Stop", background_tasks=[])
    sys.exit(0)
if scenario == "text":
    print("The code contains rate_limit and You have hit your limit", flush=True)
    event("Stop", background_tasks=[])
    sys.exit(0)
if scenario == "subagent":
    event("StopFailure", error="rate_limit", agent_id="child")
elif scenario == "auth":
    event("StopFailure", error="authentication_failed")
elif scenario == "background":
    event("PreToolUse", tool_use_id="job", tool_input={"run_in_background": True})
    event("PostToolUse", tool_use_id="job", tool_response={"isAsync": True})
    event("StopFailure", error="rate_limit")
elif scenario == "unsaved":
    transcript.unlink()
    event("StopFailure", error="rate_limit")
elif scenario == "active":
    event("PreToolUse", tool_use_id="unfinished")
    event("StopFailure", error="rate_limit")
elif scenario == "handoff-input":
    def delayed_shutdown(signum, frame):
        print("CLOSING_SOURCE", flush=True)
        time.sleep(1)
        sys.exit(0)
    signal.signal(signal.SIGTERM, delayed_shutdown)
    event("StopFailure", error="rate_limit")
elif scenario == "auth-race":
    event("StopFailure", error="rate_limit")
    marker = Path(os.environ["FAKE_LOG"]).with_name("auth-check-started")
    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    common["prompt_id"] = str(uuid.uuid4())
    event("UserPromptSubmit", prompt="remote followup")
    with transcript.open("a") as stream:
        stream.write(json.dumps({"sessionId": session, "promptId": common["prompt_id"], "type": "user", "message": {
            "content": "remote followup"}}) + "\n")
    event("PreToolUse", tool_use_id="remote-tool")
    print("WORK_RESTARTED", flush=True)
elif scenario == "idle-boundary":
    event("Stop", background_tasks=[])
else:
    event("StopFailure", error="rate_limit")
# Remain a genuine interactive child until the supervisor or test closes us.
print("WAITING", flush=True)
while True:
    try:
        value = os.read(0, 1024)
        if not value or b"exit" in value:
            break
    except OSError:
        break
