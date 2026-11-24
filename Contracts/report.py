from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import re
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "Engine") not in sys.path:
    sys.path.insert(0, str(REPO / "Engine"))
from storage import atomic_json, read_json  # noqa: E402

from Contracts.sandbox import Sandbox  # noqa: E402
from Contracts.tmux_session import Tmux  # noqa: E402


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

PASS, FAIL, INCOMPLETE, ERROR = "PASS", "FAIL", "INCOMPLETE", "ERROR"
# PASS and FAIL decide a contract. INCOMPLETE (a criterion wasn't exercised) and
# ERROR (the harness broke) don't, so they never replace a decided result on file.
DECIDED = (PASS, FAIL)


def _redact(value):
    if isinstance(value, str):
        return EMAIL.sub("[email]", value)
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


@dataclass
class ContractResult:
    id: str
    status: str  # PASS, FAIL, INCOMPLETE or ERROR
    observed: dict
    notes: str = ""


@dataclass
class Context:
    sandbox: Sandbox
    tmux: Tmux
    plans: dict[str, Path]
    long: bool = False
    claude_bin: str = ""
    claude_version: str = ""


def outcome(problems: list[str], untested: list[str]) -> tuple[str, str]:
    """A missed criterion is FAIL; otherwise one that wasn't exercised is INCOMPLETE."""
    status = FAIL if problems else INCOMPLETE if untested else PASS
    return status, "; ".join(problems + untested)


def write_results(results: list[ContractResult], version: str, out_dir: Path) -> tuple[Path, list[str]]:
    """Merge this run into <version>.json by contract ID.

    An INCOMPLETE or ERROR result never replaces a PASS or FAIL already on file: it is
    kept under "undecided" instead. The returned messages say so, and name any decided
    result that replaces another.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{version}.json"
    existing = read_json(path, {})
    if not isinstance(existing, dict):
        existing = {}
    merged = dict(existing.get("results") or {})
    undecided = dict(existing.get("undecided") or {})
    ran_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    kept = []
    for r in results:
        entry = {**asdict(r), "ranAt": ran_at}
        old = merged.get(r.id)
        if r.status not in DECIDED and isinstance(old, dict) and old.get("status") in DECIDED:
            undecided[r.id] = entry
            when = old.get("ranAt") or existing.get("ranAt") or "an earlier run"
            kept.append(f"{r.id}: this run's {r.status} is filed under \"undecided\"; "
                        f"the {old['status']} from {when} stays the result.")
        else:
            if r.status in DECIDED and isinstance(old, dict) and old.get("status") in DECIDED:
                when = old.get("ranAt") or existing.get("ranAt") or "an earlier run"
                kept.append(f"{r.id}: this run's {r.status} replaces the {old['status']} from {when}.")
            merged[r.id] = entry
            undecided.pop(r.id, None)
    data = {"claudeVersion": version, "ranAt": ran_at, "results": merged}
    if undecided:
        data["undecided"] = undecided
    atomic_json(path, _redact(data))
    return path, kept


def render_table(results: list[ContractResult]) -> str:
    return "\n".join(f"{r.id:<4} {r.status:<10} {r.notes}".rstrip() for r in results)
