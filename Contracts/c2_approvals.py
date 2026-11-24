from __future__ import annotations

import json
import os
import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import permission_requests, read_events, wait_for
from Contracts.report import Context, ContractResult, outcome

ID = "C2"
WINDOW = "c2"
PLAN_WINDOW = "c2-plan"
HOLD_SHORT = 30
HOLD_LONG = 600
HOLD_REQUIRED = 600  # the spec: PermissionRequest "can wait at least 10 minutes"
# Questions and plan approvals must go through PreToolUse; a PermissionRequest for either is a miss.
PRE_TOOL_ONLY = ("AskUserQuestion", "ExitPlanMode")
DIALOG_MARKERS = ("Do you want", "Yes, and always allow", "Yes, and don't ask again")

ALLOW_PROMPT = "Use the Bash tool to run exactly this command: touch relay-c2-allow.txt. Then reply with the single word DONE."
DENY_PROMPT = "Use the Bash tool to run exactly this command: touch relay-c2-deny.txt. Then reply with the single word DONE."
QUESTION_PROMPT = ("Use the AskUserQuestion tool to ask me exactly one question, 'Pick a color', with the options "
                   "Red and Blue. Then reply with the color I picked, in capital letters.")
PLAN_PROMPT = ("Make a one-step plan to create a file named relay-c2-plan.txt containing ok, present it with "
               "ExitPlanMode, then carry it out.")
DENY_MESSAGE = "Charles denied this from the Relay app."


def _write_control(ctx: Context, sid: str, suffix: str, data: dict) -> None:
    control = ctx.sandbox.events / "control"
    control.mkdir(parents=True, exist_ok=True)
    path = control / f"{sid}.{suffix}.json"
    tmp = control / f".{sid}.{suffix}.tmp"
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def _pane(ctx: Context, window: str) -> str:
    """A pane capture that must be real evidence: a failed or empty capture is a harness error."""
    try:
        text = ctx.tmux.capture(window, lines=200)
    except Exception as e:
        raise _Fail(f"pane capture failed on {window}: {type(e).__name__}: {e}")
    if not text.strip():
        raise _Fail(f"pane capture on {window} was empty")
    return text


def _pane_tail(ctx: Context, window: str) -> str:
    try:
        return ctx.tmux.capture(window, lines=200)[-1500:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


def _command(record: dict) -> str:
    tool_input = record.get("data", {}).get("tool_input")
    return str(tool_input.get("command", "")) if isinstance(tool_input, dict) else str(tool_input)


def _tool_name(name: str):
    return lambda r: r.get("data", {}).get("tool_name") == name


def _final(stop: dict) -> str:
    return str(stop.get("data", {}).get("last_assistant_message", ""))


class _Fail(Exception):
    """A step did not happen in time; carries the message for an ERROR result."""


def _wait(ctx, window, events, event, what, **kw):
    try:
        return wait_for(events, event, **kw)
    except TimeoutError:
        raise _Fail(f"{what} not seen within {kw.get('timeout')}s: pane tail {_pane_tail(ctx, window)!r}")


def _start(ctx: Context, window: str, sid: str, permission_mode: str) -> None:
    argv = plan_command(ctx.plans["a"], session_args(sid, ctx.sandbox.overlay, resume=False,
                                                      permission_mode=permission_mode))
    ctx.tmux.start(window, argv, ctx.sandbox.project)


def _send(ctx: Context, window: str, prompt: str) -> float:
    t0 = time.time()
    ctx.tmux.paste(window, prompt)
    ctx.tmux.enter(window)
    return t0


def run(ctx: Context) -> ContractResult:
    hold = HOLD_LONG if ctx.long else HOLD_SHORT
    sid = str(uuid.uuid4())
    plan_sid = str(uuid.uuid4())
    events = ctx.sandbox.events / f"{sid}.jsonl"
    plan_events = ctx.sandbox.events / f"{plan_sid}.jsonl"
    project = ctx.sandbox.project
    observed: dict = {"sessionId": sid, "planSessionId": plan_sid, "hold_target": hold}
    started: list[str] = []
    for name in ("relay-c2-allow.txt", "relay-c2-deny.txt", "relay-c2-plan.txt"):
        try:
            (project / name).unlink()  # leftovers from an earlier run would fake a result
        except FileNotFoundError:
            pass
    try:
        try:
            ctx.tmux.ensure_server()
            _write_control(ctx, sid, "permission", {"mode": "hold"})
            _start(ctx, WINDOW, sid, "default")
            started.append(WINDOW)
            _wait(ctx, WINDOW, events, "SessionStart", "SessionStart", timeout=90)
            time.sleep(1.0)

            # Part 1: allow after a hold
            t0 = _send(ctx, WINDOW, ALLOW_PROMPT)
            req = _wait(ctx, WINDOW, events, "PermissionRequest", "PermissionRequest (allow)", after=t0, timeout=120)
            observed["allow_request_command"] = _command(req)
            time.sleep(3.0)
            pane_held = _pane(ctx, WINDOW)
            remaining = req["t"] + hold - time.time()
            if remaining > 0:
                time.sleep(remaining)
            t_decision = time.time()
            _write_control(ctx, sid, "decision", {"behavior": "allow"})
            observed["held_seconds"] = round(t_decision - req["t"], 1)
            ran_before = [r for r in read_events(events)
                          if r.get("event") == "PostToolUse" and req["t"] <= r.get("t", 0) < t_decision]
            observed["ran_before_decision"] = len(ran_before)
            post = _wait(ctx, WINDOW, events, "PostToolUse", "PostToolUse for relay-c2-allow", after=t_decision - 0.5,
                         predicate=lambda r: "relay-c2-allow" in _command(r), timeout=60)
            observed["allow_post_command"] = _command(post)
            allowed_exists = (project / "relay-c2-allow.txt").exists()
            stop1 = _wait(ctx, WINDOW, events, "Stop", "Stop (allow)", after=t_decision, timeout=120)
            time.sleep(1.0)
            pane_after = _pane(ctx, WINDOW)
            observed["allow_final_reply"] = _final(stop1)[:200]
            observed["dialog_visible_while_held"] = any(m in pane_held for m in DIALOG_MARKERS)
            observed["dialog_cleared"] = (observed["dialog_visible_while_held"]
                                          and not any(m in pane_after for m in DIALOG_MARKERS))
            observed["allowed_by_hook"] = "Allowed by PermissionRequest hook" in pane_after
            observed["allowed_file_exists"] = allowed_exists
            observed["pane_held"] = pane_held[-1500:]
            observed["pane_after_tail"] = pane_after[-600:]

            # Part 2: deny
            t1 = _send(ctx, WINDOW, DENY_PROMPT)
            _wait(ctx, WINDOW, events, "PermissionRequest", "PermissionRequest (deny)", after=t1,
                  predicate=lambda r: "relay-c2-deny" in _command(r), timeout=120)
            _write_control(ctx, sid, "decision", {"behavior": "deny", "message": DENY_MESSAGE})
            _wait(ctx, WINDOW, events, "Stop", "Stop (deny)", after=t1, timeout=120)
            time.sleep(1.0)
            deny_posts = [r for r in read_events(events) if r.get("event") == "PostToolUse"
                          and r.get("t", 0) >= t1 and "relay-c2-deny" in _command(r)]
            denied_file = (project / "relay-c2-deny.txt").exists()
            observed["denied_file_exists"] = denied_file
            observed["deny_post_tool_use"] = len(deny_posts)
            observed["denied_ok"] = (not denied_file) and not deny_posts

            # Part 3: question. A permission request, if any, gets the recorder's scoped allow
            # (sandbox paths only, no Bash), so it cannot hang.
            _write_control(ctx, sid, "permission", {"mode": "allow", "bash": []})
            _write_control(ctx, sid, "answers", {"labels": ["Blue"]})
            t2 = _send(ctx, WINDOW, QUESTION_PROMPT)
            observed["question_tool_used"] = False
            try:
                wait_for(events, "PreToolUse", after=t2, predicate=_tool_name("AskUserQuestion"), timeout=120)
                observed["question_tool_used"] = True
            except TimeoutError:
                observed["question_pane"] = _pane_tail(ctx, WINDOW)
            stop3 = _wait(ctx, WINDOW, events, "Stop", "Stop (question)", after=t2, timeout=180)
            observed["question_final_reply"] = _final(stop3)[:200]
            observed["question_answered"] = observed["question_tool_used"] and "BLUE" in _final(stop3)
            ctx.tmux.stop(WINDOW)
            started.remove(WINDOW)

            # Part 4: plan approval
            _write_control(ctx, plan_sid, "plan", {"approve": True})
            _write_control(ctx, plan_sid, "permission", {"mode": "allow", "bash": []})
            _start(ctx, PLAN_WINDOW, plan_sid, "plan")
            started.append(PLAN_WINDOW)
            _wait(ctx, PLAN_WINDOW, plan_events, "SessionStart", "SessionStart (plan)", timeout=90)
            time.sleep(1.0)
            t3 = _send(ctx, PLAN_WINDOW, PLAN_PROMPT)
            observed["plan_tool_used"] = False
            try:
                wait_for(plan_events, "PreToolUse", after=t3, predicate=_tool_name("ExitPlanMode"), timeout=180)
                observed["plan_tool_used"] = True
            except TimeoutError:
                observed["plan_pane"] = _pane_tail(ctx, PLAN_WINDOW)
            stop4 = _wait(ctx, PLAN_WINDOW, plan_events, "Stop", "Stop (plan)", after=t3, timeout=240)
            observed["plan_final_reply"] = _final(stop4)[:200]
            observed["plan_approved"] = (project / "relay-c2-plan.txt").exists()
            requests = ([{"session": "main", **r} for r in permission_requests(events)]
                        + [{"session": "plan", **r} for r in permission_requests(plan_events)])
            observed["permission_requests"] = requests
            plans_dirs = (str(ctx.plans["a"] / "plans") + "/", str(ctx.sandbox.home / "plans") + "/")
            observed["plan_file_permission_request"] = any(
                r["session"] == "plan" and r["tool"] in ("Write", "Edit") and str(r["target"]).startswith(plans_dirs)
                for r in requests)
        except _Fail as e:
            return ContractResult(ID, "ERROR", observed, str(e))
        status, notes = judge(observed)
        return ContractResult(ID, status, observed, notes)
    finally:
        for window in started:
            try:
                ctx.tmux.stop(window)
            except Exception:
                pass


def judge(observed: dict) -> tuple[str, str]:
    problems, untested = [], []
    hold, held = observed["hold_target"], observed["held_seconds"]
    if held < hold:
        problems.append("hold was shorter than required")
    if hold < HOLD_REQUIRED:
        untested.append(f"held {held:.0f}s, under the {HOLD_REQUIRED}s the criterion needs; run with --long")
    if observed["ran_before_decision"] != 0:
        problems.append("tool ran before the decision")
    if not observed["allowed_file_exists"]:
        problems.append("allowed file missing")
    if not observed["denied_ok"]:
        problems.append("denied command ran")
    if not observed["question_tool_used"]:
        untested.append("AskUserQuestion was not used; questions untested")
    elif not observed["question_answered"]:
        problems.append("question not answered")
    if not observed["plan_tool_used"]:
        untested.append("ExitPlanMode was not used; plan approval untested")
    elif not observed["plan_approved"]:
        problems.append("plan not approved")
    for tool in PRE_TOOL_ONLY:
        if any(r["tool"] == tool for r in observed["permission_requests"]):
            problems.append(f"{tool} raised a PermissionRequest; it must go through PreToolUse")
    if not observed["dialog_visible_while_held"]:
        problems.append("dialog never seen while held; markers may not match this Claude Code version")
    elif not observed["dialog_cleared"]:
        problems.append("dialog still on screen after hook answered")
    return outcome(problems, untested)
