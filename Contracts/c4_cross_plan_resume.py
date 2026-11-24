from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from Contracts.claude import plan_command, session_args
from Contracts.events import permission_requests, read_events, wait_for
from Contracts.report import Context, ContractResult, outcome
from Contracts.sandbox import seed_trust, store

ID = "C4"
WINDOW = "c4"
TRUST_MARKERS = ("Do you trust", "trust the files")
MCP_TIMEOUT = 60
TODO_TOOLS = ("TodoWrite", "TaskCreate", "TodoCreate", "TaskUpdate")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit")
FLAGS = ("remembered", "rewind_points", "no_trust_prompt", "links_after_writers", "links_after_resume",
         "connectors_match")

P1 = ("Remember this code word: PELICAN. Use whichever todo or task tool you have to add one todo, 'check the pelican'. "
      "Then create a file named c4.txt containing the text v1. Reply with the single word OK.")
P4 = "What was the code word I gave you, and what todo do you have? Answer in the form WORD | TODO."


class _Fail(Exception):
    """A step did not happen; carries the message for an ERROR result."""


def _p2(plan_a, marker: str) -> str:
    return (f"Use the Edit tool to add the line '{marker}' to the end of the file "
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
        head, sep, rest = line.partition(": ")
        if sep and " - " in rest and head.strip():  # entry lines look like "name: target - status"
            names.append(head.strip())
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


MARKER_PREFIX = "relay-contract-c4-"


def _clear_markers(path: Path) -> None:
    """Remove the marker lines earlier C4 runs left in the shared CLAUDE.md, keeping every other line."""
    try:
        lines = path.read_text().splitlines(keepends=True)
    except FileNotFoundError:
        return
    kept = [line for line in lines if not line.strip().startswith(MARKER_PREFIX)]
    if len(kept) != len(lines):
        path.write_text("".join(kept))


def _refusal_from_transcript(transcript, tool_use_id) -> str | None:
    """The error Claude Code gave one tool use, from its tool_result in the transcript. Claude Code 2.1.330 sends no
    PostToolUseFailure when Edit refuses a symbolic link, so the transcript is where the refusal is."""
    if not transcript or not tool_use_id:
        return None
    try:
        lines = Path(transcript).read_text(errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        message = row.get("message") if isinstance(row, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if (isinstance(block, dict) and block.get("type") == "tool_result"
                    and block.get("tool_use_id") == tool_use_id and block.get("is_error")):
                text = block.get("content")
                if isinstance(text, list):
                    text = " ".join(str(part.get("text", "")) for part in text if isinstance(part, dict))
                return str(text)[:300]
    return None


def _edits(events, after: float, before: float, link: str, transcript=None) -> dict:
    """What P2's file edits did: each attempt, whether the one on the link was refused, where the edit landed."""
    records = [r for r in read_events(events) if after <= r.get("t", 0) <= before]

    def of(event: str) -> list:
        return [r.get("data", {}) for r in records
                if r.get("event") == event and r.get("data", {}).get("tool_name") in EDIT_TOOLS]

    def path(data: dict) -> str:
        tool_input = data.get("tool_input")
        return str(tool_input.get("file_path")) if isinstance(tool_input, dict) else ""

    done = {d.get("tool_use_id") for d in of("PostToolUse")}
    failed = {d.get("tool_use_id"): str(d.get("error", ""))[:300] for d in of("PostToolUseFailure")}
    attempts = [{"tool": d.get("tool_name"), "path": path(d),
                 "result": "ok" if d.get("tool_use_id") in done else "failed"} for d in of("PreToolUse")]
    on_link = [d for d in of("PreToolUse") if path(d) == link]
    landed = [path(d) for d in of("PostToolUse")]
    refusal = next((failed[d.get("tool_use_id")] for d in on_link if d.get("tool_use_id") in failed), None)
    source = "PostToolUseFailure" if refusal is not None else None
    if refusal is None:
        refusal = next((text for text in (_refusal_from_transcript(transcript, d.get("tool_use_id"))
                                          for d in on_link if d.get("tool_use_id") not in done) if text), None)
        source = "transcript" if refusal is not None else None
    return {"edit_attempts": attempts,
            "edit_link_attempted": bool(on_link),
            "edit_refused_link": any(d.get("tool_use_id") not in done for d in on_link),
            "edit_refusal": refusal,
            "edit_refusal_source": source,
            "edit_final_path": landed[-1] if landed else None}


def _model(ctx: Context, observed: dict, key: str, command: str) -> None:
    ctx.tmux.paste(WINDOW, command)
    ctx.tmux.enter(WINDOW)
    time.sleep(3.0)
    pane = _pane(ctx)
    observed[key] = pane[-700:]
    bottom = "\n".join(pane.rstrip().splitlines()[-15:])
    seen = "Switch model?" in bottom and "1. Yes" in bottom
    observed["model_picker_seen"][command] = seen
    if seen:  # Claude Code asks before switching away from a cached conversation
        ctx.tmux.enter(WINDOW)  # default choice is "Yes, switch"
        time.sleep(3.0)
        observed[key + "_after_confirm"] = _pane(ctx)[-500:]


def run(ctx: Context) -> ContractResult:
    sid = str(uuid.uuid4())
    events = ctx.sandbox.events / f"{sid}.jsonl"
    project = ctx.sandbox.project
    plan_a, plan_b = ctx.plans["a"], ctx.plans["b"]
    sb = ctx.sandbox
    marker = f"{MARKER_PREFIX}{sid[:8]}"
    _clear_markers(sb.home / "CLAUDE.md")
    observed: dict = {"sessionId": sid, "marker": marker, "model_picker_seen": {}}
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
            tmp.write_text(json.dumps({"mode": "allow", "bash": []}))  # sandbox paths only, no Bash
            os.replace(tmp, control / f"{sid}.permission.json")

            ctx.tmux.start(WINDOW, plan_command(plan_a, session_args(sid, sb.overlay, resume=False,
                                                                     permission_mode="acceptEdits")), project)
            started = True
            start_a = _wait(ctx, events, "SessionStart", "SessionStart (plan a)", timeout=90)
            time.sleep(1.0)

            t1 = _send(ctx, P1)
            stop1 = _wait(ctx, events, "Stop", "Stop (P1)", after=t1, timeout=180)
            observed["p1_reply"] = _reply(stop1)[:100]
            observed["p1_tools"] = [r.get("data", {}).get("tool_name") for r in read_events(events)
                                    if r.get("event") == "PreToolUse" and t1 <= r.get("t", 0) <= stop1["t"]]
            observed["todo_created"] = any(n in TODO_TOOLS for n in observed["p1_tools"])
            observed["c4_txt_exists"] = (project / "c4.txt").exists()
            t2 = _send(ctx, _p2(plan_a, marker))
            stop2 = _wait(ctx, events, "Stop", "Stop (P2)", after=t2, timeout=180)
            observed["p2_reply"] = _reply(stop2)[:100]
            observed.update(_edits(events, t2, stop2["t"], str(plan_a / "CLAUDE.md"),
                                   start_a.get("data", {}).get("transcript_path")))
            _model(ctx, observed, "model_sonnet_pane", "/model sonnet")
            _model(ctx, observed, "model_haiku_pane", "/model haiku")

            conflicts_a = store(sb).portable_conflicts(plan_a)
            home_md = (sb.home / "CLAUDE.md").read_text(errors="replace")
            observed["links_after_writers"] = conflicts_a == []
            observed["broken_links_after_writers"] = conflicts_a
            observed["edit_reached_home"] = marker in home_md

            t_switch = time.time()  # every switch timing below counts from here unless it says otherwise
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
            observed["first_reply_seconds"] = round(stop4["t"] - t4, 2)  # from pasting P4
            observed["first_reply_from_switch_seconds"] = round(stop4["t"] - t_switch, 2)  # from the stop
            reply = _reply(stop4)
            observed["p4_reply"] = reply[:300]
            observed["remembered"] = "PELICAN" in reply.upper()
            substring = "check" in reply.lower() and "pelican" in reply.lower()
            observed["todo_kept_substring"] = substring
            observed["todo_kept"] = observed["todo_created"] and substring

            observed["layout"] = _layout(ctx, sid)
            observed["rewind_points"] = (sb.home / "file-history" / sid).exists()
            conflicts_b = store(sb).portable_conflicts(plan_b)
            conflicts_a2 = store(sb).portable_conflicts(plan_a)
            observed["links_after_resume"] = conflicts_a2 == [] and conflicts_b == []
            observed["broken_links_after_resume"] = {"a": conflicts_a2, "b": conflicts_b}
            names_a, names_b = _server_names(ctx, plan_a), _server_names(ctx, plan_b)
            observed["connectors_a"], observed["connectors_b"] = names_a, names_b
            observed["connectors_a_count"], observed["connectors_b_count"] = len(names_a), len(names_b)
            observed["connectors_match"] = set(names_a) == set(names_b)
            observed["permission_requests"] = permission_requests(events)
        except _Fail as e:
            return ContractResult(ID, "ERROR", observed, str(e))
        status, notes = judge(observed)
        return ContractResult(ID, status, observed, notes)
    finally:
        if started:
            try:
                ctx.tmux.stop(WINDOW)
            except Exception:
                pass


def judge(observed: dict) -> tuple[str, str]:
    problems = []
    for flag in FLAGS:
        if not observed[flag]:
            counts = (f" (a: {observed['connectors_a_count']}, b: {observed['connectors_b_count']})"
                      if flag == "connectors_match" else "")
            problems.append(f"{flag} is false{counts}")
    if observed["source"] != "resume":
        problems.append("source is not resume")
    untested = []
    if not observed["todo_created"]:
        untested.append("no todo tool ran; todos untested")
    elif not observed["todo_kept"]:
        problems.append("todo_kept is false")
    return outcome(problems, untested)
