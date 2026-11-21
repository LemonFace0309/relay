from __future__ import annotations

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


def _pane_tail(ctx: Context) -> str:
    try:
        return ctx.tmux.capture(WINDOW)[-1500:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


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
            return ContractResult(ID, "ERROR", observed, "SessionStart not seen within 90s")
        time.sleep(1.0)

        ok = True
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
                return ContractResult(ID, "FAIL", observed,
                                      f"prompt {index + 1}: UserPromptSubmit not seen within 10s")
            received = ups.get("data", {}).get("prompt", "")
            entry["latency"] = round(ups["t"] - t0, 3)
            entry["exact"] = received == prompt
            entry["submits"] = count(events, "UserPromptSubmit", after=t0)
            entry["received_head"] = received[:80]
            entry["received_chars"] = len(received)
            if index == len(PROMPTS) - 1:
                observed["long_prompt_placeholder"] = "[Pasted text" in received
            try:
                wait_for(events, "Stop", after=t0, timeout=180)
            except TimeoutError:
                observed["pane"] = _pane_tail(ctx)
                return ContractResult(ID, "ERROR", observed, f"prompt {index + 1}: Stop not seen within 180s")
            ok = ok and entry["exact"] and entry["latency"] <= MAX_LATENCY and entry["submits"] == 1
        notes = "" if ok else "a prompt was inexact, late (>2s) or submitted more than once"
        return ContractResult(ID, "PASS" if ok else "FAIL", observed, notes)
    finally:
        if started:
            try:
                ctx.tmux.stop(WINDOW)
            except Exception:
                pass
