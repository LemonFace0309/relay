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


def _matches(record: dict, event: str, after: float) -> bool:
    return record.get("event") == event and record.get("t", 0) >= after


def wait_for(path: Path, event: str, after: float = 0.0,
             predicate: Callable[[dict], bool] | None = None,
             timeout: float = 60.0, poll: float = 0.1) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        for record in read_events(path):
            if _matches(record, event, after) and (predicate is None or predicate(record)):
                return record
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{event} not seen within {timeout:.0f}s")
        time.sleep(poll)


def count(path: Path, event: str, after: float = 0.0) -> int:
    return sum(1 for record in read_events(path) if _matches(record, event, after))
