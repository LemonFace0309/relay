"""Claude Code updates: Relay pins its own copy of Claude Code, the binary every launch uses (cfg.claude), and moves it
on only to a release that passed the release test (Host.release_check).

- Pinning: the copy lives in Relay's own folder, cfg.releases/<version>/claude, which the claude_bin and
  claude_version settings name. Claude Code's installer deletes old versions from its own folder, so the host's first
  start copies the Claude Code that cfg.claude() finds then (adopt). The daemon and each command take the pin up at
  their start (apply), and the daemon takes up one a command made before it starts anything on it (rollout_pending).
- Checking: every CHECK_SECONDS the daemon looks for Claude's latest release (Host.releases), on a thread of its own,
  as the test runs for minutes. Only a release newer than the version in use is tried, never an older one, and each
  release keeps its verdict, whatever later looks find: one that failed waits for a newer release, and one Charles
  went back from by hand (use) isn't taken up again on its own, until he goes forward to it by hand. The test runs
  under the current plan, so there's no look while that plan has no room, and one comes once it has. A test Relay
  couldn't run says nothing of the release, nor does a look or download that failed, nor a test held back because
  there's another plan and none has room for the move step: each is tried again RETRY_SECONDS later, RETRIES times in
  a row at most, then with the next look. `python3 -m Host claude check` tries the latest release at once,
  whatever the last look found (check_now).
- Rolling out: a pin is what every launch uses from then on, each server's and each resume's. The servers that run
  start again on it once no turn is under way, however long that takes, their chats carried, in the daemon's restart
  that a changed rc-settings.json shares (HostApp.settle_restarts, roll_out), unless a move since started them on it
  (moved_out). A chat window keeps the Claude Code it runs until its next resume (Ruling 35). Only the version in use
  and the one before it stay on disk, with any version a program still runs, a chat window's among them.
- Reporting: status() is GET /v1/state's `claude`, and a claude.status event says when it changes.

A look, a pin and a check by hand each hold a lock of their own, across Relay's processes, so two never download or
pin at once.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import logging
import os
from pathlib import Path
import shutil
import time
from typing import Optional

from Host import HostError, processes, releases
from Host.config import HostConfig
from Host.db import HostDB
from Host.ingest import number
from Host.plans import Plans
from Host.release_check import CheckResult, ReleaseCheck, couldnt
from Host.releases import fetch_bytes, version_of

log = logging.getLogger("relay.host")

CHECK_SECONDS = 6 * 3600  # how often Relay looks for a newer Claude Code
RETRY_SECONDS = 30 * 60   # how soon a check that couldn't run is tried again
RETRIES = 3               # checks in a row that couldn't run, before the next is left to the next look
# The settings: the pinned binary and its version, the version before it, the pin that still has to reach what runs
# ({binary, since}), how the last look went, and the releases held back, each with its verdict
# ({version: {result, step, detail}}).
BIN, VERSION, PREVIOUS = "claude_bin", "claude_version", "claude_previous"
ROLLOUT, LOOK, HELD = "claude_rollout", "claude_check", "claude_held"
WENT_BACK = "You went back from it by hand, so Relay waits for a newer release."
UNREADABLE = "Claude's release server's answer was cut short or unreadable."
DISK = "The mini's disk wouldn't take it."


def _plain(error: BaseException, sentence: str) -> str:
    """The error in plain English, for the panel: a HostError's own words, or else the sentence, with the error itself
    in the log."""
    if isinstance(error, HostError):
        return str(error)
    log.warning("%s (%s: %s)", sentence, type(error).__name__, error)
    return sentence


def _listed(names: list, last: str = "and") -> str:
    """2.1.330, 2.1.332 and 2.1.340, or with `last` "or", Plan B, Plan C or Plan D."""
    return f" {last} ".join(filter(None, (", ".join(names[:-1]), names[-1]))) if names else "none"


class Updater:
    def __init__(self, db: HostDB, cfg: HostConfig, plans: Plans, transfer, check: ReleaseCheck, fetch=fetch_bytes):
        self.db = db
        self.cfg = cfg
        self.plans = plans
        self.transfer = transfer
        self.check = check
        self.fetch = fetch

    def binary(self, version: str) -> Path:
        return self.cfg.releases / version / "claude"

    def status(self) -> dict:
        """The Claude Code Relay uses, and how its last look for a newer one went (GET /v1/state's `claude`)."""
        last = self.db.setting(LOOK) or {}
        return {"version": self.db.setting(VERSION), "candidate": last.get("candidate"),
                "checkedAt": last.get("checkedAt"), "result": last.get("result"), "step": last.get("step"),
                "detail": last.get("detail")}

    # Pinning

    def apply(self) -> Optional[str]:
        """Launch the pinned binary from now on (cfg.claude), once the claude_bin setting names an executable file. Its
        path, or None when it names none: cfg.claude() then finds Claude Code as it did before Relay pinned one."""
        path = self.db.setting(BIN)
        if isinstance(path, str) and os.path.isfile(path) and os.access(path, os.X_OK):
            self.cfg.claude_bin = path
            return path
        return None

    def adopt(self) -> Optional[str]:
        """At the host's start: the pinned binary, or, on the first start or once its file has gone, the Claude Code
        cfg.claude() finds now, copied into Relay's own folder, checked by --version, and pinned. What already runs
        carries on as it is. The original is never changed. The path, or None when there's nothing to pin, which is
        logged: every launch then runs what cfg.claude() finds."""
        if self.apply():
            return self.cfg.claude_bin  # nothing to wait for: a check by hand may hold the lock for minutes
        with self._alone():
            before = self.status()
            path = self._adopt()
            self._announce(before)
            return path

    def _adopt(self) -> Optional[str]:
        if self.apply():
            return self.cfg.claude_bin
        if self.db.setting(BIN):
            log.warning("the Claude Code Relay pinned, %s, has gone, so Relay pins the one it finds now",
                        self.db.setting(BIN))
        try:
            source = self.cfg.claude()
        except Exception as error:
            log.warning("Relay found no Claude Code to pin: %s", error)
            return None
        version = version_of(source)
        if version is None:
            log.warning("%s didn't say which Claude Code it is, so Relay pinned none", source)
            return None
        path = self.binary(version)
        if version_of(str(path)) != version:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                copy = path.with_name(".claude.copy")
                shutil.copyfile(source, copy)
                os.chmod(copy, 0o755)
                os.replace(copy, path)
            except OSError as error:
                log.warning("Relay couldn't copy Claude Code %s into its own folder: %s", version, error)
                return None
            if version_of(str(path)) != version:
                log.warning("Relay's copy of Claude Code %s didn't run, so Relay pinned none", version)
                path.unlink(missing_ok=True)
                return None
        self._pin(version, path, roll_out=False)
        return str(path)

    def use(self, version: str) -> None:
        """Pin a version Relay keeps, as `python3 -m Host claude use <version>` does to go back by hand: every launch
        uses it from now on, and what runs starts again on it once no turn is under way. The one it replaces stays
        kept, so it can be undone the same way."""
        with self._alone():
            kept = releases.kept(self.cfg.releases)
            if version not in kept or version_of(str(self.binary(version))) != version:
                raise HostError(f"Relay doesn't keep Claude Code {version}. It keeps {_listed(kept)}.", 404)
            if self.db.setting(BIN) == str(self.binary(version)):
                return
            before = self.status()
            left = self.db.setting(VERSION)
            self._pin(version, self.binary(version))
            if left and releases.newer(left, version):  # back from it: no look takes it up again on its own
                self._hold(left, "held", None, WENT_BACK)
                self._show(left, "held", None, WENT_BACK)
            elif (self.db.setting(LOOK) or {}).get("candidate") == version:  # the one the last look found
                self._show(None, "current", None, None)
            self._prune()
            self._announce(before)

    def _pin(self, version: str, path: Path, roll_out: bool = True) -> None:
        """Every launch uses the binary from now on, and, with `roll_out`, what runs starts again on it. The version
        it replaces is the one before it, which stays on disk."""
        previous = self.db.setting(VERSION)
        with self.db.transaction():
            if previous != version:
                self.db.set_setting(PREVIOUS, previous)
            self.db.set_setting(BIN, str(path))
            self.db.set_setting(VERSION, version)
            if roll_out:
                self.db.set_setting(ROLLOUT, {"binary": str(path), "since": time.time()})
            # A hold on this release or an older one has done its work: no look tries those any more.
            self.db.set_setting(HELD, {held: verdict for held, verdict in (self.db.setting(HELD) or {}).items()
                                       if releases.newer(held, version)})
        self.cfg.claude_bin = str(path)
        log.info("Relay uses Claude Code %s now%s", version,
                 ", and the folders start again on it once no turn is under way" if roll_out else "")

    def _prune(self) -> list:
        """Delete the versions Relay keeps, other than the one in use, the one before it, and any a program still runs:
        a server starts each chat from its own file, as Claude Code's installer knows. Nothing goes while the mini's
        programs can't be listed. What couldn't be deleted is logged, and goes with a later pin."""
        keep = {self.db.setting(VERSION), self.db.setting(PREVIOUS)}
        try:
            running = [found.args for found in processes.listing()]
            keep |= {version for version in releases.kept(self.cfg.releases)
                     if any(str(self.binary(version)) in args for args in running)}
            return releases.prune(self.cfg.releases, keep)
        except (processes.Unlisted, OSError) as error:
            log.warning("Relay couldn't delete the Claude Code versions it no longer needs: %s", error)
            return []

    # Looking for a newer release

    def due(self) -> float:
        """When the next look is due: CHECK_SECONDS after the last, or RETRY_SECONDS after one whose check couldn't
        run, RETRIES times in a row at most."""
        last = self.db.setting(LOOK) or {}
        if not number(last.get("checkedAt")):
            return 0.0
        again = last.get("result") == "error" and (last.get("tries") or 0) < RETRIES
        return last["checkedAt"] + (RETRY_SECONDS if again else CHECK_SECONDS)

    def tick(self, now: Optional[float] = None) -> Optional[dict]:
        """The daemon's look for a newer Claude Code, once one is due and the current plan has room for the test. The
        status after it, or None when there was no look: none was due, the plan has no room, or a look or pin runs in
        another of Relay's processes."""
        now = time.time() if now is None else now
        if now < self.due() or self._room() is not None:
            return None
        with self._alone(blocking=False) as alone:
            return self._look(now, by_hand=False) if alone else None

    def check_now(self, now: Optional[float] = None) -> dict:
        """Look for the latest release and try it now, as `python3 -m Host claude check` does: whatever the last look
        found, unless the release is older than the one in use, or the test has to wait for another plan with room for
        its move step. HostError when the current plan has no room for the test. Waits for a look or pin under way."""
        why = self._room()
        if why is not None:
            raise HostError(why, 409)
        with self._alone():
            return self._look(time.time() if now is None else now, by_hand=True)

    def _room(self) -> Optional[str]:
        """Why the current plan can't take the test now (Plans.no_room), or None when it can."""
        plan_id = self.plans.current()
        if plan_id is None:
            return "Add a plan first: python3 -m Host plans add <id> <label>."
        row = self.plans.require(plan_id)
        why = self.plans.no_room(row)
        if why is None:
            return None
        label = row.get("label") or f"Plan {plan_id}"
        if why == "limited":
            return f"{label} has no room for Relay's checks right now. Try again once it has."
        said = " is signed out" if why == "signed_out" else "'s sign-in expired"
        return (f"{label}{said}, so Relay can't check Claude Code's releases on it. Sign it in again: "
                f"python3 -m Host plans login {plan_id}")

    def _move_hold(self, plan_id: str, version: str) -> Optional[str]:
        """Why the test waits, naming each other plan and what Charles can do, or None when it can run. With another
        plan, the test moves its chat to one that has room (Plans.no_room), so it waits while none has: limited,
        signed out or past its sign-in. With one plan alone there's no move to test, and the test runs without it."""
        limited, signed_out = [], []
        for row in self.plans.rows():
            if row["id"] == plan_id:
                continue
            why = self.plans.no_room(row)
            if why is None:
                return None
            (limited if why == "limited" else signed_out).append(row.get("label") or f"Plan {row['id']}")
        if not limited and not signed_out:
            return None
        lead = "Relay tests each new Claude Code with a move to another plan"
        names = _listed(signed_out, "or")
        if not limited:
            return f"{lead}. Sign in to {names} again, and the next look tests {version}."
        resets = _listed([f"{name}'s" for name in limited], "or")
        then = f", or once you sign in to {names} again." if signed_out else "."
        return f"{lead}, so it tests {version} once {resets} limit resets{then}"

    def _look(self, now: float, by_hand: bool) -> dict:
        before = self.status()
        in_use = self.db.setting(VERSION) or (self._adopt() and self.db.setting(VERSION))
        if in_use is None:
            self._record(now, None, "error", None, "Relay has no Claude Code of its own yet. Install Claude Code on "
                                                    "the mini, then start Relay Host again.")
            return self._announce(before)
        try:
            latest = releases.latest(self.fetch)
            newer = releases.newer(latest, in_use)
        except Exception as error:  # any of them: the release server's answer, a read cut short, Relay's own fault
            self._record(now, None, "error", None,
                         f"Relay couldn't look for a new Claude Code: {_plain(error, UNREADABLE)}")
            return self._announce(before)
        held = (self.db.setting(HELD) or {}).get(latest)
        if not newer and not (by_hand and latest == in_use):
            self._record(now, None, "current", None, None)
        elif not by_hand and held:  # its verdict stands
            self._record(now, latest, held["result"], held.get("step"), held.get("detail"))
        else:
            hold = self._move_hold(self.plans.current(), latest)  # by hand too: nothing pinned that skipped its move
            if hold:
                self._record(now, latest, "error", None, hold)
            else:
                self._try(now, latest)
        return self._announce(before)

    def _try(self, now: float, version: str) -> None:
        """Download the release, unless Relay keeps it already, and run the test on it, under the current plan, unless
        the move step's plan lost its room while it downloaded (_move_hold). One that passes is pinned, one that fails
        is reported and deleted, and one Relay couldn't test is kept for the next try."""
        try:
            path = self.binary(version)
            if version_of(str(path)) != version:
                path = releases.download(version, self.cfg.releases, self.fetch)
        except Exception as error:  # a disk error is an OSError: fetch_bytes says a network one itself
            said = _plain(error, DISK if isinstance(error, OSError) else UNREADABLE)
            self._record(now, version, "error", None, f"Relay couldn't download Claude Code {version}: {said}")
            return
        hold = self._move_hold(self.plans.current(), version)  # the last plan with room may have lost it meanwhile
        if hold:
            self._record(now, version, "error", None, hold)
            return
        try:
            result = self.check.run(str(path), self.plans.current())
        except Exception as error:  # run() always returns: this is a fault of Relay's own all the same
            log.exception("release check of %s couldn't run", path)
            result = CheckResult(False, None, couldnt(error))
        if result.passed:
            if self.db.setting(BIN) != str(path):
                self._pin(version, path)
                self._prune()
            self._record(now, version, "passed", None, result.detail)
        elif result.step is None:
            self._record(now, version, "error", None, result.detail)
        else:
            self._record(now, version, "failed", result.step, result.detail)
            self._hold(version, "failed", result.step, result.detail)
            self._prune()  # the release that failed, unless it's the one in use, tried by hand

    def _hold(self, version: str, result: str, step: Optional[str], detail: str) -> None:
        """Hold the release back with its verdict, which every later look gives it without a check: one that failed,
        or one Charles went back from by hand. Pinning it, by hand, ends the hold."""
        with self.db.transaction():
            held = self.db.setting(HELD) or {}
            held[version] = {"result": result, "step": step, "detail": detail}
            self.db.set_setting(HELD, held)

    def _record(self, now: float, candidate: Optional[str], result: str, step: Optional[str],
                detail: Optional[str]) -> None:
        """How the look went. `tries` counts the looks in a row whose check couldn't run."""
        last = self.db.setting(LOOK) or {}
        tries = 0
        if result == "error":
            tries = (last.get("tries") or 0) + 1 if last.get("result") == "error" else 1
        self.db.set_setting(LOOK, {"candidate": candidate, "checkedAt": now, "result": result, "step": step,
                                   "detail": detail, "tries": tries})

    def _show(self, candidate: Optional[str], result: str, step: Optional[str], detail: Optional[str]) -> None:
        """The status after a change by hand, with no look: when Relay last looked stays as it was."""
        last = self.db.setting(LOOK) or {}
        self.db.set_setting(LOOK, dict(last, candidate=candidate, result=result, step=step, detail=detail, tries=0))

    def _announce(self, before: dict) -> dict:
        """The status, with a claude.status event when it's changed since `before`."""
        status = self.status()
        if status != before:
            self.db.add_event(None, "claude.status", {"claude": status})
        return status

    # Rolling a pin out

    def rollout_pending(self) -> bool:
        """Whether a pin still has to reach the servers that run (roll_out). One a command pinned, in a process of its
        own, is taken up here for every launch from now on."""
        if not self.db.setting(ROLLOUT):
            return False
        self.apply()
        return True

    def moved_out(self) -> bool:
        """Whether a move or relaunch that began after the pin waiting to go out has rolled it out: it started the
        servers on it, as its journal names the binary, which is all a pin's roll-out starts again (roll_out). Nothing
        waits to go out then, and the pin is taken up here for every launch. The usage windows, which a move doesn't
        start again, are the caller's."""
        pending = self.db.setting(ROLLOUT)
        if not pending:
            return False
        for journal in self.db.rows("transfers", "finished IS NOT NULL AND started >= ?", (pending["since"],)):
            if (journal.get("data") or {}).get("binary") == pending["binary"]:
                self.apply()
                self._rolled_out(pending["binary"])
                return True
        return False

    def roll_out(self, everything: bool = False) -> Optional[dict]:
        """Start the servers again on the pinned Claude Code, their chats carried into windows of their own as any stop
        of a server carries them: a relaunch, the journal of a move with no switch (Transfer.relaunch, reason
        "update"), which the daemon starts once no turn is under way, however long that takes
        (HostApp.settle_restarts). Each chat window keeps the Claude Code it runs until its next resume, a move, a
        revival or a resume by hand, which starts it on the pin (Ruling 35), unless `everything` starts again, for a
        settings change the same relaunch serves. Its result, or None when there was nothing to start again. What
        couldn't start again is logged, and the relaunch's notice tells Charles."""
        pinned = self.apply()
        result = None
        if pinned is None:
            log.warning("the Claude Code Relay pinned, %s, has gone, so nothing starts again on it",
                        self.db.setting(BIN))
        elif self.plans.current() is not None:  # with no plan, nothing runs
            result = self.transfer.relaunch(reason="update", servers_only=not everything,
                                            version=self.db.setting(VERSION))
            if result["failed"]:
                log.warning("%d sessions couldn't start again on Claude Code %s: %s", len(result["failed"]),
                            self.db.setting(VERSION), ", ".join(result["failed"]))
        self._rolled_out(pinned)
        return result

    def _rolled_out(self, binary: Optional[str]) -> None:
        """The pin of `binary` is out, or None, nothing could be: unless a pin made since still has to go out."""
        with self.db.transaction():
            pending = self.db.setting(ROLLOUT)
            if pending and (binary is None or pending["binary"] == binary):
                self.db.set_setting(ROLLOUT, None)

    @contextmanager
    def _alone(self, blocking: bool = True):
        """One look, pin or check by hand at a time, across threads and processes. Without blocking, it yields False
        while another holds the lock."""
        fd = os.open(str(self.cfg.host / "updater.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True
        finally:
            os.close(fd)  # closing drops the lock
