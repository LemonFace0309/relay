"""The Relay Host daemon: one process, run by the LaunchAgent in the mini's GUI session.

At start it makes sure a screen on the mini can connect with no pairing (Host.devices), starts the tmux server, takes
up the Claude Code Relay pinned (pinning the one it finds on a first start: Host.updater), catches up on the spool,
finishes any journaled transfer, brings rc-settings.json up to date (keep_settings), and brings back the chat windows
whose programs ended while it was down, or rests them. On a thread of its own it ends what a release check cut short
left.
Then it loops every 0.25 s: ingest, deliver, and every few seconds the reaper, the chat windows whose Remote Control
hasn't come on yet, the plans' statuses, the Remote Control servers, the restarts they wait for (settle_restarts), and
the chats of each server that ended unseen (revive_served). A restart waits until no turn or background work is
under way: for a newer Claude Code Relay pinned, the servers start again on it, their chats carried, however long a
turn takes, and twelve hours at most for background work alone; for servers that refuse chats over a changed settings
file, which Relay's bytes going back didn't cure, every server and chat window starts again, after half an hour at most
whatever runs. Every ten minutes it refreshes
the plans' sign-ins, closes the chat windows idle for three days, and asks whether a look for a newer Claude Code is
due, which runs on a thread of its own, as does each plan's /usage every half hour. The API serves on its own thread.
tmux owns the sessions and the Remote Control servers, so restarting or upgrading the daemon never stops one.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import signal
import threading
import time
from typing import Optional

from Contracts.tmux_session import TMUX_FLOOR, tmux_version
from Host import HostError, launchagent
from Host.config import HostConfig, load
from Host.db import HostDB
from Host.devices import ensure_local
from Host.folders import Folders
from Host.ingest import Ingest, number
from Host.locks import exclusive, take
from Host.overlay import hook_runs, rc_settings_current, write_hook, write_rc_settings
from Host.pairing import Pairings
from Host.power import KeepAwake
from Host.plans import (Plans, ago, checked_by_host, expires_at, in_about, mask_email, over_ssh, sign_in_again,
                        signed_in)
from Host.release_check import ReleaseCheck
from Host.releases import version_of
from Host.servers import Servers
from Host.sessions import REVIVE_GRACE, REVIVE_UNSERVED, Sessions
from Host.tmux import HostTmux
from Host.transcripts import repair_titles
from Host.transfer import Transfer
from Host.updater import Updater
from Host.usage_probe import UsageProbe

log = logging.getLogger("relay.host")

REAP_SECONDS = 2.0
CHECK_SECONDS = 5.0
REFRESH_SECONDS = 600.0
UPDATE_SECONDS = 600.0  # how often the updater is asked whether a look for a newer Claude Code is due
EXPIRY_WARNING_DAYS = 3.0
DISK_FLOOR = 5 * 1024 ** 3
RESTART_WAIT = 30 * 60.0  # how long a restart for servers that refuse chats waits for turns under way to end
RESTART_RETRY = 300.0     # how soon such a restart that failed is tried again
# How long a release waits for background work alone, a shell Claude left running say, from when it first waited on
# some: a turn under way holds it however long (Ruling 35).
RELEASE_BACKGROUND_WAIT = 12 * 3600.0
TAILSCALE_APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
STUCK = "transfer_stuck"  # the setting: the journal Charles was told couldn't be finished, while it's still open
CANT_CONFIRM = ("Relay can't confirm it from an SSH session, as macOS keeps the login keychain from it there, and "
                "Relay Host hasn't checked it yet. Run doctor in Terminal on the mini, or look at the panel once Relay "
                "Host runs.")


class HostApp:
    """Every part of Relay Host, wired together once: the store, tmux, plans, sessions, ingest, transfer and updates.
    Every launch uses the Claude Code Relay pinned from here on, a command's as much as the daemon's. Only Relay Host
    itself, in Charles's login session as its LaunchAgent runs it, records a plan's sign-in (Plans.refresh): not a
    `command`, which may run over SSH, nor a host started by hand over SSH, where macOS keeps the login keychain from
    Claude Code. Nor does anything over SSH, a command or a host started by hand, start Relay's tmux server
    (Host.tmux.NOT_RUNNING): every program Relay starts would run under it, in the SSH session."""

    def __init__(self, cfg: HostConfig, command: bool = False):
        self.cfg = cfg.ensure()
        self.db = HostDB(cfg.db_path)
        self.tmux = HostTmux(cfg, starts_server=not over_ssh())
        self.plans = Plans(self.db, cfg, self.tmux, records_auth=not command and not over_ssh())
        self.ingest = Ingest(self.db, cfg)
        self.sessions = Sessions(self.db, cfg, self.tmux, self.plans, sync=self.ingest.poll)
        self.folders = Folders(self.db, cfg)
        self.servers = Servers(self.db, cfg, self.tmux, self.plans, self.folders)
        self.transfer = Transfer(self.db, cfg, self.sessions, self.plans, servers=self.servers, sync=self.ingest.poll)
        self.usage = UsageProbe(self.db, cfg, self.tmux, self.plans)
        self.check = ReleaseCheck(cfg, self.tmux, self.plans)
        self.updater = Updater(self.db, cfg, self.plans, self.transfer, self.check)
        self.updater.apply()
        self.pairings = Pairings(self.db)
        self.awake = KeepAwake(self.db, holds=not command)  # only Relay Host's own process holds the Mac awake
        self._probing = None
        self._updating = None
        self.stopping = threading.Event()
        self.api = None
        self.revive_grace = REVIVE_GRACE
        # When servers first refused chats, which only starting them again cures (settle_restarts): that restart's
        # wait counts from then. A release waits for a turn however long, and for background work alone from when it
        # first waited on some (_background_due), RELEASE_BACKGROUND_WAIT at most.
        self._settings_due = None
        self._background_due = None
        self._waited = None  # what a release last waited for, as the log said it: (the pin, the chats)
        self._cut = None     # the background work a release last went out over, as the log said: (the pin, the chats)
        self._restart_next = 0.0  # the soonest a restart is tried again
        now = time.monotonic()
        self._last = {"reap": 0.0, "check": 0.0, "refresh": now, "usage": now, "update": now}

    def startup(self, refresh: bool = True) -> None:
        """Everything Relay Host does as it starts, before its loop: last, unless `refresh` is False for a host that
        reads them once its API is up (serve_forever), the plans' sign-ins."""
        ensure_local(self.db, self.cfg)  # a screen on this Mac connects with it once the API is up
        self.tmux.ensure_server()
        self.folders.seed()
        self.updater.adopt()      # the pinned Claude Code, in Relay's own folder, before anything is launched
        write_hook(self.cfg)      # and the hook every chat runs: this Relay's, though rc-settings.json may not change
        self.ingest.poll()        # what the hooks spooled while the host was down
        repair_titles(self.db)    # a chat titled by an attachment's path, before titles were read without it
        self.sessions.fail_leftovers()  # a prompt the removed chat window queued is never pasted
        self.keep_settings()      # before a server starts on rc-settings.json
        self.serve_folders()      # after finishing a transfer a dead host left half done
        self.sessions.revive()    # the chat windows whose programs ended while the host was down
        self.sessions.reap()      # and a window of Relay's for a chat another program took up gives way
        if refresh:
            self.plans.refresh()

    def serve_folders(self) -> None:
        """Keep the folders served under the current plan: start the servers once there is one, take over those a move
        from the command line started, and restart one that exits. A move stops and starts the servers itself, so this
        stands aside while one holds the lock, in this process or another. With the lock held, no move runs anywhere:
        a journal still open was left by a host that died or a command cut short, and it's finished first. One that
        can't be finished never stops the servers being looked after (_recover)."""
        with exclusive(self.cfg, blocking=False) as held:
            if not held:
                return
            self._recover()
            plan = self.plans.current()
            if plan and self.servers.plan_id != plan:
                self.servers.start_all(plan)
            self.servers.check()
            self.settle_restarts()

    def _recover(self) -> bool:
        """Finish each journal a host that died or a command cut short left open (Transfer.recover). One that can't be
        finished is logged, and Charles is told once (_tell_unfinished), and the caller goes on: the next check tries
        it again. False while one stays open."""
        try:
            self.transfer.recover()
        except Exception:
            log.exception("transfer: a journal couldn't be finished; the next check tries it again")
            self._tell_unfinished()
            return False
        if self.db.setting(STUCK) is not None:
            self.db.set_setting(STUCK, None)
        return True

    def _tell_unfinished(self) -> None:
        """Tell Charles, on every screen, once for each journal, that Relay couldn't finish it. While it's open, chats
        don't come back on their own, nor are they pasted into or closed (Sessions), so he hears of it."""
        try:
            journal = next(iter(self.transfer.unfinished()), None)
            if journal is None or self.db.setting(STUCK) == journal["id"]:
                return
            label = (self.plans.get(journal["target"]) or {}).get("label") or f"Plan {journal['target']}"
            what = (f"restarting Claude Code on {label}" if (journal.get("data") or {}).get("relaunch")
                    else f"moving to {label}")
            with self.db.transaction():
                self.db.notice(f"Relay couldn't finish {what}. It tries again every few seconds, and looks after the "
                               "folders meanwhile. Relay Host's log says why.")
                self.db.set_setting(STUCK, journal["id"])
        except Exception:
            log.exception("couldn't tell Charles that a transfer's journal couldn't be finished")

    def settle_restarts(self, now: Optional[float] = None) -> None:
        """Start the folders again (a relaunch, their chats carried) for whatever needs it, once no turn is under way.
        A relaunch that fails is tried again RESTART_RETRY later.
        - A newer Claude Code Relay pinned (Updater.roll_out): the servers start again on it, however long the turns
          under way take, as the release before keeps working meanwhile (Ruling 35). Background work alone, a shell
          Claude left running say, holds it RELEASE_BACKGROUND_WAIT at most, from when it first waited on some: then
          it goes, Relay Host's log says so once, and its notice names the chats whose work it stopped (Transfer).
          Chat windows keep the Claude Code they run until their next resume.
        - Each server that refused a chat because rc-settings.json changed after it started (Servers.refusing), as a
          chat in bypass mode can change it. Relay's own bytes go back first: a server started on them takes chats
          again. One that refuses with them back started on other bytes, and only starting again cures it: until
          then each folder says it takes no new chats, so every server and chat window starts again, RESTART_WAIT at
          most after they first refused, whatever runs: a wait of its own, however long a release had waited before.
          One whose server wouldn't stop can't cure it: that folder says so, and nothing starts every folder again for
          it until the host next starts (Servers.stuck).
        When both are due, the one relaunch for the settings takes the new Claude Code out too, and when the pin can't
        go out after all, its file gone, the settings still have theirs. Skipped while another thread stops or starts
        a server, which can take a minute: the next check comes round in seconds."""
        if not self.servers.lock.acquire(blocking=False):
            return
        try:
            causes = self._restart_now(time.time() if now is None else now)
        finally:
            self.servers.lock.release()  # a relaunch takes it as it needs it
        if not causes:
            return
        try:
            result = self._relaunch(causes)
        except HostError as error:
            log.warning("the folders couldn't start again %s: %s",
                        "on the new Claude Code" if "update" in causes else "for their settings", error)
            return
        self._settings_due = self._background_due = None
        journal = self.db.get("transfers", result["id"]) if result else None
        stuck = self.servers.stuck(((journal or {}).get("data") or {}).get("stuckServers") or [])
        if stuck:  # starting every folder again can't cure them: no more of that for them until the host starts
            log.warning("the servers for %s wouldn't stop to take Relay's settings, so Relay leaves them until it "
                        "next starts", ", ".join(stuck))

    def _restart_now(self, now: float) -> set:
        """Why the folders start again now (settle_restarts): "update" for a Claude Code Relay pinned since they
        started, and "settings" for servers that refuse chats once Relay's bytes are back. Empty while nothing needs
        it, or it waits. Under Servers.lock."""
        refusing = self.servers.refusing()
        if refusing and write_rc_settings(self.cfg):
            log.warning("the servers for %s refused chats: rc-settings.json had changed, so Relay put its own back",
                        ", ".join(refusing))
            self.servers.written_back()
            refusing = self.servers.refusing()  # those started on other bytes, which only starting again cures
        if self.updater.moved_out():  # a move started everything on the new Claude Code, but for these
            self.usage.close_windows()  # each plan's idle claude starts again on it with its next reading
        update = self.updater.rollout_pending()
        if not refusing:
            self._settings_due = None  # the next refusal starts its wait afresh
        if not refusing and not update:
            self._background_due = None  # and the next release its wait for background work
            return set()
        if refusing:
            self.servers.restart_pending(refusing)
            if self._settings_due is None:
                self._settings_due = now
                log.warning("the servers for %s refuse chats with Relay's own rc-settings.json, so the folders start "
                            "again once no turn is under way", ", ".join(refusing))
        # A release restarts the servers alone, so only their chats can hold it up; a settings restart, everything.
        busy = self.sessions.under_way(servers_only=not refusing)
        if update and not refusing and busy:
            self._say_waited(list(busy))
        background = [sid for sid, held in busy.items() if held == "background"]
        if refusing or not background:
            self._background_due = None
        elif self._background_due is None:
            self._background_due = now
        if refusing:
            # Servers that refuse chats meanwhile start none, so their restart waits RESTART_WAIT at most, from when
            # they first refused, however long a release had waited before.
            waits = bool(busy) and now - self._settings_due < RESTART_WAIT
        else:
            # A release never cuts a turn: the one before keeps working (Ruling 35). Background work alone holds it
            # RELEASE_BACKGROUND_WAIT at most, from when it first waited on some.
            waits = "turn" in busy.values() or (bool(background) and
                                                now - self._background_due < RELEASE_BACKGROUND_WAIT)
        if waits or now < self._restart_next:
            return set()
        if busy and refusing:
            log.warning("turns or background work in %d chats were still under way after %.0f minutes, so the "
                        "folders start again now", len(busy), RESTART_WAIT / 60)
        elif background:
            self._say_cut(background)
        self._restart_next = now + RESTART_RETRY
        causes = {"settings"} if refusing else set()
        if update:
            causes.add("update")
        return causes

    def _say_waited(self, busy: list) -> None:
        """Say once in Relay Host's log which chats a pinned release waits for, and again only when they change."""
        waited = (self.db.setting("claude_version"), tuple(busy))
        if waited != self._waited:
            self._waited = waited
            log.info("Claude Code %s waits to go out until no turn or background work is under way in: %s",
                     waited[0], ", ".join(busy))

    def _say_cut(self, chats: list) -> None:
        """Say once in Relay Host's log that a pinned release goes out over the background work it waited
        RELEASE_BACKGROUND_WAIT for, and in which chats: its notice names them too (Transfer)."""
        cut = (self.db.setting("claude_version"), tuple(chats))
        if cut != self._cut:
            self._cut = cut
            log.warning("Claude Code %s waited %.0f hours for the background work in %s, so it goes out now and stops "
                        "it", cut[0], RELEASE_BACKGROUND_WAIT / 3600, ", ".join(chats))

    def _relaunch(self, causes: set) -> Optional[dict]:
        """Start the folders again, their chats carried: the servers alone on a newer Claude Code Relay pinned
        ("update", Updater.roll_out), and every server and chat window for rc-settings.json ("settings"), on the new
        Claude Code too when both are due. The relaunch's result, or None when nothing started again: the pin couldn't
        go out, and the settings didn't need it."""
        if "update" in causes:
            result = self.updater.roll_out(everything="settings" in causes)
            if result is not None:
                self.usage.close_windows()  # each plan's idle claude starts again on it with its next reading
                return result
        return self.transfer.relaunch(reason="settings") if "settings" in causes else None

    def keep_settings(self) -> None:
        """rc-settings.json as this Relay writes it. A server keeps the file's hash from its start and starts no chat
        once the content differs, so the file changes only while no server runs: written as it is when none does,
        else through a relaunch, which writes it once every server and chat has stopped and starts them all again,
        their chats carried, on a newer Claude Code too if one waits to go out. A journal a dead host left is finished
        first, and finishing it writes the file: while one can't be finished, the file waits for it."""
        with exclusive(self.cfg):
            if not self._recover():
                return
            if rc_settings_current(self.cfg):
                return
            if self.plans.current() is not None and self.servers.running():
                log.info("rc-settings.json changed, so Relay starts the folders again with it")
                self._relaunch({"settings", "update"} if self.updater.rollout_pending() else {"settings"})
            else:
                write_rc_settings(self.cfg)

    def revive_served(self) -> list:
        """The chats of each folder whose server ended with them still live, unseen: after a reboot, a crash, or a
        server that gave up. Once the folder's server now running has served for revive_grace (a server started
        again brings back its own recent chats first, each reporting starting), or once it has gone REVIVE_UNSERVED
        without one that serves, the rest come back in windows of their own or rest (Sessions.revive). First, what
        the server that ended left running is ended (Servers.left_over): a chat of its can run on without it, and
        one conversation never has two programs. Nothing of this is held in memory: a host started again in the
        wait, by a deploy say, waits out what's left of it."""
        due = self.servers.ended(self.revive_grace, REVIVE_UNSERVED)
        if not due:
            return []
        with exclusive(self.cfg, blocking=False) as held:
            if not held:
                return []
            due = self.servers.left_over(due)
            return self.sessions.revive(servers=due) if due else []

    def rest_ended(self) -> list:
        """The chats ended in Claude's apps, which rest once it's clear their server isn't stopping
        (Sessions.rest_ended). Skipped while another thread stops or starts a server: one Relay stops ends its chats
        first, as any server does, and where those go is the stop's to say, a move's journal or a folder's removal."""
        if not self.servers.lock.acquire(blocking=False):
            return []
        try:
            return self.sessions.rest_ended()
        finally:
            self.servers.lock.release()

    def tick(self) -> None:
        self.ingest.poll()
        self.sessions.deliver()
        self.sessions.close_notices()
        now = time.monotonic()
        if now - self._last["reap"] >= REAP_SECONDS:
            self._last["reap"] = now
            self.sessions.reap()
            self.sessions.watch_remote(reached=self.servers.reached())
        if now - self._last["check"] >= CHECK_SECONDS:
            self._last["check"] = now
            self.plans.check_statuses()
            self.awake.sync()
            self.serve_folders()
            self.revive_served()
            self.rest_ended()
            self.sessions.park_ended_in_apps()
        if now - self._last["refresh"] >= REFRESH_SECONDS:
            self._last["refresh"] = now
            self.plans.refresh()
            self.sessions.close_idle()
        if now - self._last["usage"] >= CHECK_SECONDS:
            self._last["usage"] = now
            self.probe_usage()
        if now - self._last["update"] >= UPDATE_SECONDS:
            self._last["update"] = now
            self.update_claude()

    def probe_usage(self) -> None:
        """Ask the plans whose time has come for /usage on a thread of its own: a panel can take ten seconds to
        show, and ingest and delivery wait for no one."""
        if self._probing is not None and self._probing.is_alive():
            return
        self._probing = threading.Thread(target=self._probe, name="usage-probe", daemon=True)
        self._probing.start()

    def _probe(self) -> None:
        try:
            self.usage.tick()
        except Exception:
            log.exception("usage: a step failed; it runs again next time")

    def update_claude(self) -> None:
        """Look for a newer Claude Code, once a look is due (Updater.tick), on a thread of its own: its release test
        runs for minutes, and the loop and the API wait for no one."""
        if self._updating is not None and self._updating.is_alive():
            return
        self._updating = threading.Thread(target=self._update, name="claude-update", daemon=True)
        self._updating.start()

    def _update(self) -> None:
        try:
            self.updater.tick()
        except Exception:
            log.exception("updates: a step failed; it runs again next time")

    def clear_checks(self) -> None:
        """End what a release check that a restart cut short left (ReleaseCheck.clear), on a thread of its own: it
        can take minutes when a leftover program won't stop."""
        threading.Thread(target=self.check.clear, name="release-check-clear", daemon=True).start()

    def loop(self) -> None:
        while not self.stopping.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("loop: a step failed; it runs again next time")
            self.stopping.wait(self.cfg.poll_interval)

    def start_api(self) -> None:
        """The HTTP API on its own thread (Host/api.py), on 127.0.0.1 only."""
        from Host.api import APIServer
        self.api = APIServer(self, port=self.cfg.api_port, heartbeat=self.cfg.heartbeat, poll=self.cfg.poll_interval)
        self.api.start()
        log.info("API listening on http://127.0.0.1:%s", self.api.server_address[1])

    def stop_api(self) -> None:
        if self.api is not None:
            self.api.stop()
            self.api = None

    def serve_forever(self) -> None:
        self.startup(refresh=False)
        self.clear_checks()
        self.awake.sync()
        self.start_api()
        try:
            self.plans.refresh()  # once screens can connect: each plan's `auth status` can take seconds
            self.loop()
        finally:
            self.stop_api()
            self.awake.stop()


def doctor(app: HostApp) -> list:
    """Health checks for `python3 -m Host doctor` and GET /v1/doctor (design section 6)."""
    cfg, checks = app.cfg, []

    def check(name: str, ok, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    try:
        where = cfg.claude()
    except Exception:
        where = None
    version = version_of(where)
    check("Claude Code", version, f"{version} at {where}" if version
          else "Install Claude Code, or point RELAY_CLAUDE_BIN at it.")
    try:
        found = tmux_version(cfg.tmux_bin)
        check("tmux", found >= TMUX_FLOOR, f"{found[0]}.{found[1]} at {cfg.tmux_bin}" + (
            "" if found >= TMUX_FLOOR else f": too old, Relay needs {TMUX_FLOOR[0]}.{TMUX_FLOOR[1]} or newer"))
    except Exception:
        check("tmux", False, "Install tmux 3.3 or newer: brew install tmux")
    rows = app.plans.list(refresh=True)  # Relay Host reads each sign-in afresh: a command records nothing
    if not rows:
        check("Plans", False, "Add a plan: python3 -m Host plans add <id> <label>")
    for listed in rows:
        plan_id = listed["id"]
        row = app.plans.get(plan_id)
        ok, detail, auth = _signin(app, row)
        check(f"Plan {plan_id} signed in", ok, detail)
        if ok:
            expires = expires_at(auth.get("loginExpiresAt"))
            if expires is not None:
                days = (expires - time.time()) / 86400
                check(f"Plan {plan_id} sign-in expiry", days > EXPIRY_WARNING_DAYS,
                      f"in {days:.0f} days" if days > EXPIRY_WARNING_DAYS
                      else f"expires in {max(days, 0):.1f} days: to renew it, {sign_in_again(plan_id)}")
        conflicts = app.plans.store.portable_conflicts(Path(row["config"]))
        check(f"Plan {plan_id} shared-home links", not conflicts,
              "all linked" if not conflicts else "not linked: " + ", ".join(conflicts))
    broken = hook_runs(cfg)  # every chat's hooks and status line run it
    check("Relay's hook", broken is None, str(cfg.hook_script) if broken is None
          else f"{broken} Relay Host writes it afresh when it starts: python3 -m Host install")
    free = shutil.disk_usage(cfg.host).free
    check("Disk space", free > DISK_FLOOR, f"{free / 1024 ** 3:.0f} GB free")
    plist = launchagent.plist_path(cfg)
    check("LaunchAgent", plist.exists(), str(plist) if plist.exists() else "Run python3 -m Host install")
    tailscale = shutil.which("tailscale") or (str(TAILSCALE_APP) if TAILSCALE_APP.exists() else None)
    serve = f"tailscale serve --bg --https=443 http://127.0.0.1:{cfg.api_port}"
    check("Tailscale", tailscale, f"publish the API with: {serve}" if tailscale
          else f"Install Tailscale, then run: {serve}")
    return checks


def _signin(app: HostApp, row: dict) -> tuple:
    """Doctor's check of a plan's sign-in: whether it's signed in, the detail to show, and the sign-in. Relay Host
    reads it afresh, and records it. A command goes by Relay Host's record when that says signed in. Otherwise, outside
    SSH, it reads the sign-in itself and shows it, recording nothing. Over SSH it can't: it says what Relay Host last
    saw, or that it can't tell, and never to sign it in again."""
    record = row.get("auth")
    if app.plans.records_auth:
        auth, read = record or {}, ""
    elif record and signed_in(record):
        auth, read = record, " · " + checked_by_host(record)
    elif not over_ssh():
        auth = app.plans.read_signin(row)
        read = " · " + checked_by_host(None) if not record else (
            " · read just now: Relay Host records it at its next check" if signed_in(auth) else " · read just now")
    elif record and number(record.get("checkedAt")):
        left = record["checkedAt"] + REFRESH_SECONDS - time.time()
        when = in_about(left) if left > 0 else "at its next check"
        saw = (f"Relay Host saw it signed out {ago(record['checkedAt'])}, and checks again {when}. From an SSH session "
               "Relay can't read it itself: run doctor in Terminal on the mini to see it now.")
        return False, saw, None
    else:
        return False, CANT_CONFIRM, None
    if not signed_in(auth):
        return False, f"Signed out{read}. To sign it in again, {sign_in_again(row['id'])}", None
    who = ", ".join(x for x in (mask_email(auth.get("email")), auth.get("subscriptionType")) if x)
    return True, (who or "signed in") + read, auth


def _single(cfg: HostConfig):
    """One daemon per host root: a second one exits instead of fighting the first over the port."""
    path = cfg.host / "daemon.lock"
    fd = take(path, blocking=False)
    if fd is None:
        try:
            holder = path.read_bytes()[:32].decode(errors="replace").strip() or "unknown"
        except OSError:
            holder = "unknown"
        raise HostError(f"Relay Host is already running (pid {holder}).", 409)
    os.ftruncate(fd, 0)
    os.pwrite(fd, str(os.getpid()).encode(), 0)
    return fd


def run(cfg: Optional[HostConfig] = None) -> int:
    cfg = (cfg or load()).ensure()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    lock = _single(cfg)
    try:
        app = HostApp(cfg)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: app.stopping.set())
        log.info("Relay Host starting: host %s, tmux socket %s, port %s", cfg.host, cfg.socket, cfg.api_port)
        app.serve_forever()
        log.info("Relay Host stopped; tmux keeps the sessions running")
        return 0
    finally:
        os.close(lock)
