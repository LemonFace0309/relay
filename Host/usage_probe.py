"""Usage from `/usage`: Remote Control chats probably don't run Relay's status line, so each signed-in plan is asked
for `/usage`, the active one every 5 minutes and the others every 15, and any 3 minutes after one of its windows
resets when that comes first, by an idle interactive `claude` started in its own window (`usage-<plan>`) for that
reading alone and closed once it's done: one that ran on kept showing the numbers it had fetched after the week was
reset mid-way. The panel costs no model call. Its numbers are stored the way the status line's are (Host.ingest),
with `limitedUntil` kept, and as the screen's own reading too: only it and a usage-limit failure make a plan full
(Ruling 38). Each model's own week, "Current week (Fable)", is stored beside them in `models`, and makes nothing
full. Nothing is typed into a window that isn't at Claude's own prompt but the Escape that answers the Claude in
Chrome question as it starts, and only the panel drawn for this `/usage`, with the numbers it fetched, is a reading.
The idle claude never turns Remote Control on, whatever the shared settings say, and as one starts every few minutes,
it runs no hook and no MCP server, and what it saves of its session is removed.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import time
from typing import Optional
import uuid
from zoneinfo import ZoneInfo

from Contracts.tmux_session import TmuxError
from Host import HostError, processes
from Host.config import HostConfig
from Host.db import HostDB
from Host.folders import usage_window
from Host.ingest import _same_usage, number, until_reset
from Host.plans import Plans, claude_command
from Host.screen import NOTICE_EVERY, closing_notice, escape_closes, prompt_up
from Host.tmux import HostTmux

log = logging.getLogger("relay.host")

# How often a plan is read: the active one, which every server runs under and whose numbers move fastest, and the
# others. A reading takes about 4 seconds, most of it the claude starting (measured with 2.1.330, 29 November).
ACTIVE_SECONDS = 300.0
OTHERS_SECONDS = 900.0
# A plan whose session, week or model's week resets before its next reading is read again this long after the reset,
# as Relay for Mac shows nothing for a window that has reset until a reading shows the new one. The panel names a reset
# to the minute, at times the minute before it (3:59pm for 4), and from 3 to 6 December the first reading after each of
# five week resets, 224 to 714 seconds after it, showed the new week.
AFTER_RESET = 180.0
RETRY_SECONDS = 300.0   # a plan whose panel couldn't be read is asked again sooner
PANEL_WAIT = 10.0       # the real panel takes several seconds to show its numbers after Enter
START_WAIT = 20.0       # for a new claude to show its prompt
SETTLE = 1.0            # after the prompt first shows, for the input to be ready
END_WAIT = 2.0          # for a closed window's claude to end, before what it saved of its session is removed
# --settings outranks the shared settings, whose remoteControlAtStartup would make the idle claude a session in the
# account's Claude apps, where a turn typed into it would run in Relay's window, and whose hooks would run for each
# reading.
SETTINGS = json.dumps({"remoteControlAtStartup": False, "disableAllHooks": True}, separators=(",", ":"))
# Claude Code 2.1.330 draws the numbers it last knew at once and the fetched ones when they come; when the fetch fails
# it keeps the ones it knew. Only fetched numbers are a reading.
PENDING = ("Refreshing usage", "Loading usage data")
STALE = ("Showing last-known usage", "Couldn't refresh usage data", "temporarily limiting requests to the usage page")
SESSION_TITLE = "current session"
# "Current week (all models)", and each model's own week by the name the panel shows: "Current week (Fable)",
# "Current week (Sonnet only)". A narrow terminal puts the reset on the title's line ("Current week (Fable) ·
# Resets …"), which isn't one.
WEEK_TITLE = re.compile(r"current week \((?P<name>[^()]+)\)", re.IGNORECASE)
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


def _title(line: str) -> Optional[tuple]:
    """The limit a block's title line names: ("fiveHour", None), ("sevenDay", None), or ("models", "Fable") for a
    model's own week, by the name the panel shows. None for any other line."""
    if line.lower() == SESSION_TITLE:
        return "fiveHour", None
    week = WEEK_TITLE.fullmatch(line)
    if week is None:
        return None
    name = week["name"].strip()
    return ("sevenDay", None) if name.lower() == "all models" else ("models", name)


def parse_usage(screen: str, now: float) -> Optional[dict]:
    """The usage object from a `/usage` panel, or None when it shows neither the session nor the week for all models.
    Those are "Current session" (the five-hour window) and "Current week (all models)"; each model's own week,
    "Current week (Fable)", goes in `models` under its name. Nothing else on the panel is a limit, though it says
    "% used". A block is its title, its "% used" line and the "Resets" line under that, so it ends there, or at a
    blank line: another block's numbers are never taken for it. Where a block appears twice, the last one wins."""
    found = {"fiveHour": None, "sevenDay": None, "models": {}}
    current = None  # the block being read, as its window
    for raw in screen.splitlines():
        line = raw.strip()
        title = _title(line)
        if title is not None:
            current = {"usedPercentage": None, "resetsAt": None}
            kind, name = title
            if name is None:
                found[kind] = current
            else:
                found[kind][name] = current
        elif current is None:
            continue
        elif not line:
            current = None
        elif current["usedPercentage"] is None:
            used = USED.search(line)
            if used:
                current["usedPercentage"] = float(used.group(1))
        else:  # the line under "% used": when the block's window resets, if it says, and the block's end
            resets = RESETS.match(line)
            if resets:
                current["resetsAt"] = _reset_time(resets, now)
            current = None

    def shown(window):
        return window if window is not None and window["usedPercentage"] is not None else None
    five, week = shown(found["fiveHour"]), shown(found["sevenDay"])
    if five is None and week is None:
        return None
    models = {name: window for name, window in found["models"].items() if shown(window)}
    return {"fiveHour": five, "sevenDay": week, "models": models, "observedAt": now}


def _keep_weeks(usage: dict, old: dict, now: float) -> None:
    """A panel that drew no week for all models, which every plan's /usage shows, is a reading of the session alone:
    the weeks the last reading showed, for all models and each model's own, stay as they were read until each
    resets, and so does the screen's own week, which says whether the plan is full (Ruling 38), never a status
    line's. On 2026-12-05 one of the 5,390 readings the mini took that week drew a plan out of its week with its
    session alone, and the panel lost the week that held it full until the next reading."""
    usage["sevenDay"] = until_reset(old.get("sevenDay"), now)
    usage["screen"]["sevenDay"] = until_reset((old.get("screen") or {}).get("sevenDay"), now)
    models = old.get("models") if isinstance(old.get("models"), dict) else {}
    kept = {name: window for name, window in models.items() if until_reset(window, now)}
    usage["models"] = dict(kept, **(usage.get("models") or {}))


def next_reading(usage: dict, now: float, due: float) -> float:
    """When a plan read at `now` is read next: at `due`, its own time, or AFTER_RESET after the first of its windows
    (the session, the week, a model's own week) to reset before then. A window that has reset is unknown until a
    reading shows its new numbers, and Relay for Mac shows nothing for it meanwhile."""
    windows = [usage.get("fiveHour"), usage.get("sevenDay"), *(usage.get("models") or {}).values()]
    return min([due] + [window["resetsAt"] + AFTER_RESET for window in windows if until_reset(window, now)])


def reader_args(session: str) -> list:
    """The idle claude's arguments: its settings (SETTINGS), no MCP server, as /usage needs none and one starts every
    few minutes, no Claude in Chrome (--no-chrome: its "extension detected" startup dialog would fail a reading), and
    the session it's to be, so that whatever it saves of it can be removed (UsageProbe._forget). The session is last."""
    return ["--settings", SETTINGS, "--strict-mcp-config", "--no-chrome", "--session-id", session]


class UsageProbe:
    def __init__(self, db: HostDB, cfg: HostConfig, tmux: HostTmux, plans: Plans):
        self.db = db
        self.cfg = cfg
        self.tmux = tmux
        self.plans = plans
        self._due = {}  # plan -> when it is next asked
        self._active = None  # the plan that was the active one at the last tick
        self.panel_wait = PANEL_WAIT
        self.start_wait = START_WAIT
        self.settle = SETTLE

    def tick(self, now: Optional[float] = None) -> list:
        """Ask each signed-in plan whose time has come: the active one ACTIVE_SECONDS after its last reading, and at
        once when it has just become the active one, as a move makes it; the others OTHERS_SECONDS after theirs; and
        any plan AFTER_RESET after one of its windows resets, when that comes first (next_reading). A reading that
        fails is asked again RETRY_SECONDS later. Returns the plans whose numbers were read."""
        now = time.time() if now is None else now
        active = self.plans.current()
        if active != self._active:
            self._due.pop(active, None)
            self._active = active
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
                continue
            self._due[plan_id] = now + (ACTIVE_SECONDS if plan_id == active else OTHERS_SECONDS)
            self._store(plan_id, usage, now)  # with the weeks a panel without them leaves as they were (_keep_weeks)
            self._due[plan_id] = next_reading(usage, now, self._due[plan_id])
            read.append(plan_id)
        return read

    def close_windows(self) -> None:
        """Close each plan's window: a reading under way on the Claude Code Relay pinned before fails, and is asked
        again RETRY_SECONDS later, on the one it pins now, as every reading after it is (_read)."""
        for row in self.plans.rows():
            self.tmux.kill_window(usage_window(row["id"]))

    def _read(self, row: dict, now: float) -> Optional[dict]:
        """The plan's usage from the panel (ask) of a claude started for this reading alone, or None. Its window is
        closed once the reading is done, whatever came of it, and one an earlier reading or an earlier Relay Host left
        is closed first: a claude that runs on keeps showing the numbers it fetched, after a reset mid-week too, so no
        reading ever goes to one an earlier reading asked, and a claude stuck on something never outlives its
        reading."""
        name = usage_window(row["id"])
        plan_dir = Path(row["config"])
        session = str(uuid.uuid4())
        self.tmux.kill_window(name)
        pid = None
        try:
            pid = self._start(name, plan_dir, session)
            return self.ask(name, now)
        finally:
            self.tmux.kill_window(name)
            self._forget(plan_dir, session, pid)

    def _start(self, name: str, plan_dir: Path, session: str) -> Optional[int]:
        """Start the plan's idle claude in its window, as `session`, and wait start_wait at most for its prompt. One
        that asks whether to use Claude in Chrome first, or shows a notice Claude Code closes itself (2.1.334 starts
        with one), is answered Escape, which keeps browser tools off, as they were, or closes the notice as its timeout
        does: again every NOTICE_EVERY seconds while it shows, as a dialog not yet taking keys loses a press. Its
        pid."""
        self.cfg.check_root.mkdir(parents=True, exist_ok=True)
        self.plans.trust(plan_dir, self.cfg.check_root)
        pid = self.tmux.open(name, claude_command(self.cfg, plan_dir, reader_args(session)), self.cfg.check_root)
        closed, pressed = None, 0  # when Escape last closed one (time.monotonic), and how many times

        def ready() -> bool:
            nonlocal closed, pressed
            screen = self.tmux.capture(name, lines=0)
            if prompt_up(screen, footer=None):
                return True
            if escape_closes(screen) and (closed is None or time.monotonic() - closed >= NOTICE_EVERY):
                closed = time.monotonic()
                pressed += 1
                if pressed == 1:
                    log.info("usage: %s's claude %s, and Escape closed it", name, "shows a notice Claude Code closes "
                             "itself" if closing_notice(screen) else "asked whether to use Claude in Chrome, which "
                             "keeps browser tools off")
                elif pressed == 2:
                    log.info("usage: %s's claude still showed it, and Escape closed it again", name)
                self.tmux.send_keys(name, "Escape")
            return False
        if self._wait(ready, self.start_wait):
            time.sleep(self.settle)
        return pid

    def _forget(self, plan_dir: Path, session: str, pid: Optional[int]) -> None:
        """Remove what the reader's claude saved of its session, once it has ended: its transcript in its project,
        named by the session it was given. Claude Code 2.1.330 saves nothing of a session that only showed /usage, and
        its --no-session-persistence refuses an interactive claude, but a release that saved one would leave one a
        reading, every few minutes. Nothing else is touched."""
        if pid is not None:
            self._wait(lambda: processes.gone(pid), END_WAIT)
        for saved in (plan_dir / "projects").glob(f"*/{session}.jsonl"):
            try:
                saved.unlink()
            except OSError as error:
                log.warning("usage: couldn't remove %s: %s", saved, error)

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
            if usage.get("sevenDay") is None:
                _keep_weeks(usage, old, now)
            if number(old.get("limitedUntil")) and old["limitedUntil"] > now:
                usage["limitedUntil"] = old["limitedUntil"]  # a rate_limit failure counts until its time passes
            if not self.db.update("plans", {"id": plan_id, "usage": usage}):
                return  # removed while it was read: it stays gone
            if not _same_usage(old, usage) or usage.get("observedAt") != old.get("observedAt"):
                self.db.add_event(None, "plan.usage", {"plan": plan_id, "usage": usage})
