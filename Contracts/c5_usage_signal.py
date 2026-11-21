from __future__ import annotations

import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import wait_for
from Contracts.report import Context, ContractResult
from Contracts.sandbox import seed_trust

ID = "C5"
WINDOW = "c5"  # per-plan windows are c5a and c5b: a stopped pane stays (remain-on-exit) and would make "c5" ambiguous
PROMPT = "Reply with the single word PONG."
WINDOWS = ("five_hour", "seven_day")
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


def _has_limits(record: dict) -> bool:
    data = record.get("data")
    return isinstance(data, dict) and isinstance(data.get("rate_limits"), dict)


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _summarise(data: dict) -> dict:
    limits = data.get("rate_limits", {})
    out: dict = {}
    complete = True
    for name in WINDOWS:
        window = limits.get(name)
        window = window if isinstance(window, dict) else {}
        out[name] = {"used_percentage": window.get("used_percentage"), "resets_at": window.get("resets_at")}
        if not (_number(window.get("used_percentage")) and window.get("resets_at") not in (None, "")):
            complete = False
    out["complete"] = complete
    other = [f"rate_limits.{k}" for k in limits if k not in WINDOWS]
    other += [k for k in data if any(s in k.lower() for s in ("extra", "overage"))]
    out["other_keys"] = other
    return out


def _with_errors(ctx: Context, observed: dict) -> dict:
    log = ctx.sandbox.events / "recorder-errors.log"
    if log.exists():
        observed["recorder_errors"] = log.read_text(errors="replace")[-1500:]
    return observed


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
        record = _wait(ctx, window, events, "statusline", f"statusline with rate_limits (plan {plan_id})",
                       predicate=_has_limits, timeout=30)
        result = _summarise(record["data"])
        result["sessionId"] = sid
        return result
    finally:
        if started:
            try:
                ctx.tmux.stop(window)
            except Exception:
                pass


def run(ctx: Context) -> ContractResult:
    observed: dict = {}
    try:
        ctx.tmux.ensure_server()
        for plan_id in ("a", "b"):
            observed[plan_id] = _probe(ctx, plan_id)
    except _Fail as e:
        return ContractResult(ID, "ERROR", _with_errors(ctx, observed), str(e))
    problems = [f"plan {p}: rate_limits incomplete" for p in ("a", "b") if not observed[p]["complete"]]
    status = "FAIL" if problems else "PASS"
    return ContractResult(ID, status, _with_errors(ctx, observed), "; ".join(problems + [NOTE]))
