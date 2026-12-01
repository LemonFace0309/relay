"""Plans: the Claude subscriptions Relay runs sessions on, one at a time.

Each plan is a folder under <store>/profiles used as its CLAUDE_CONFIG_DIR, whose shared entries link to the one
Claude home (Host.store's Store.prepare_profile). Sign-in is Claude Code's own `claude auth login
--claudeai`, run in a tmux window; Relay reads the link it prints and pastes back the code, and never reads, copies
or moves a sign-in token.

Only Relay Host's own process records who each plan is signed in as (refresh): it runs in Charles's login session,
where Claude Code can read the login keychain. A command may run in a plain SSH session, where macOS keeps that
keychain from Claude Code, which then says every plan is signed out (Ruling 30). So a command shows Relay Host's
record, reads a sign-in itself only outside SSH, and records nothing.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import logging
import os
from pathlib import Path
import re
import string
import subprocess
import threading
import time
from typing import Optional

from Contracts.claude import clean_env_command, plan_env
from Host import HostError, access
from Host.config import HostConfig
from Host.db import HostDB
from Host.folders import login_window, usage_window
from Host.ingest import is_limited, number, parse_iso
from Host.store import Store, atomic_json, identifier, read_object, user_config_lock
from Host.tmux import HostTmux

log = logging.getLogger("relay.host")

LABEL_LIMIT = 40  # the most characters of an account's name a rename takes
COOLDOWN_SECONDS = 120.0  # a plan a transfer just failed to reach is skipped this long
# What each plan's .claude.json says, so that nothing Claude Code asks stands between Relay and a chat: onboarding is
# done, and a resumed conversation isn't met by "Resume this conversation?" or the offers Claude Code 2.1.330 shows
# with it, as when you choose not to be asked again. Relay's Enter would answer them, and its words be lost.
PLAN_SETTINGS = {"hasCompletedOnboarding": True, "resumeReturnDismissed": True}
SIGNIN_SECONDS = 30.0
CODE_SECONDS = 20.0
SUBSCRIPTION_LOGIN = "claude.ai"
AUTH_FIELDS = ("loggedIn", "authMethod", "email", "subscriptionType", "loginExpiresAt", "error")
URL = re.compile(r"https://[^\s\"'<>]+")


def mask_email(email) -> Optional[str]:
    if not isinstance(email, str) or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return local[:2] + "•••@" + domain


def expires_at(value) -> Optional[float]:
    """loginExpiresAt as Unix seconds. Claude Code 2.1.330 reports an ISO time such as 2026-12-18T19:35:26.664Z."""
    if number(value):
        return float(value) / 1000 if value > 1e11 else float(value)
    return parse_iso(value)


def over_ssh() -> bool:
    """Whether this process runs in a plain SSH session, where macOS keeps the login keychain from Claude Code."""
    return bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))


def plural(count: float, word: str) -> str:
    """A whole count and the word, plural unless it's one: 1 minute, 4 minutes."""
    return f"{count:.0f} {word}{'' if count == 1 else 's'}"


def in_about(seconds: float) -> str:
    """How soon it is, in whole minutes rounded up: in about 1 minute, in about 4 minutes."""
    return f"in about {plural(-(-seconds // 60), 'minute')}"


def ago(at: float, now: Optional[float] = None) -> str:
    """How long ago it was: just now, 1 minute ago, 4 minutes ago, 2 hours ago, 3 days ago."""
    elapsed = max(0.0, (time.time() if now is None else now) - at)
    for unit, seconds in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if elapsed >= seconds:
            return f"{plural(int(elapsed // seconds), unit)} ago"
    return "just now"


def sign_in_again(plan_id: str) -> str:
    """How Charles signs a plan in again, to end a sentence with: in the panel, or the command on the mini, whole, to
    copy. Adding the plan again would make another plan, and leave this one signed out."""
    return (f"choose Sign in again… on the plan in Relay for Mac, or run on {access.where()}: python3 -m Host plans login "
            f"{plan_id}")


def checked_by_host(auth, now: Optional[float] = None) -> str:
    """When Relay Host last read the sign-in it recorded: checked by Relay Host 4 minutes ago."""
    at = auth.get("checkedAt") if isinstance(auth, dict) else None
    return f"checked by Relay Host {ago(at, now)}" if number(at) else "not checked by Relay Host yet"


def signed_in(auth) -> bool:
    """Signed in with a Claude subscription. Another kind of login can't report usage, so it doesn't count."""
    return (isinstance(auth, dict) and auth.get("loggedIn") is True
            and auth.get("authMethod") in (None, SUBSCRIPTION_LOGIN))


def claude_command(cfg: HostConfig, plan_dir: Path, args: list, extra_env: Optional[dict] = None,
                   binary: Optional[str] = None) -> list:
    """claude under a plan's folder, with a clean environment: `env -i` keeps only what Contracts.claude allows. The
    binary is the pinned one (cfg.claude), or `binary`: a release on trial (Host.release_check). HostError (500) when
    there's no Claude Code to run."""
    binary = binary or cfg.claude()
    env = plan_env(Path(plan_dir))
    env.update(extra_env or {})
    return clean_env_command(env, binary, args)


def pick_url(text: str) -> Optional[str]:
    """The sign-in link on a login window's screen: the last https link with oauth or authorize in it."""
    found = [u.rstrip(".,;:)]") for u in URL.findall(text)]
    links = [u for u in found if "oauth" in u or "authorize" in u]
    return links[-1] if links else None


class Plans:
    def __init__(self, db: HostDB, cfg: HostConfig, tmux: Optional[HostTmux] = None, records_auth: bool = True):
        self.db = db
        self.cfg = cfg
        self.tmux = tmux or HostTmux(cfg)
        self.records_auth = records_auth  # Relay Host's own process: a command's is False
        self.store = Store(root=cfg.store_root, default=cfg.shared_home)
        self._creating = threading.Lock()  # two adds at once never pick the same ID

    # Rows

    def rows(self) -> list:
        return self.db.rows("plans", order="priority, id")

    def get(self, plan_id: str) -> Optional[dict]:
        return self.db.get("plans", plan_id) if isinstance(plan_id, str) else None

    def require(self, plan_id: str) -> dict:
        row = self.get(plan_id)
        if row is None:
            raise HostError(f"There's no plan {plan_id}.", 404)
        return row

    def add(self, plan_id: str, label: str) -> Path:
        """A plan folder linked to the shared home. A new plan comes last in priority; adding it again keeps it.
        HostError (400) for an ID that can't name a folder, and (409) for a folder that holds entries of its own."""
        identifier(plan_id)
        label = (label or plan_id).strip()[:60] or plan_id
        path = self.store.prepare_profile(plan_id)
        self.configure(path)
        with self.db.transaction():
            row = self.get(plan_id)
            if row is None:
                last = max((r.get("priority") or 0 for r in self.rows()), default=-1)
                self.db.upsert("plans", {"id": plan_id, "label": label, "priority": last + 1, "config": str(path),
                                         "usage": None, "status": None, "cooldown_until": None, "auth": None})
            else:
                self.db.upsert("plans", {"id": plan_id, "label": label, "config": str(path)})
            if self.get(self.db.setting("current_plan")) is None:
                self.db.set_setting("current_plan", plan_id)
            self.emit(plan_id)
        return path

    def rename(self, plan_id: str, label) -> dict:
        """Give a plan another name, and every screen the plan as it is now. Nothing else of the plan changes.
        HostError: 404 for an unknown plan, 400 for a name of no characters or over LABEL_LIMIT, 409 for one another
        plan has (compared trimmed, ignoring case; a plan's own name in another case is its own to change)."""
        with self.db.transaction():
            self.require(plan_id)
            name = label.strip() if isinstance(label, str) else ""
            if not name:
                raise HostError("Give the account a name.", 400)
            if len(name) > LABEL_LIMIT:
                raise HostError(f"A name can be up to {LABEL_LIMIT} characters.", 400)
            if any(row["id"] != plan_id and (row.get("label") or "").strip().casefold() == name.casefold()
                   for row in self.rows()):
                raise HostError(f"Another account is already called {name}.", 409)
            self.db.update("plans", {"id": plan_id, "label": name})
            self.emit(plan_id)
        return self.plan_object(self.require(plan_id))

    def create(self, label: str) -> str:
        """A new plan named label, under the first of a, b, c… that's free. Returns the ID it got."""
        with self._creating:
            plan_id = self.free_id()
            self.add(plan_id, label)
        return plan_id

    def free_id(self) -> str:
        # A folder left by an earlier plan still holds that plan's sign-in, so its ID isn't reused.
        taken = {row["id"] for row in self.rows()}
        names = itertools.chain(string.ascii_lowercase, (f"plan{n}" for n in itertools.count(27)))
        return next(n for n in names if n not in taken and not self.cfg.plan_dir(n).exists())

    # Sign-in state

    def auth_status(self, plan_dir: Path) -> dict:
        try:
            result = subprocess.run(claude_command(self.cfg, plan_dir, ["auth", "status", "--json"]),
                                    capture_output=True, text=True, timeout=20)
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                raise ValueError("auth status did not return an object")
            return data
        except Exception as error:  # any failure means the sign-in can't be confirmed
            return {"loggedIn": False, "error": f"{type(error).__name__}: {error}"[:300]}

    def refresh(self, plan_id: Optional[str] = None) -> None:
        """Ask Claude Code who each plan is signed in as, and record it. Only the fields Relay shows are kept. Only
        Relay Host's own process records: in a command this does nothing, as one over SSH would read every plan as
        signed out. A read that fails, as `auth status` timing out on a busy mini or printing something that isn't
        JSON, says nothing of the sign-in: the last record read stands, with when it was read (checkedAt), and the
        failure is noted beside it (error, errorAt) until a read works again. Each plan's is read side by side, as
        `auth status` can take seconds, and recorded one after another, in order, on this thread."""
        if not self.records_auth:
            return
        rows = [self.require(plan_id)] if plan_id else self.rows()
        with ThreadPoolExecutor(max_workers=max(1, len(rows))) as pool:
            reads = [pool.submit(self.read_signin, row) for row in rows]
            for row, read in zip(rows, reads):
                auth, old, now = read.result(), row.get("auth") or {}, time.time()
                if "error" in auth:
                    log.warning("couldn't read plan %s's sign-in, so its last one stands: %s", row["id"], auth["error"])
                    kept = {k: v for k, v in old.items() if k not in ("error", "errorAt")} or {"loggedIn": False}
                    auth = dict(kept, error=auth["error"], errorAt=now)
                else:
                    auth = dict(auth, checkedAt=now)
                if not self.db.update("plans", {"id": row["id"], "auth": auth}):
                    continue  # removed while its sign-in was read: it stays gone
                if any(old.get(k) != auth.get(k) for k in AUTH_FIELDS):
                    self.emit(row["id"])
        self.check_statuses()

    def read_signin(self, row: dict) -> dict:
        """The plan's sign-in as Claude Code reports it to this process now, the fields Relay shows. Over SSH, macOS
        keeps the login keychain from it, and it says the plan is signed out whatever the truth."""
        raw = self.auth_status(Path(row["config"]))
        return {k: raw.get(k) for k in AUTH_FIELDS if k in raw}

    def list(self, refresh: bool = True) -> list:
        """Each plan with its sign-in from `claude auth status --json`."""
        if refresh:
            self.refresh()
        current = self.current()
        listed = []
        for row in self.rows():
            auth = row.get("auth") or {}
            listed.append({"id": row["id"], "label": row.get("label"), "priority": row.get("priority"),
                           "dir": row.get("config"), "current": row["id"] == current,
                           "loggedIn": auth.get("loggedIn") is True, "email": auth.get("email"),
                           "subscriptionType": auth.get("subscriptionType"),
                           "loginExpiresAt": auth.get("loginExpiresAt"), "status": self.status(row),
                           "usage": row.get("usage")})
        return listed

    # The current plan

    def current(self) -> Optional[str]:
        plan_id = self.db.setting("current_plan")
        if plan_id and self.get(plan_id) is not None:
            return plan_id
        rows = self.rows()
        return rows[0]["id"] if rows else None

    def set_current(self, plan_id: str) -> None:
        self.require(plan_id)
        with self.db.transaction():
            old = self.current()
            self.db.set_setting("current_plan", plan_id)
            if old != plan_id:
                if old:
                    self.emit(old)
                self.emit(plan_id)

    # Status

    def status(self, row: dict, now: Optional[float] = None) -> str:
        now = time.time() if now is None else now
        if not signed_in(row.get("auth")):
            return "signed_out"
        if is_limited(row.get("usage"), now):
            return "limited"
        if number(row.get("cooldown_until")) and row["cooldown_until"] > now:
            return "cooling"
        return "ok"

    def no_room(self, row: dict, now: Optional[float] = None) -> Optional[str]:
        """What keeps chats from carrying on under the plan, as a move asks before anything stops: "signed_out",
        "expired" for a sign-in past its time (Claude Code can still say it's logged in), or "limited". None when
        nothing does: a plan cooling after a move to it failed takes them, as that's Charles's call."""
        now = time.time() if now is None else now
        status = self.status(row, now)
        if status == "signed_out":
            return "signed_out"
        expires = expires_at((row.get("auth") or {}).get("loginExpiresAt"))
        if expires is not None and expires <= now:
            return "expired"
        return "limited" if status == "limited" else None

    def plan_object(self, row: dict, now: Optional[float] = None, current: Optional[str] = None) -> dict:
        auth = row.get("auth") or {}
        current = self.current() if current is None else current
        return {"id": row["id"], "label": row.get("label"), "priority": row.get("priority"),
                "current": row["id"] == current, "signedIn": signed_in(auth),
                "emailMasked": mask_email(auth.get("email")), "subscription": auth.get("subscriptionType"),
                "status": self.status(row, now), "loginExpiresAt": expires_at(auth.get("loginExpiresAt")),
                "usage": row.get("usage")}

    def objects(self) -> list:
        current = self.current()
        return [self.plan_object(row, current=current) for row in self.rows()]

    def emit(self, plan_id: str) -> None:
        """Store a plan.status event with the plan as it is now. A plan removed meanwhile has none."""
        row = self.get(plan_id)
        if row is None:
            return
        plan = self.plan_object(row)
        self.db.update("plans", {"id": plan_id, "status": plan["status"]})
        self.db.add_event(None, "plan.status", {"plan": plan})

    def check_statuses(self, now: Optional[float] = None) -> list:
        """Announce each plan whose status changed with time: a window reset, a cooldown ended."""
        changed = []
        for row in self.rows():
            if self.status(row, now) != row.get("status"):
                self.emit(row["id"])
                changed.append(row["id"])
        return changed

    # Removing

    def remove(self, plan_id: str) -> None:
        """Forget a plan that's no longer wanted, as one added by mistake or a subscription that ended: never the
        current plan, which everything runs on. Its sign-in and usage windows close, Claude Code's own `claude auth
        logout` signs its folder out, and its row goes, with a plan.removed event. The folder stays, so its ID is never
        given to another plan (free_id): a sign-in that logout couldn't remove would come back under it. Nothing else
        writes a plan's row back once it's gone (HostDB.update)."""
        row = self.require(plan_id)
        if plan_id == self.current():
            raise HostError(f"Everything runs on {row.get('label') or plan_id} now. Switch to another account before "
                            "removing it.", 409)
        for window in (login_window(plan_id), usage_window(plan_id)):
            try:
                self.tmux.kill_window(window)
            except Exception:  # no tmux server, as over SSH before the host runs: no window to close
                pass
        try:
            subprocess.run(claude_command(self.cfg, Path(row["config"]), ["auth", "logout"]), capture_output=True,
                           text=True, timeout=SIGNIN_SECONDS)
        except Exception as error:  # the row goes all the same: the folder, kept, holds whatever is left
            log.warning("couldn't sign plan %s's folder out as it was removed: %s", plan_id, error)
        with self.db.transaction():
            self.db.delete("plans", plan_id)
            self.db.add_event(None, "plan.removed", {"plan": plan_id})
        log.info("removed plan %s (%s); its folder stays, so its ID isn't used again", plan_id, row.get("label"))

    def cool(self, plan_id: str, seconds: float = COOLDOWN_SECONDS) -> None:
        self.db.update("plans", {"id": plan_id, "cooldown_until": time.time() + seconds})
        self.check_statuses()

    # Trust

    def trust(self, plan_dir: Path, project: Path) -> None:
        """Mark the project trusted in the plan's .claude.json, as Contracts.sandbox.seed_trust does, with the plan's
        own settings (configure)."""
        self.configure(plan_dir, project)

    def configure(self, plan_dir: Path, project: Optional[Path] = None) -> None:
        """Set PLAN_SETTINGS in the plan's .claude.json, and trust the project if one is given, under Claude Code's own
        config lock (Host.store.user_config_lock) so a running claude's write is never lost. HostError (409) when the
        lock or the file stands in the way."""
        config = Path(plan_dir) / ".claude.json"
        key = str(Path(project).resolve()) if project is not None else None
        with user_config_lock(config) as verify:
            data, original = read_object(config)
            projects = data.get("projects", {})
            if not isinstance(projects, dict):
                raise HostError(f"{config} has an unexpected projects entry. It was left as it is.", 409)
            trusted = key is None or (projects.get(key) or {}).get("hasTrustDialogAccepted") is True
            if trusted and all(data.get(name) == value for name, value in PLAN_SETTINGS.items()):
                return
            if key is not None:
                data["projects"] = projects
                projects.setdefault(key, {})["hasTrustDialogAccepted"] = True
            data.update(PLAN_SETTINGS)

            def before_replace():
                verify()
                if read_object(config)[1] != original:
                    raise HostError("Claude saved its configuration at the same moment. Try again.", 409)
            atomic_json(config, data, before_replace=before_replace)

    # Signing in

    def signin_start(self, plan_id: str, timeout: float = SIGNIN_SECONDS) -> str:
        """Run `claude auth login --claudeai` for the plan in tmux window login-<plan>, and return its link."""
        row = self.require(plan_id)
        window = login_window(plan_id)
        self.tmux.ensure_server()
        if self.tmux.window(window) is not None:
            self.tmux.stop(window)
            self.tmux.kill_window(window)
        plan_dir = Path(row["config"])
        self.tmux.start(window, claude_command(self.cfg, plan_dir, ["auth", "login", "--claudeai"]), plan_dir)
        deadline = time.monotonic() + timeout
        seen = None
        while True:
            url = pick_url(self.tmux.capture(window, lines=500, join=True))
            if url and url == seen:  # the same link twice in a row, so it wasn't caught half drawn
                return url
            seen = url
            if url is None and self.tmux.pane_dead(window):
                tail = self.tmux.capture(window, lines=20).strip()[-300:]
                raise HostError(f"Claude Code's sign-in ended before it showed a link: {tail}", 502)
            if time.monotonic() >= deadline:
                raise HostError(f"Claude Code didn't show a sign-in link within {timeout:.0f} seconds.", 504)
            time.sleep(0.1)

    def signin_code(self, plan_id: str, code: str, timeout: float = CODE_SECONDS) -> dict:
        """Paste the code from the browser into the plan's login window, and report how the sign-in went."""
        self.require(plan_id)
        window = login_window(plan_id)
        code = (code or "").strip()
        if not code or len(code) > 1000 or any(ord(c) < 32 for c in code):
            raise HostError("That code doesn't look right. Copy it from the browser and paste it again.", 400)
        if not self.tmux.alive(window):
            raise HostError(f"This sign-in has ended. For a new link, {sign_in_again(plan_id)}", 409)
        self.tmux.paste(window, code)
        self.tmux.enter(window)
        deadline = time.monotonic() + timeout
        while self.tmux.alive(window) and time.monotonic() < deadline:
            time.sleep(0.1)
        status = self.signin_status(plan_id)
        if (status["signedIn"] or not status["confirmed"]) and not status["running"]:
            self.tmux.kill_window(window)  # its screen still shows the pasted code
        return status

    def signin_status(self, plan_id: str) -> dict:
        """How the plan's sign-in stands, read afresh: by Relay Host, which records it, or by a command, which only
        shows it. Over SSH a command can't read it: `confirmed` is False, and the plan is as Relay Host recorded it."""
        row = self.require(plan_id)
        confirmed = self.records_auth or not over_ssh()
        if self.records_auth:
            self.refresh(plan_id)
            row = self.require(plan_id)
        elif confirmed:
            row = dict(row, auth=self.read_signin(row))
        plan = self.plan_object(row)
        window = login_window(plan_id)
        screen = None
        if self.tmux.window(window) is not None:
            try:
                screen = self.tmux.capture(window, lines=40).strip()[-600:]
            except Exception:
                screen = None
        return {"plan": plan, "signedIn": plan["signedIn"], "confirmed": confirmed, "running": self.tmux.alive(window),
                "screen": screen}
