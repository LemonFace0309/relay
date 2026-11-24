from __future__ import annotations

import re
import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import count, wait_for
from Contracts.report import Context, ContractResult

ID = "C1"
WINDOW = "c1"
PROMPTS = [
    "Reply with the single word ALPHA.",
    "Line one\nLine two\nReply with the single word BETA.",
    "Ünïcödé ✓ — reply with the single word GAMMA.",
    "Reply with the single word DELTA. " + "x" * 10000,
]
MAX_LATENCY = 2.0
# Claude Code 2.1.330 wraps a long paste as \n\n<pasted_content id="X">\n...\n</pasted_content id="X">\n,
# with the id on the closing tag too. This is the strip rule Relay Host's delivery check uses.
WRAPPER = re.compile(r'\A\n\n<pasted_content id="([^"]+)">\n(.*)\n</pasted_content id="\1">\n\Z', re.S)


def wrapper(prompt: str, received: str) -> dict:
    """Whether the sent text arrived intact inside whatever Claude Code put around it."""
    at = received.find(prompt)
    whole = at >= 0 and received.count(prompt) == 1
    match = WRAPPER.match(received)
    return {"inner_exact": whole,
            "wrapper_prefix": received[:at] if whole else None,
            "wrapper_suffix": received[at + len(prompt):] if whole else None,
            "strip_rule_ok": received == prompt or bool(match and match.group(2) == prompt)}


def _pane_tail(ctx: Context) -> str:
    try:
        return ctx.tmux.capture(WINDOW)[-1500:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


def judge(observed: dict) -> tuple[str, str]:
    """PASS when every prompt arrived exactly as sent, once, within MAX_LATENCY seconds."""
    stopped = observed.get("stopped")
    if stopped:
        if stopped.get("missing") == "UserPromptSubmit":
            return "FAIL", f"prompt {stopped['prompt']}: UserPromptSubmit not seen within 10s"
        if stopped.get("missing") == "Stop":
            return "ERROR", f"prompt {stopped['prompt']}: Stop not seen within 180s"
        return "ERROR", "SessionStart not seen within 90s"
    ok, notes = True, []
    for index, entry in enumerate(observed.get("prompts", []), 1):
        ok = ok and entry["exact"] and entry["latency"] <= MAX_LATENCY and entry["submits"] == 1
        if not entry["exact"]:
            inside = "the text inside is exact" if entry["inner_exact"] else "the text inside is not exact"
            shape = "matches" if entry["strip_rule_ok"] else "does not match"
            notes.append(f"prompt {index} ({entry['chars']} chars) arrived wrapped; {inside}, and the wrapper "
                         f"{shape} the strip rule")
        if entry["latency"] > MAX_LATENCY:
            notes.append(f"prompt {index} took {entry['latency']}s")
        if entry["submits"] != 1:
            notes.append(f"prompt {index} was submitted {entry['submits']} times")
    return ("PASS" if ok else "FAIL"), "; ".join(notes)


def _result(observed: dict) -> ContractResult:
    status, notes = judge(observed)
    return ContractResult(ID, status, observed, notes)


def run(ctx: Context) -> ContractResult:
    sid = str(uuid.uuid4())
    events = ctx.sandbox.events / f"{sid}.jsonl"
    observed: dict = {"sessionId": sid, "prompts": []}
    started = False
    try:
        ctx.tmux.ensure_server()
        argv = plan_command(ctx.plans["a"], session_args(sid, ctx.sandbox.overlay, resume=False))
        ctx.tmux.start(WINDOW, argv, ctx.sandbox.project)
        started = True
        try:
            wait_for(events, "SessionStart", timeout=90)
        except TimeoutError:
            observed["pane"] = _pane_tail(ctx)
            observed["stopped"] = {"missing": "SessionStart"}
            return _result(observed)
        time.sleep(1.0)

        for index, prompt in enumerate(PROMPTS):
            entry = {"chars": len(prompt)}
            observed["prompts"].append(entry)
            t0 = time.time()
            ctx.tmux.paste(WINDOW, prompt)
            ctx.tmux.enter(WINDOW)
            try:
                ups = wait_for(events, "UserPromptSubmit", after=t0, timeout=10)
            except TimeoutError:
                entry["delivered"] = False
                observed["pane"] = _pane_tail(ctx)
                if index == 0:
                    observed["firstPasteNote"] = "first paste lost before the input box was ready"
                observed["stopped"] = {"prompt": index + 1, "missing": "UserPromptSubmit"}
                return _result(observed)
            received = ups.get("data", {}).get("prompt", "")
            entry["latency"] = round(ups["t"] - t0, 3)
            entry["exact"] = received == prompt
            entry["received_head"] = received[:80]
            entry["received_chars"] = len(received)
            entry.update(wrapper(prompt, received))
            if index == len(PROMPTS) - 1:
                observed["long_prompt_placeholder"] = "[Pasted text" in received
            try:
                wait_for(events, "Stop", after=t0, timeout=180)
            except TimeoutError:
                observed["pane"] = _pane_tail(ctx)
                observed["stopped"] = {"prompt": index + 1, "missing": "Stop"}
                return _result(observed)
            entry["submits"] = count(events, "UserPromptSubmit", after=t0)
        return _result(observed)
    finally:
        if started:
            try:
                ctx.tmux.stop(WINDOW)
            except Exception:
                pass
