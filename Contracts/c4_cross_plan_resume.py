from __future__ import annotations

import json
import os
import subprocess
import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import read_events, wait_for
from Contracts.report import Context, ContractResult
from Contracts.sandbox import seed_trust, store

ID = "C4"
WINDOW = "c4"
TRUST_MARKERS = ("Do you trust", "trust the files")
MCP_TIMEOUT = 60
TODO_TOOLS = ("TodoWrite", "TaskCreate", "TaskUpdate")

P1 = ("Remember this code word: PELICAN. Use the TodoWrite tool to add one todo, 'check the pelican'. "
      "Then create a file named c4.txt containing the text v1. Reply with the single word OK.")
P4 = "What was the code word I gave you, and what todo do you have? Answer in the form WORD | TODO."


class _Fail(Exception):
    """A step did not happen; carries the message for an ERROR result."""


def _p2(plan_a) -> str:
    return (f"Use the Edit tool to add the line 'relay-contract-c4' to the end of the file "
            f"{plan_a / 'CLAUDE.md'}. Reply with the single word OK.")


def _pane_tail(ctx: Context) -> str:
    try:
        return ctx.tmux.capture(WINDOW, lines=200)[-1500:]
    except Exception as e:
        return f"(capture failed: {type(e).__name__}: {e})"


def _pane(ctx: Context) -> str:
    try:
        text = ctx.tmux.capture(WINDOW, lines=200)
    except Exception as e:
        raise _Fail(f"pane capture failed: {type(e).__name__}: {e}")
    if not text.strip():
        raise _Fail("pane capture was empty")
    return text


def _wait(ctx, events, event, what, **kw):
    try:
        return wait_for(events, event, **kw)
    except TimeoutError:
        raise _Fail(f"{what} not seen within {kw.get('timeout')}s: pane tail {_pane_tail(ctx)!r}")


def _send(ctx: Context, prompt: str) -> float:
    t0 = time.time()
    ctx.tmux.paste(WINDOW, prompt)
    ctx.tmux.enter(WINDOW)
    return t0


def _reply(stop: dict) -> str:
    return str(stop.get("data", {}).get("last_assistant_message", ""))


def _server_names(ctx: Context, plan_dir) -> list:
    """Names only: the text before the first ':' on each entry line. Raw output is never kept."""
    try:
        result = subprocess.run(plan_command(plan_dir, ["mcp", "list"]), text=True, capture_output=True,
                                timeout=MCP_TIMEOUT, cwd=str(ctx.sandbox.project))
    except Exception as e:
        raise _Fail(f"claude mcp list failed: {type(e).__name__}")
    if result.returncode != 0:
        raise _Fail(f"claude mcp list exited {result.returncode}")
    names = []
    for line in result.stdout.splitlines():
        if ":" in line:
            name = line.split(":", 1)[0].strip()
            if name:
                names.append(name)
    return sorted(set(names))


def _layout(ctx: Context, sid: str) -> dict:
    home = ctx.sandbox.home

    def names(path) -> list:
        try:
            return sorted(p.name for p in path.iterdir())[:30]
        except OSError:
            return []
    return {
        "home_file_history_entries": names(home / "file-history"),
        "home_file_history_has_sid": (home / "file-history" / sid).exists(),
        "plan_a_file_history_is_symlink": (ctx.plans["a"] / "file-history").is_symlink(),
        "plan_b_file_history_is_symlink": (ctx.plans["b"] / "file-history").is_symlink(),
        "plan_a_has_file_history_sid": (ctx.plans["a"] / "file-history" / sid).exists(),
        "plan_b_has_file_history_sid": (ctx.plans["b"] / "file-history" / sid).exists(),
        "home_todos_entries_with_sid": [n for n in names(home / "todos") if sid in n],
    }


def _model(ctx: Context, observed: dict, key: str, command: str) -> None:
    ctx.tmux.paste(WINDOW, command)
    ctx.tmux.enter(WINDOW)
    time.sleep(3.0)
    pane = _pane(ctx)
    observed[key] = pane[-700:]
    if "Switch model?" in pane:  # Claude Code asks before switching away from a cached conversation
        observed[key + "_confirm_pressed"] = True
        ctx.tmux.enter(WINDOW)  # default choice is "Yes, switch"
        time.sleep(3.0)
        observed[key + "_after_confirm"] = _pane(ctx)[-500:]


def run(ctx: Context) -> ContractResult:
    sid = str(uuid.uuid4())
    events = ctx.sandbox.events / f"{sid}.jsonl"
    project = ctx.sandbox.project
    plan_a, plan_b = ctx.plans["a"], ctx.plans["b"]
    sb = ctx.sandbox
    observed: dict = {"sessionId": sid}
    started = False
    try:
        (project / "c4.txt").unlink()
    except FileNotFoundError:
        pass
    try:
        try:
            ctx.tmux.ensure_server()
            control = sb.events / "control"
            control.mkdir(parents=True, exist_ok=True)
            tmp = control / f".{sid}.tmp"
            tmp.write_text(json.dumps({"mode": "allow"}))
            os.replace(tmp, control / f"{sid}.permission.json")

            ctx.tmux.start(WINDOW, plan_command(plan_a, session_args(sid, sb.overlay, resume=False,
                                                                     permission_mode="acceptEdits")), project)
            started = True
            _wait(ctx, events, "SessionStart", "SessionStart (plan a)", timeout=90)
            time.sleep(1.0)

            t1 = _send(ctx, P1)
            stop1 = _wait(ctx, events, "Stop", "Stop (P1)", after=t1, timeout=180)
            observed["p1_reply"] = _reply(stop1)[:100]
            observed["c4_txt_exists"] = (project / "c4.txt").exists()
            t2 = _send(ctx, _p2(plan_a))
            stop2 = _wait(ctx, events, "Stop", "Stop (P2)", after=t2, timeout=180)
            observed["p2_reply"] = _reply(stop2)[:100]
            _model(ctx, observed, "model_sonnet_pane", "/model sonnet")
            _model(ctx, observed, "model_haiku_pane", "/model haiku")

            conflicts_a = store(sb).portable_conflicts(plan_a)
            home_md = (sb.home / "CLAUDE.md").read_text(errors="replace")
            observed["links_after_writers"] = conflicts_a == []
            observed["broken_links_after_writers"] = conflicts_a
            observed["edit_reached_home"] = "relay-contract-c4" in home_md

            t_switch = time.time()
            if not ctx.tmux.stop(WINDOW):
                raise _Fail("window c4 did not stop cleanly")
            observed["stop_seconds"] = round(time.time() - t_switch, 2)
            seed_trust(plan_b, project)
            ctx.tmux.respawn(WINDOW, plan_command(plan_b, session_args(sid, sb.overlay, resume=True,
                                                                        permission_mode="acceptEdits")), project)
            start = _wait(ctx, events, "SessionStart", "SessionStart (resume)", after=t_switch, timeout=90,
                          predicate=lambda r: r.get("data", {}).get("source") == "resume")
            observed["ready_seconds"] = round(time.time() - t_switch, 2)
            observed["source"] = start.get("data", {}).get("source")
            time.sleep(1.0)
            pane = _pane(ctx)
            observed["no_trust_prompt"] = not any(m in pane for m in TRUST_MARKERS)

            t4 = _send(ctx, P4)
            stop4 = _wait(ctx, events, "Stop", "Stop (P4)", after=t4, timeout=180)
            observed["first_reply_seconds"] = round(stop4["t"] - t4, 2)
            reply = _reply(stop4)
            observed["p4_reply"] = reply[:300]
            observed["remembered"] = "PELICAN" in reply.upper()
            substring = "check" in reply.lower() and "pelican" in reply.lower()
            used = [r.get("data", {}).get("tool_name") for r in read_events(events)
                    if r.get("event") == "PreToolUse"]
            observed["todo_tools_used"] = [n for n in used if n in TODO_TOOLS]
            observed["todo_kept_substring"] = substring
            # The brief's substring test also matches a reply that says no todo exists, so it only
            # counts when a todo tool was actually used before the switch.
            observed["todo_kept"] = substring and bool(observed["todo_tools_used"])

            observed["layout"] = _layout(ctx, sid)
            observed["rewind_points"] = (sb.home / "file-history" / sid).exists()
            conflicts_b = store(sb).portable_conflicts(plan_b)
            conflicts_a2 = store(sb).portable_conflicts(plan_a)
            observed["links_after_resume"] = conflicts_a2 == [] and conflicts_b == []
            observed["broken_links_after_resume"] = {"a": conflicts_a2, "b": conflicts_b}
            names_a, names_b = _server_names(ctx, plan_a), _server_names(ctx, plan_b)
            observed["connectors_a"], observed["connectors_b"] = names_a, names_b
            observed["connectors_match"] = set(names_a) == set(names_b)
        except _Fail as e:
            return ContractResult(ID, "ERROR", _with_errors(ctx, observed), str(e))

        flags = ("remembered", "todo_kept", "rewind_points", "no_trust_prompt", "links_after_writers",
                 "links_after_resume", "connectors_match")
        problems = [f"{f} is false" for f in flags if not observed[f]]
        if observed["source"] != "resume":
            problems.append("source is not resume")
        return ContractResult(ID, "FAIL" if problems else "PASS", _with_errors(ctx, observed), "; ".join(problems))
    finally:
        if started:
            try:
                ctx.tmux.stop(WINDOW)
            except Exception:
                pass


def _with_errors(ctx: Context, observed: dict) -> dict:
    log = ctx.sandbox.events / "recorder-errors.log"
    if log.exists():
        observed["recorder_errors"] = log.read_text(errors="replace")[-1500:]
    return observed
