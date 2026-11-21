from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable


def read_events(path: Path) -> list[dict]:
    """Return every complete record; a partly written last line is ignored."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _matches(record: dict, event: str | tuple[str, ...], after: float) -> bool:
    names = (event,) if isinstance(event, str) else event
    return record.get("event") in names and record.get("t", 0) >= after


def wait_for(path: Path, event: str | tuple[str, ...], after: float = 0.0,
             predicate: Callable[[dict], bool] | None = None,
             timeout: float = 60.0, poll: float = 0.1) -> dict:
    """The first record of the event (or of any of several events) at or after `after`."""
    deadline = time.monotonic() + timeout
    while True:
        for record in read_events(path):
            if _matches(record, event, after) and (predicate is None or predicate(record)):
                return record
        if time.monotonic() >= deadline:
            name = event if isinstance(event, str) else " or ".join(event)
            raise TimeoutError(f"{name} not seen within {timeout:.0f}s")
        time.sleep(poll)


def count(path: Path, event: str, after: float = 0.0) -> int:
    return sum(1 for record in read_events(path) if _matches(record, event, after))


def _target(data: dict) -> str | None:
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    for key in ("file_path", "notebook_path", "path", "command", "pattern"):
        if tool_input.get(key):
            return str(tool_input[key])[:300]
    return None


def permission_requests(path: Path, after: float = 0.0) -> list[dict]:
    """Each PermissionRequest: its tool, the path or command it names, and the recorder's decision."""
    records = read_events(path)
    decisions = {r["data"].get("request_t"): r["data"] for r in records
                 if r.get("event") == "decision" and isinstance(r.get("data"), dict)}
    found = []
    for r in records:
        if r.get("event") == "PermissionRequest" and r.get("t", 0) >= after:
            data = r.get("data") if isinstance(r.get("data"), dict) else {}
            decision = decisions.get(r.get("t"), {})
            found.append({"tool": data.get("tool_name"), "target": _target(data),
                          "decision": decision.get("behavior"),
                          "message": str(decision["message"])[:200] if decision.get("message") else None})
    return found
