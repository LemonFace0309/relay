"""Relay Host: Claude Code sessions in tmux on the mini, one plan at a time, served to every screen.

Python 3.9 standard library only. The repository root and Engine/ go on sys.path, so Host can reuse
Contracts/ and Engine/storage.py the way the contract suite does.
"""
from __future__ import annotations

from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
for _path in (REPO, REPO / "Engine"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

VERSION = "1"


class HostError(Exception):
    """A request Relay Host refuses, with the HTTP status the API answers it with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
