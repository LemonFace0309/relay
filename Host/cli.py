"""python3 -m Host <command>: Relay Host from a terminal on the mini.

Commands work on the host's store and tmux server directly, so they work with the daemon up or down, and each but
`serve` writes what it does to Relay Host's log, host.log, its lines marked with the command. Over SSH, a
command that needs Relay's tmux server refuses to start it (Host.tmux.NOT_RUNNING), and so does `serve`: every program
Relay starts would run under it, in the SSH login, where Claude Code can't reach the Keychain. In the mini's GUI
session (Terminal, or Screen Sharing) a command starts it if it must. Once the LaunchAgent runs, tmux is already up, and every command is
fine over SSH: none records a plan's sign-in, which an SSH session reads as signed
out, and nor does `serve` started over SSH. They show Relay Host's record, with when it last checked (Plans.refresh,
Ruling 30).
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import sys
import time
from typing import Optional
import uuid

from Host import HostError, launchagent
from Host.config import HostConfig, load
from Host.db import session_object
from Host.plans import checked_by_host

USAGE = """usage: python3 -m Host <command>

  serve                          run the host (the LaunchAgent runs this)
  plans                          list the plans, their sign-in and usage
  plans add <id> <label>         add a plan: one Claude subscription
  plans login <id>               sign a plan in: open the link it prints, then paste the code here
  ls                             list the sessions and their states
  watch                          see what Relay is doing, live, and watch a chat or a server read-only
  attach <id>                    open a session's terminal (tmux: detach with Ctrl-b d)
  resume <id>                    bring a session back in Remote Control, in a window of its own
  transfer <plan>                move every session to another plan
  claude check                   try Claude Code's latest release now, and use it if it passes
  claude use <version>           use a Claude Code version Relay keeps, such as the one before
  pair <device>                  pair a screen and print its token
  pair --link                    print a one-time link that pairs another Mac's Relay
  doctor                         check the host's health
  install                        install and start the LaunchAgent (on the mini)
  uninstall                      stop Relay Host and its chats, and keep it from starting at login
"""


def _logging_to_host(cfg: HostConfig, command: str):
    """Write what the command does to Relay Host's own log, host.log, as the daemon writes what it does there, each line
    marked as the command line's: a move from a terminal is told with the moves from the panel. Its warnings still
    reach the terminal too. What stops it, once the command is done."""
    logger = logging.getLogger("relay.host")
    cfg.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    to_log = logging.FileHandler(cfg.logs / "host.log", delay=True)
    to_log.setFormatter(logging.Formatter(f"%(asctime)s %(levelname)s %(name)s [python3 -m Host {command}] "
                                          "%(message)s"))
    to_terminal = logging.StreamHandler(sys.stderr)
    to_terminal.setLevel(logging.WARNING)
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(to_log)
    logger.addHandler(to_terminal)

    def stop() -> None:
        logger.removeHandler(to_log)
        logger.removeHandler(to_terminal)
        logger.setLevel(level)
        to_log.close()
    return stop


def _app(cfg: HostConfig):
    from Host.daemon import HostApp
    return HostApp(cfg, command=True)


def _starting(cfg: HostConfig):
    """The app for a command that starts programs, once Relay's tmux server is up: over SSH, only once Relay Host has
    started it (Host.tmux.NOT_RUNNING), before anything else is done."""
    app = _app(cfg)
    app.tmux.ensure_server()
    return app


def _shown(screen: Optional[str], code: str) -> list:
    """The lines of a login window's screen a sign-in command prints: what its program wrote, never tmux's note that it
    ended, nor a line holding the pasted code."""
    from Host.servers import DEAD
    return [line.strip() for line in (screen or "").splitlines()
            if line.strip() and not DEAD.match(line.strip()) and not (code and code in line)]


def _usage(limits) -> str:
    if not isinstance(limits, dict):
        return "-"
    parts = []
    for key, name in (("fiveHour", "5h"), ("sevenDay", "7d")):
        window = limits.get(key)
        parts.append(f"{name} {window['usedPercentage']:.0f}%" if isinstance(window, dict) else f"{name} ?")
    return " · ".join(parts)


def _session(app, prefix: str) -> dict:
    rows = [r for r in app.db.rows("sessions", "archived = 0") if r["id"].startswith(prefix)] if prefix else []
    if not rows:
        raise HostError(f"No session starts with {prefix!r}. See them with: python3 -m Host ls", 404)
    if len(rows) > 1:
        raise HostError(f"More than one session starts with {prefix!r}. Use more of the ID.", 409)
    return rows[0]


def serve(cfg, args, out, stdin) -> int:
    from Host import daemon
    return daemon.run(cfg)


def plans(cfg, args, out, stdin) -> int:
    login = len(args) == 2 and args[0] == "login"
    app = _starting(cfg) if login else _app(cfg)
    if not args:
        rows = app.plans.list(refresh=False)  # as Relay Host recorded them
        if not rows:
            out.write("No plans yet. Add one with: python3 -m Host plans add <id> <label>\n")
            return 0
        for row in rows:
            recorded = app.plans.get(row["id"])
            plan = app.plans.plan_object(recorded)
            who = plan["emailMasked"] or "-"
            out.write(f"{'*' if row['current'] else ' '} {row['id']:<10} {row['label'] or '':<20} "
                      f"{plan['status']:<11} {who:<24} {_usage(row['usage'])} · {checked_by_host(recorded['auth'])}\n")
        return 0
    if args[0] == "add" and len(args) >= 2:
        path = app.plans.add(args[1], " ".join(args[2:]) or args[1])
        out.write(f"Added plan {args[1]} at {path}\nSign it in with: python3 -m Host plans login {args[1]}\n")
        return 0
    if login:
        plan_id = args[1]
        url = app.plans.signin_start(plan_id)
        out.write(f"Open this link on any device and sign in to the Claude account for plan {plan_id}:\n\n"
                  f"  {url}\n\n"
                  "If the page shows a code, paste it here and press Return. "
                  "If it says you're signed in, just press Return.\n> ")
        out.flush()
        code = stdin.readline().strip()
        status = app.plans.signin_code(plan_id, code) if code else app.plans.signin_status(plan_id)
        later = "Relay Host checks it within 10 minutes, and the panel and python3 -m Host plans show it then.\n"
        if not status["confirmed"]:
            said = _shown(status["screen"], code)
            ending = (" Claude Code hadn't finished yet." if status["running"]
                      else f" Claude Code said: {said[-1]}" if said else "")
            out.write("Relay can't confirm the sign-in from an SSH session, as macOS keeps the login keychain from it "
                      "there." + ending + "\n" + later)
            return 1
        if status["signedIn"]:
            plan = status["plan"]
            out.write(f"Plan {plan_id} is signed in as {plan['emailMasked']} ({plan['subscription']}). " + later)
            return 0
        shown = _shown(status["screen"], code)
        out.write(f"Plan {plan_id} isn't signed in yet.\n" + "".join(f"{line}\n" for line in shown))
        return 1
    out.write(USAGE)
    return 2


def ls(cfg, args, out, stdin) -> int:
    app = _app(cfg)
    rows = [session_object(r) for r in app.db.rows("sessions", "archived = 0", order="created")]
    if not rows:
        out.write("No sessions yet. Start a chat from Claude's apps, in a folder Relay serves.\n")
        return 0
    width = max(len(r["id"]) for r in rows)
    out.write(f"{'ID':<{width}}  {'STATE':<10} {'PLAN':<8} {'PROJECT':<16} TITLE\n")
    for r in rows:
        out.write(f"{r['id']:<{width}}  {r['state'] or '-':<10} {r['plan'] or '-':<8} {r['project'] or '-':<16} "
                  f"{r['title'] or '-'}\n")
    return 0


def watch(cfg, args, out, stdin) -> int:
    from Host.watch import main as live
    return live(cfg, args, out, stdin)


def attach(cfg, args, out, stdin) -> int:
    if len(args) != 1:
        out.write("usage: python3 -m Host attach <id>\n")
        return 2
    app = _app(cfg)
    row = _session(app, args[0])
    if app.tmux.window(row["id"]) is None:
        if row.get("remote") == "server" and app.sessions.running(row):  # a resume would be refused: it runs
            folder = session_object(row)["project"]
            out.write(f"This chat runs in the Remote Control server for {folder or 'its folder'}, with no terminal of "
                      "its own. Open it in Claude's apps.\n")
            return 1
        out.write(f"This session is {row['state']} with no terminal. Start it with: "
                  f"python3 -m Host resume {row['id'][:8]}\n")
        return 1
    argv = [cfg.tmux_bin, "-L", cfg.socket, "attach-session", "-t", f"{cfg.tmux_session}:{row['id']}"]
    out.flush()
    os.execvp(argv[0], argv)
    return 0


def resume(cfg, args, out, stdin) -> int:
    if len(args) != 1:
        out.write("usage: python3 -m Host resume <id>\n")
        return 2
    app = _app(cfg)
    row = _session(app, args[0])  # an unknown ID is said before Relay's tmux server is started for it
    app.tmux.ensure_server()  # over SSH, only once Relay Host has started it
    app.sessions.resume(row["id"])
    out.write(f"Started {row['id']} again on plan {app.db.get('sessions', row['id'])['plan']}.\n")
    return 0


def transfer(cfg, args, out, stdin) -> int:
    if len(args) != 1:
        out.write("usage: python3 -m Host transfer <plan>\n")
        return 2
    app = _starting(cfg)  # before anything stops
    before = app.db.last_seq()
    result = app.transfer.run(args[0])
    for event in app.db.events_after(before, 100000):  # every host-wide notice since the move began, in order
        if event["type"] == "notice" and event["session"] is None:
            out.write(event["data"]["text"] + "\n")
    out.write(f"{len(result['moved'])} session(s) moved, {len(result['failed'])} couldn't move.\n")
    return 0 if result["phase"] == "done" else 1


def claude(cfg, args, out, stdin) -> int:
    if args == ["check"]:
        app = _starting(cfg)
        out.write("Checking Claude Code's latest release. This can take a few minutes.\n")
        out.flush()
        before = app.updater.status()["version"]
        status = app.updater.check_now()
        out.write(_checked(status, before) + "\n")
        return 0 if status["result"] in ("passed", "current") else 1
    if len(args) == 2 and args[0] == "use":
        app = _app(cfg)
        if app.updater.status()["version"] == args[1]:
            out.write(f"Relay uses Claude Code {args[1]} already.\n")
            return 0
        app.updater.use(args[1])
        out.write(f"Relay uses Claude Code {args[1]} now. The folders start again on it once no reply is under "
                  "way.\n")
        return 0
    out.write("usage: python3 -m Host claude check\n       python3 -m Host claude use <version>\n")
    return 2


def _checked(status: dict, before: str) -> str:
    """How `claude check` went, for the terminal."""
    version, candidate, detail = status["version"], status["candidate"], status["detail"]
    if status["result"] == "current":
        return f"Relay uses Claude Code {version}, and no newer release is out."
    if status["result"] == "passed":
        use = ("Relay uses it already." if before == version else
               "Relay uses it now, and the folders start again on it once no reply is under way.")
        return f"Claude Code {candidate} passed Relay's checks. {detail} {use}"
    if status["result"] == "failed":
        return (f"Claude Code {candidate} didn't pass Relay's checks at the {status['step']} step: {detail} "
                f"Relay stays on {version}.")
    return detail


def pair(cfg, args, out, stdin) -> int:
    if args == ["--link"]:
        from Host import access
        from Host.pairing import PAIRING_SECONDS
        app = _app(cfg)
        reach = access.status(cfg.api_port)
        if reach["state"] != "on":
            out.write("Another Mac reaches this one over Tailscale, which doesn't publish Relay Host yet. "
                      + (reach["detail"] or "") + "\n")
            if reach["state"] == "ready":
                out.write("Publish it with Turn on in Relay's settings on this Mac, or run: tailscale serve --bg "
                          f"--https=443 http://127.0.0.1:{cfg.api_port}\n")
            return 1
        made = app.pairings.create(reach["address"], access.machine()["name"])
        out.write(f"Open this link on the Mac to pair, or paste it into Relay there. It works once, for "
                  f"{PAIRING_SECONDS / 60:.0f} minutes:\n\n    {made['link']}\n")
        return 0
    name = " ".join(args).strip()
    if not name or len(name) > 60:
        out.write("usage: python3 -m Host pair <device name>\n")
        return 2
    app = _app(cfg)
    token = secrets.token_urlsafe(32)
    app.db.upsert("devices", {"id": str(uuid.uuid4()), "name": name, "created": time.time(), "last_seen": None,
                              "token_hash": hashlib.sha256(token.encode()).hexdigest()})
    out.write(f"Paired {name}. Its token, shown only this once:\n\n    {token}\n\n"
              "In Relay for Mac, enter the host's address and this token.\n")
    return 0


def doctor(cfg, args, out, stdin) -> int:
    from Host.daemon import doctor as checks
    results = checks(_app(cfg))
    for check in results:
        out.write(f"{'ok' if check['ok'] else 'FAIL':<4} {check['name']} · {check['detail']}\n")
    return 0 if all(c["ok"] for c in results) else 1


def uninstall(cfg, args, out, stdin) -> int:
    had = launchagent.uninstall(cfg)
    from Contracts.tmux_session import Tmux
    Tmux(socket=cfg.socket, binary=cfg.tmux_bin).kill_server()  # its servers and chats end with it
    out.write(("Stopped Relay Host and removed its LaunchAgent." if had else "Relay Host wasn't installed.")
              + f" Its accounts and records stay in {cfg.host.parent}, for when it's installed again.\n")
    return 0


def install(cfg, args, out, stdin) -> int:
    path = launchagent.install(cfg)
    out.write(f"Installed and started {path}\n"
              f"Logs: {cfg.logs / 'host.log'}\n"
              f"Publish the API to your tailnet: tailscale serve --bg --https=443 http://127.0.0.1:{cfg.api_port}\n")
    return 0


COMMANDS = {"serve": serve, "plans": plans, "ls": ls, "watch": watch, "attach": attach, "resume": resume,
            "transfer": transfer, "claude": claude, "pair": pair, "doctor": doctor, "install": install,
            "uninstall": uninstall}


def main(argv: list, cfg: Optional[HostConfig] = None, out=None, stdin=None) -> int:
    out = out or sys.stdout
    stdin = stdin or sys.stdin
    if not argv or argv[0] in ("-h", "--help", "help"):
        out.write(USAGE)
        return 0 if argv else 2
    handler = COMMANDS.get(argv[0])
    if handler is None:
        out.write(f"Unknown command: {argv[0]}\n\n{USAGE}")
        return 2
    cfg = cfg or load()
    # serve logs as the daemon, and watch, which changes nothing, writes nothing there, nor over its screen
    stop_logging = _logging_to_host(cfg, argv[0]) if handler not in (serve, watch) else None
    try:
        return handler(cfg, argv[1:], out, stdin)
    except HostError as error:
        out.write(f"{error}\n")
        return 1
    finally:
        if stop_logging is not None:
            stop_logging()
