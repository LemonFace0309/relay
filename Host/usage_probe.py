"""Usage from `/usage`: Remote Control chats probably don't run Relay's status line, so each signed-in plan keeps one
idle interactive `claude` in its own window (`usage-<plan>`) that is asked for `/usage` every 30 minutes. The panel
costs no model call. Its numbers are stored the way the status line's are (Host.ingest), with `limitedUntil` kept, and
as the screen's own reading too: only it and a usage-limit failure make a plan full (Ruling 38). Nothing is typed into
a window that isn't at Claude's own prompt, and only the panel drawn for this `/usage`, with the numbers it fetched, is
a reading. The idle claude never turns Remote Control on, whatever the shared settings say.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import time
from typing import Optional
from zoneinfo import ZoneInfo

from Contracts.tmux_session import TmuxError
from Host import HostError
from Host.config import HostConfig
from Host.db import HostDB
from Host.folders import usage_window
from Host.ingest import _same_usage, number
from Host.plans import Plans, claude_command
from Host.screen import prompt_up
from Host.tmux import HostTmux

log = logging.getLogger("relay.host")

USAGE_SECONDS = 1800.0
RETRY_SECONDS = 300.0   # a plan whose panel couldn't be read is asked again sooner
PANEL_WAIT = 10.0       # the real panel takes several seconds to show its numbers after Enter
START_WAIT = 20.0       # for a new claude to show its prompt
FAILURE_LIMIT = 2       # failed readings in a row before the plan's window is closed and started anew
SETTLE = 1.0            # after the prompt first shows, for the input to be ready
# --settings outranks the shared settings, whose remoteControlAtStartup would make the idle claude a session in the
# account's Claude apps, where a turn typed into it would run in Relay's window.
SETTINGS = json.dumps({"remoteControlAtStartup": False}, separators=(",", ":"))
# Claude Code 2.1.330 draws the numbers it last knew at once and the fetched ones when they come; when the fetch fails
# it keeps the ones it knew. Only fetched numbers are a reading.
PENDING = ("Refreshing usage", "Loading usage data")
STALE = ("Showing last-known usage", "Couldn't refresh usage data", "temporarily limiting requests to the usage page")
TITLES = {"current session": "fiveHour", "current week (all models)": "sevenDay"}
MONTHS = {name: number_ for number_, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
USED = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*used")
RESETS = re.compile(r"^Resets\s+(?:(?P<month>[A-Za-z]{3})[a-z]*\s+(?P<day>\d{1,2})\s+at\s+)?"
                    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>[ap]m)"
                    r"(?:\s*\((?P<zone>[^)]+)\))?", re.IGNORECASE)


def _reset_time(match, now: float) -> Optional[float]:
    """When a "Resets …" line says: the next such moment after `now`, in the zone it names (the host's if none)."""
    try:
        zone = ZoneInfo(match["zone"].strip()) if match["zone"] else datetime.fromtimestamp(now).astimezone().tzinfo
        hour = int(match["hour"]) % 12 + (12 if match["ampm"].lower() == "pm" else 0)
        minute = int(match["minute"] or 0)
        today = datetime.fromtimestamp(now, zone)
        if match["month"]:
            month = MONTHS[match["month"].lower()]
            day = int(match["day"])
            found = datetime(today.year, month, day, hour, minute, tzinfo=zone)
            if found.timestamp() < now:
                found = datetime(today.year + 1, month, day, hour, minute, tzinfo=zone)
        else:
            found = datetime(today.year, today.month, today.day, hour, minute, tzinfo=zone)
            if found.timestamp() < now:
                tomorrow = today.date() + timedelta(days=1)
                found = datetime(tomorrow.year, tomorrow.month, tomorrow.day, hour, minute, tzinfo=zone)
        return found.timestamp()
    except (KeyError, ValueError, OSError):
        return None


def parse_usage(screen: str, now: float) -> Optional[dict]:
    """The usage object from a `/usage` panel, or None when it shows neither window. Only "Current session" (the
    five-hour window) and "Current week (all models)" count; where a panel appears twice, the last one wins."""
    found = {}
    current = None
    for raw in screen.splitlines():
        line = raw.strip()
        if line.lower() in TITLES:
            current = TITLES[line.lower()]
            found[current] = {"usedPercentage": None, "resetsAt": None}
        elif not line:
            current = None  # a block ends at its blank line, so another block's numbers are never taken for it
        elif current is None:
            continue
        elif (used := USED.search(line)) and found[current]["usedPercentage"] is None:
            found[current]["usedPercentage"] = float(used.group(1))
        elif (resets := RESETS.match(line)):
            found[current]["resetsAt"] = _reset_time(resets, now)
    windows = {name: window for name, window in found.items() if window["usedPercentage"] is not None}
    if not windows:
        return None
    return {"fiveHour": windows.get("fiveHour"), "sevenDay": windows.get("sevenDay"), "observedAt": now}


class UsageProbe:
    def __init__(self, db: HostDB, cfg: HostConfig, tmux: HostTmux, plans: Plans):
        self.db = db
        self.cfg = cfg
        self.tmux = tmux
        self.plans = plans
        self._due = {}  # plan -> when it is next asked
        self._failures = {}  # plan -> failed readings in a row
        self.panel_wait = PANEL_WAIT
        self.start_wait = START_WAIT
        self.settle = SETTLE

    def tick(self, now: Optional[float] = None) -> list:
        """Ask each signed-in plan whose time has come. Returns the plans whose numbers were read."""
        now = time.time() if now is None else now
        read = []
        for row in self.plans.rows():
            plan_id = row["id"]
            if self.plans.status(row, now) == "signed_out" or self._due.get(plan_id, 0.0) > now:
                continue
            try:
                usage = self._read(row, now)
            except (HostError, TmuxError, OSError):
                log.exception("usage: reading plan %s failed", plan_id)
                usage = None
            if usage is None:
                self._due[plan_id] = now + RETRY_SECONDS
                self._failures[plan_id] = self._failures.get(plan_id, 0) + 1
                if self._failures[plan_id] >= FAILURE_LIMIT:  # wedged on a dialog, say: the next try starts afresh
                    self._failures[plan_id] = 0
                    self.tmux.kill_window(usage_window(plan_id))
                continue
            self._failures[plan_id] = 0
            self._due[plan_id] = now + USAGE_SECONDS
            self._store(plan_id, usage, now)
            read.append(plan_id)
        return read

    def close_windows(self) -> None:
        """Close each plan's window, so its next reading starts a claude afresh: on the Claude Code Relay pins now. A
        reading under way meanwhile fails, and is asked again RETRY_SECONDS later."""
        for row in self.plans.rows():
            self.tmux.kill_window(usage_window(row["id"]))

    def _read(self, row: dict, now: float) -> Optional[dict]:
        """The plan's usage from its window's panel (ask), or None. A window that fails FAILURE_LIMIT readings in a
        row is started anew."""
        name = usage_window(row["id"])
        plan_dir = Path(row["config"])
        if not self.tmux.alive(name):
            self.cfg.check_root.mkdir(parents=True, exist_ok=True)
            self.plans.trust(plan_dir, self.cfg.check_root)
            self.tmux.open(name, claude_command(self.cfg, plan_dir, ["--settings", SETTINGS]), self.cfg.check_root)
            if self._wait(lambda: self._prompt(name), self.start_wait):
                time.sleep(self.settle)
        return self.ask(name, now)

    def ask(self, name: str, now: float) -> Optional[dict]:
        """The usage `/usage` shows in the window's idle claude, or None. A window that isn't at Claude's prompt, as
        one held on a question or one that drew nothing, gets no key, and a panel that hasn't shown the numbers it
        fetched within panel_wait isn't a reading."""
        before = self._prompt(name)
        if before is None:
            log.info("usage: %s isn't at Claude's prompt, so nothing was typed in it", name)
            return None
        self.tmux.send_keys(name, "C-u", "/usage")  # C-u first: a draft left behind would make it /usage/usage
        self.tmux.send_keys(name, "Enter")
        try:
            screen = self._wait(lambda: self._panel(name, before), self.panel_wait)
        finally:
            self.tmux.send_keys(name, "Escape")
        if not screen or any(text in screen for text in STALE):
            return None
        return parse_usage(screen, now)

    def _prompt(self, name: str) -> Optional[str]:
        """The window's screen while Claude's prompt box is up, in whichever permission mode, else None."""
        screen = self.tmux.capture(name, lines=0)
        return screen if prompt_up(screen, footer=None) else None

    def _panel(self, name: str, before: str) -> Optional[str]:
        """The panel on the screen now, once it shows the numbers it fetched or the ones it couldn't refresh. Claude
        Code draws in an alternate screen, so nothing of an earlier panel is left above it."""
        screen = self.tmux.capture(name, lines=0)
        if "% used" not in screen or screen == before or any(text in screen for text in PENDING):
            return None
        return screen

    @staticmethod
    def _wait(condition, seconds: float):
        deadline = time.monotonic() + seconds
        while True:
            value = condition()
            if value or time.monotonic() >= deadline:
                return value
            time.sleep(0.2)

    def _store(self, plan_id: str, usage: dict, now: float) -> None:
        """Store a reading, as the numbers the panel shows and as the screen's own (`screen`), which says whether the
        plan is full and which a status line's coming after it doesn't replace (Ruling 38). Announce it whenever its
        time moves on, though its numbers be the last ones: a screen says how old the reading it shows is, and one it
        never heard of would read as missed. The read and the write are one, so a limit ingest notes meanwhile isn't
        lost."""
        with self.db.transaction():
            plan = self.db.get("plans", plan_id) or {}
            old = plan.get("usage") or {}
            usage["screen"] = {name: usage.get(name) for name in ("fiveHour", "sevenDay", "observedAt")}
            if number(old.get("limitedUntil")) and old["limitedUntil"] > now:
                usage["limitedUntil"] = old["limitedUntil"]  # a rate_limit failure counts until its time passes
            self.db.upsert("plans", {"id": plan_id, "usage": usage})
            if not _same_usage(old, usage) or usage.get("observedAt") != old.get("observedAt"):
                self.db.add_event(None, "plan.usage", {"plan": plan_id, "usage": usage})
