from __future__ import annotations

import json
import threading
import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import read_events, wait_for
from Contracts.report import Context, ContractResult

ID = "C3"
WINDOW = "c3"
PROMPT = ("Run these two Bash commands one after the other: echo relay-c3-one, then echo relay-c3-two. "
          "Then reply with the single word FINISHED.")
MARKERS = ("relay-c3-one", "relay-c3-two")
MAX_LAG = 1.0


def _pane_tail(ctx: Context) -> str:
    try:
        return ctx.tmux.capture(WINDOW)[-1500:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


class _Tail(threading.Thread):
    """Notes (time, line) for each new complete line of a file, checking every 0.05 s."""

    def __init__(self, path: str):
        super().__init__(daemon=True)
        self.path = path
        self.lines: list[tuple[float, str]] = []
        self.stop_flag = threading.Event()

    def run(self) -> None:
        offset = 0
        pending = b""
        while not self.stop_flag.is_set():
            try:
                with open(self.path, "rb") as f:
                    f.seek(offset)
                    chunk = f.read()
                now = time.time()
                if chunk:
                    offset += len(chunk)
                    pending += chunk
                    *complete, pending = pending.split(b"\n")
                    for raw in complete:
                        if raw.strip():
                            self.lines.append((now, raw.decode("utf-8", errors="replace")))
            except FileNotFoundError:
                pass
            self.stop_flag.wait(0.05)


def run(ctx: Context) -> ContractResult:
    sid = str(uuid.uuid4())
    events = ctx.sandbox.events / f"{sid}.jsonl"
    observed: dict = {"sessionId": sid}
    started = False
    tail = None
    try:
        ctx.tmux.ensure_server()
        argv = plan_command(ctx.plans["a"], session_args(sid, ctx.sandbox.overlay, resume=False))
        ctx.tmux.start(WINDOW, argv, ctx.sandbox.project)
        started = True
        try:
            start = wait_for(events, "SessionStart", timeout=90)
        except TimeoutError:
            observed["pane"] = _pane_tail(ctx)
            return ContractResult(ID, "ERROR", observed, "SessionStart not seen within 90s")
        transcript = start.get("data", {}).get("transcript_path")
        observed["transcript_path_present"] = bool(transcript)
        if not transcript:
            return ContractResult(ID, "ERROR", observed, "SessionStart carried no transcript_path")
        tail = _Tail(transcript)
        tail.start()
        time.sleep(1.0)

        t0 = time.time()
        ctx.tmux.paste(WINDOW, PROMPT)
        ctx.tmux.enter(WINDOW)
        try:
            stop = wait_for(events, "Stop", after=t0, timeout=180)
        except TimeoutError:
            observed["pane"] = _pane_tail(ctx)
            return ContractResult(ID, "ERROR", observed, "Stop not seen within 180s")
        time.sleep(2.0)
        tail.stop_flag.set()
        tail.join(timeout=2)

        records = [r for r in read_events(events) if r.get("t", 0) >= t0]

        def tool_events(name: str) -> list[dict]:
            return [r for r in records if r.get("event") == name
                    and r.get("data", {}).get("tool_name") == "Bash"]

        def command(r: dict) -> str:
            tool_input = r.get("data", {}).get("tool_input")
            return str(tool_input.get("command", "")) if isinstance(tool_input, dict) else str(tool_input)

        pre, post = tool_events("PreToolUse"), tool_events("PostToolUse")
        final = str(stop.get("data", {}).get("last_assistant_message", ""))
        observed["pre"] = [command(r) for r in pre]
        observed["post"] = [command(r) for r in post]
        observed["final_reply"] = final[:200]
        observed["transcript_lines"] = len(tail.lines)

        def covers(rs: list[dict]) -> bool:
            return len(rs) == 2 and all(any(m in command(r) for r in rs) for m in MARKERS)

        parsed = []
        for t, line in tail.lines:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                parsed.append((t, obj))

        def blocks(obj: dict) -> list:
            message = obj.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            return content if isinstance(content, list) else []

        def prompt_line(obj: dict) -> bool:
            message = obj.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            return obj.get("type") == "user" and isinstance(content, str) and MARKERS[0] in content

        prompt_idx = next((i for i, (_, obj) in enumerate(parsed) if prompt_line(obj)), -1)
        observed["prompt_line_found"] = prompt_idx >= 0
        after_prompt = parsed[prompt_idx + 1:] if prompt_idx >= 0 else []
        offset = prompt_idx + 1

        tool_use_lags, result_lags, evidence = [], [], []
        for r in post:
            tool_use_id = r.get("data", {}).get("tool_use_id")
            use_t = res_t = None
            ev = {"tool_use_id": tool_use_id, "result_line_index": None, "block_type": None}
            if tool_use_id:
                for i, (t, obj) in enumerate(after_prompt):
                    for block in blocks(obj):
                        if not isinstance(block, dict):
                            continue
                        if (use_t is None and obj.get("type") == "assistant" and block.get("type") == "tool_use"
                                and block.get("id") == tool_use_id):
                            use_t = t
                        if (res_t is None and obj.get("type") == "user" and block.get("type") == "tool_result"
                                and block.get("tool_use_id") == tool_use_id):
                            res_t = t
                            ev["result_line_index"] = offset + i
                            ev["block_type"] = block.get("type")
            tool_use_lags.append(None if use_t is None else round(use_t - r["t"], 3))
            result_lags.append(None if res_t is None else round(res_t - r["t"], 3))
            evidence.append(ev)

        final_t, final_index = None, None
        for i in range(len(after_prompt) - 1, -1, -1):
            t, obj = after_prompt[i]
            if obj.get("type") == "assistant" and any(
                    isinstance(b, dict) and b.get("type") == "text" and "FINISHED" in str(b.get("text", ""))
                    for b in blocks(obj)):
                final_t, final_index = t, offset + i
                break
        final_lag = None if final_t is None else round(final_t - stop["t"], 3)
        observed["tool_use_lags"] = tool_use_lags
        observed["result_lags"] = result_lags
        observed["result_evidence"] = evidence
        observed["final_lag"] = final_lag
        observed["final_line_index"] = final_index
        all_lags = result_lags + [final_lag]

        hooks_ok = covers(pre) and covers(post) and "FINISHED" in final
        lags_ok = len(result_lags) == 2 and all(l is not None for l in all_lags) and max(all_lags) <= MAX_LAG
        notes = []
        if not hooks_ok:
            notes.append("hook coverage incomplete")
        if not lags_ok:
            notes.append("tool_result/final transcript line missing or over 1s after its hook")
        return ContractResult(ID, "PASS" if hooks_ok and lags_ok else "FAIL", observed, "; ".join(notes))
    finally:
        if tail is not None:
            tail.stop_flag.set()
        if started:
            try:
                ctx.tmux.stop(WINDOW)
            except Exception:
                pass
