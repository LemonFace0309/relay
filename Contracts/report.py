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
    status: str  # "PASS", "FAIL" or "ERROR"
    observed: dict
    notes: str = ""


@dataclass
class Context:
    sandbox: Sandbox
    tmux: Tmux
    plans: dict[str, Path]
    long: bool = False


def write_results(results: list[ContractResult], version: str, out_dir: Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{version}.json"
    existing = read_json(path, {})
    merged = dict(existing.get("results", {})) if isinstance(existing, dict) else {}
    for r in results:
        merged[r.id] = asdict(r)
    atomic_json(path, {"claudeVersion": version,
                       "ranAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "results": _redact(merged)})
    return path


def render_table(results: list[ContractResult]) -> str:
    return "\n".join(f"{r.id:<4} {r.status:<6} {r.notes}".rstrip() for r in results)
