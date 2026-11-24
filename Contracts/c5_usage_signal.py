from __future__ import annotations

import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import read_events, wait_for
from Contracts.report import Context, ContractResult
from Contracts.sandbox import seed_trust

ID = "C5"
WINDOW = "c5"  # per-plan windows are c5a and c5b: a stopped pane stays (remain-on-exit) and would make "c5" ambiguous
PROMPT = "Reply with the single word PONG."
WINDOWS = ("five_hour", "seven_day")
COLLECT_SECONDS = 20.0
NOTE = "StopFailure rate_limit: documented, not triggered; Phase 1 records every real one."


class _Fail(Exception):
    """A step did not happen; carries the message for an ERROR result."""


def _pane_tail(ctx: Context, window: str) -> str:
    try:
        return ctx.tmux.capture(window, lines=200)[-1500:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


def _wait(ctx, window, events, event, what, **kw):
    try:
        return wait_for(events, event, **kw)
    except TimeoutError:
        raise _Fail(f"{what} not seen within {kw.get('timeout')}s: pane tail {_pane_tail(ctx, window)!r}")


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _window_ok(window) -> bool:
    return isinstance(window, dict) and _number(window.get("used_percentage")) and window.get("resets_at") not in (None, "")


def _collect(events, t0: float, deadline_s: float = COLLECT_SECONDS) -> dict:
    """Read statusline records after t0 until both windows were seen or the time is up; latest value per window."""
    deadline = time.monotonic() + deadline_s
    while True:
        records = [r for r in read_events(events) if r.get("event") == "statusline" and r.get("t", 0) >= t0]
        out: dict = {"statusline_records_seen": len(records), "other_keys": []}
        other: list = []
        for name in WINDOWS:
            out[name] = {"used_percentage": None, "resets_at": None}
            out[name + "_seen"] = False
            out[name + "_record_t"] = None
        for r in records:
            data = r.get("data")
            limits = data.get("rate_limits") if isinstance(data, dict) else None
            if not isinstance(limits, dict):
                continue
            for name in WINDOWS:
                if _window_ok(limits.get(name)):
                    w = limits[name]
                    out[name] = {"used_percentage": w.get("used_percentage"), "resets_at": w.get("resets_at")}
                    out[name + "_seen"] = True
                    out[name + "_record_t"] = r.get("t")
            for k in limits:
                if k not in WINDOWS and f"rate_limits.{k}" not in other:
                    other.append(f"rate_limits.{k}")
            for k in data:
                if any(x in k.lower() for x in ("extra", "overage")) and k not in other:
                    other.append(k)
        out["other_keys"] = other
        out["complete"] = all(out[n + "_seen"] for n in WINDOWS)
        if out["complete"] or time.monotonic() >= deadline:
            return out
        time.sleep(0.25)


def _probe(ctx: Context, plan_id: str) -> dict:
    sb = ctx.sandbox
    plan = ctx.plans[plan_id]
    sid = str(uuid.uuid4())
    events = sb.events / f"{sid}.jsonl"
    seed_trust(plan, sb.project)
    window = WINDOW + plan_id
    started = False
    try:
        ctx.tmux.start(window, plan_command(plan, session_args(sid, sb.overlay, resume=False)), sb.project)
        started = True
        _wait(ctx, window, events, "SessionStart", f"SessionStart (plan {plan_id})", timeout=90)
        time.sleep(1.0)
        t0 = time.time()
        ctx.tmux.paste(window, PROMPT)
        ctx.tmux.enter(window)
        _wait(ctx, window, events, "Stop", f"Stop (plan {plan_id})", after=t0, timeout=180)
        result = _collect(events, t0)
        result["sessionId"] = sid
        return result
    finally:
        if started:
            try:
                ctx.tmux.stop(window)
            except Exception:
                pass


def judge(observed: dict) -> tuple[str, str]:
    """PASS when both plans' status lines reported both rate-limit windows; ERROR when a step didn't happen."""
    if observed.get("error"):
        return "ERROR", observed["error"]
    problems = [f"plan {p}: rate_limits incomplete (five_hour_seen={observed[p]['five_hour_seen']}, "
                f"seven_day_seen={observed[p]['seven_day_seen']})" for p in ("a", "b") if not observed[p]["complete"]]
    return ("FAIL" if problems else "PASS"), "; ".join(problems + [NOTE])


def run(ctx: Context) -> ContractResult:
    observed: dict = {}
    try:
        ctx.tmux.ensure_server()
        for plan_id in ("a", "b"):
            observed[plan_id] = _probe(ctx, plan_id)
    except _Fail as e:
        observed["error"] = str(e)
    status, notes = judge(observed)
    return ContractResult(ID, status, observed, notes)
