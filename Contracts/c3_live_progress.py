from __future__ import annotations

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

        prompt_idx = next((i for i, (t, line) in enumerate(tail.lines)
                           if '"type":"user"' in line.replace(" ", "") and MARKERS[0] in line), -1)
        after_prompt = tail.lines[prompt_idx + 1:] if prompt_idx >= 0 else []
        observed["prompt_line_found"] = prompt_idx >= 0
        tool_use_lags, result_lags = [], []
        for r in post:
            tool_use_id = r.get("data", {}).get("tool_use_id")
            use_t = res_t = None
            if tool_use_id:
                hits = [t for t, line in after_prompt if tool_use_id in line]
                if hits:
                    use_t = hits[0]
                if len(hits) > 1:
                    res_t = hits[1]
            tool_use_lags.append(None if use_t is None else round(use_t - r["t"], 3))
            result_lags.append(None if res_t is None else round(res_t - r["t"], 3))
        final_t = next((t for t, line in reversed(after_prompt)
                        if "FINISHED" in line and '"type":"assistant"' in line.replace(" ", "")), None)
        final_lag = None if final_t is None else round(final_t - stop["t"], 3)
        observed["tool_use_lags"] = tool_use_lags
        observed["result_lags"] = result_lags
        observed["final_lag"] = final_lag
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
