"""Test helpers for Relay Host: a fake `claude`, a throwaway host layout, and a private tmux server per test.

The fake never contacts a service. Every run appends {kind, argv, env, cwd, pid} to claude-calls.jsonl beside it.
- `--version` prints 2.1.330.
- `auth status --json` prints <plan>/fake-auth.json, or signed out. With fake-mode.json's {"over_ssh": true} it
  prints signed out whatever the plan's sign-in, as Claude Code does in a plain SSH session, where macOS keeps the
  login keychain from it, and with {"auth_fails": true} it prints an error that isn't JSON and exits 1.
- `auth login --claudeai` prints a sign-in link, reads a code, and signs the plan in for "good-code". With
  {"login_stays": true} it's still at work a minute after the code, its prompt and the code the last thing on screen.
- Without --session-id or --resume, or with --strict-mcp-config as the usage reader starts it, it is a plain
  interactive claude ({"usage_transcript": true} saves the session --session-id names in its project, as a release
  that saved one would, and logs usage-transcript). It draws in the alternate screen, as Claude
  Code's own does, Claude's prompt box as 2.1.330 draws it at idle in the default mode, and answers a typed `/usage`
  as 2.1.330 does: at once with the numbers it last knew (17% where Tests/fixtures/usage-2.1.330.txt has 42%) under
  "Refreshing usage…", then, {"usage_refresh_after": seconds} later (0.6), with the fixture. Escape takes it back to
  the prompt. It logs each Enter with the input it held. It turns Remote Control on, logging remote-control-on, when
  remoteControlAtStartup is true in its settings: --settings, a file or a JSON string, outranks the user's
  settings.json. fake-mode.json's {"no_prompt": true} draws nothing at start, {"first_run_dialog": true} draws a
  question in the box's place that any Enter answers, {"chrome_dialog": true} first asks whether to use Claude in
  Chrome, as 2.1.332 does with the extension installed, which takes every key and goes once Escape keeps browser
  tools off (chrome-escape; {"chrome_dialog": "stays"} keeps asking), {"usage_silent": true} never answers
  `/usage`, {"closing_notice": true} draws what 2.1.334 starts with, an announcement in the box's place that takes
  every key and goes once Escape closes it (notice-escape; {"closing_notice": "stays"} keeps showing it), where an
  Enter would pick its first option (notice-enter, which nothing of Relay's may send), in a session started with
  --remote-control and in the usage reader's claude alike, {"early_escape_lost": true} loses an Escape that comes
  within the first 0.5 s of its notice or Chrome question (escape-lost), as a dialog not yet taking keys would, and {"usage_stale": true} keeps the numbers it knew, as one that couldn't refresh.
- Anything else is a session: it runs its settings' hooks the way Claude Code does (SessionStart, then
  UserPromptSubmit and Stop for each prompt pasted and submitted), and stays up until it's told to end: on SIGTERM
  or SIGHUP it runs SessionEnd with reason "other" and exits, as 2.1.330 does, and SIGKILL ends it without a word,
  as a power cut or a crash does. Each prompt and its reply are recorded in the transcript with their times, and
  after the reply what 2.1.330 records as a turn ends, its stop_hook_summary and turn_duration. The reply recalls
  every prompt the transcript held before it ("Echo: <prompt> · You said before: …"), so a resumed chat remembers
  what it was told only if its transcript came with it. It runs the
  settings' status line at its start and after each reply, with the weekly usage only once a reply has come, as
  2.1.330 does ({"no_statusline": true} skips it), and draws what it printed under its prompt box, above the footer,
  as 2.1.332 does. A prompt that names a command in backticks is a tool call instead, as Claude
  makes it: its tool_use is recorded half a second in, and it runs until Escape. Outside bypass, Claude Code asks "Do
  you want to proceed?" in the box's place first (logging permission-asked), unless a PreToolUse hook of its settings,
  matched as 2.1.330 matches one, its legacy names ({"aliases": {tool: [names]}}) too, answers allowed (tool-allowed);
  Escape refuses it. An echo prints, and the turn ends. A prompt that names AskUserQuestion has Claude ask "Go on?"
  in the box's place, in any mode (question-asked), until Escape refuses it, unless a hook allows it, which 2.1.330
  takes for the answer (question-answered); {"no_ask": true} has Claude reply instead. Its footer names its mode,
  with no mode sign in Manual or Auto. With --remote-control it draws in
  the alternate screen, which keeps no history, and first records Remote Control's active line in the transcript and
  prints it, as Claude Code 2.1.330 does ({"rc_active_after": seconds} later, with {"rc_then_lines": n} lines of
  output after it; {"rc_inactive": true} prints that it didn't start, {"rc_inactive_on_resume": true} does so only
  when resumed, {"rc_said": text} records text instead, and {"say": text} prints text below it, as a reply quoting
  something would). Below what it prints is Claude's prompt box, as 2.1.330 draws it in bypass, its footer saying
  "esc to interrupt" while a turn runs ({"no_prompt_box": true} leaves the box off, {"quiet_footer": true} never says
  so), and with {"resume_dialog": true} a resumed one first shows "Resume this conversation?" in its place, which
  takes every key until Enter answers it.
  Escape stops a turn whose reply has begun as 2.1.330 does: it sends no hook and marks the transcript "[Request
  interrupted by user]", or, for a tool call, refuses the tool and marks it "[Request interrupted by user for tool
  use]" ({"stop_mark": text} marks it with text instead). Before the reply begins it marks nothing, and the prompt
  goes back in the box. fake-mode.json beside it changes that: {"hold_turn": true} keeps each turn running, its reply
  begun (the first block, a thinking one, is in the transcript), until Escape ({"mark_on_term": true} marks it so on
  SIGTERM too, and {"mark_on_resume": true} has a resumed one note a cut tool call first); {"first_think": true}
  keeps each turn running before its reply begins, nothing of it recorded, until Escape, as a long first think does;
  {"turn_on_start": true} starts a turn of its own once it's up, as a background task's notification does: its footer
  says so, and no hook does;
  {"suggest": text} shows text dim in an empty box, as 2.1.337 suggests what to ask next, and {"draw_drafts": true}
  draws what's typed and not yet sent in the box; {"drop_prompts": true} saves each prompt to the transcript but sends
  no hook for it, {"lose_prompts": true} keeps no trace of it at all, {"ignore_term": true} ignores SIGTERM,
  {"deaf_after_turn": seconds} drops what's typed for that long after each reply (its input isn't ready again yet,
  which Relay's delivery waits out), and {"session_exits": text} prints text and exits 1 at once, as a release that
  refuses a flag would. With {"chat_asks_enable": true}, a --remote-control chat under an account whose Remote
  Control isn't enabled yet (<plan>/rc-enabled, as the server keeps it) first asks "Enable Remote Control? (y/n)" in
  its box's place, as the server does, and y enables it ({"chat_asks_enable": "always"} asks an enabled account
  again, as a release that forgot the answer would). The chat's question is modelled, as Relay's release check
  assumes it: nobody has seen a real chat ask it yet. A session started with --name keeps the name in its
  transcript, as a custom-title record, and draws it in its prompt box's top rule, as 2.1.332 does; resumed, it draws
  the name its transcript holds. --settings is a file or a JSON string. With --fork-session and --session-id, a resumed
  one carries on as a fork of that ID: its transcript a copy of the original's, with a derived-from record; without
  --remote-control, it draws its box at start, where any other session without it draws nothing.
- {"account_question": true} is Claude Code 2.1.339 and later: each session records who owns it in its transcript, a
  session-owner record naming the account signed in (<plan>/.claude.json's oauthAccount, else the plan folder's
  name), and a resumed one whose transcript names another owner first asks "This session belongs to another account"
  in its box's place, with Remote Control off, as 2.1.350 draws it on the mini: Exit Claude Code (chosen at first;
  Enter or Escape exits, logging account-exit or account-escape), Change login (account-change-login: a sign-in
  screen that stays) and Copy to <email> and continue, which asks "Copy this session to <email>?" with Continue and Go
  Back (chosen at first; Escape goes back too). ↑ and ↓ move the choice, stopping at either end, and anything else is
  dropped (account-input). Continue copies the conversation to the --session-id with --fork-session, else a new ID,
  owned by the account signed in (account-copied), runs SessionEnd "resume" and SessionStart "fork", and carries on
  there with no Remote Control, as 2.1.350 does. A fork of a conversation the account owns is made at once.
  {"account_question": "never"} records owners and never asks, as a release that dropped the question would,
  {"account_question": "no_copy"} asks with no Copy to choose, {"account_question": "copy_first"} lists Copy first,
  above Exit Claude Code, which is still chosen at first, {"account_question": "no_confirm"} copies on Copy's Enter,
  with no second question, and {"account_question": "late"} shows the box and waits for a message to ask, which
  nothing of Relay's sends, as 2.1.350 now and then does; "late_once" does so in a plan's first program only.
- `remote-control` is a Remote Control server for the folder it runs in: it logs rc-start with the hash of its
  --settings file, asks to enable Remote Control until <plan>/rc-enabled exists, then logs rc-server, prints the Ready
  screen (the Connected one with {"rc_connected": true}, only after a wait with {"rc_ready_after": seconds}, never
  with {"rc_never_connects": true}, and scrolled away by a Reconnecting line {"rc_drops_after": seconds} later) and
  waits for SIGTERM or SIGINT, then exits ({"rc_stop_after": seconds} later). Told to stop, it ends its chats first,
  each on SIGTERM, and exits a second later ({"rc_exit_after_chats": seconds}), as 2.1.332 did on the mini: a chat's
  SessionEnd comes while its server still runs. As Claude Code 2.1.330 does, it keeps
  the settings file's hash from its start: each chat asked for from Claude's apps (ask_for_chat) starts, logging
  rc-chat, while the file's content is what it started on, and is refused, on its screen ("Session failed: … has
  changed since Remote Control started …"), while it isn't. A folder named in fake-mode.json's
  {"rc_served_by_app": [...]} is refused with exit status 69, as is one in {"rc_served_by_terminal": [...]} with the
  terminal's message.

- What a session's hooks report, which a release could change and Relay's release check reads: each UserPromptSubmit
  gives the permission mode the session runs in (--permission-mode), or {"permission_mode": mode};
  {"no_hooks": true} runs no hook at all, or none for the events listed; {"hook_drops": {event: [keys]}} leaves those
  keys out of an event's payload; {"end_on_term": reason} gives the SessionEnd a session told to end runs another
  reason than 2.1.330's "other", and {"end_on_term": null} runs none; and {"refuse_flag": flag} says the flag is
  unknown and exits 1, as a release that renamed it would. What it records after each reply as the turn ends, as
  above, can be fewer: only the subtypes {"turn_ends": [...]} lists.

For the updater, Claude's release server (ReleaseServer) and the release test (FakeCheck) are fakes too, and a release's
binary (release_build) is the fake claude, reporting its own version.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Optional
import uuid
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Contracts.tmux_session import Tmux  # noqa: E402
from Host.config import HostConfig  # noqa: E402
from Host.sessions import Sessions  # noqa: E402

FAKE_CLAUDE = r'''#!/usr/bin/python3
import json, os, re, select, signal, subprocess, sys, time, uuid
HERE = %(here)r
LOG = os.path.join(HERE, "claude-calls.jsonl")
MODE = os.path.join(HERE, "fake-mode.json")
args = sys.argv[1:]
config = os.environ.get("CLAUDE_CONFIG_DIR", "")


def log(kind, **extra):
    with open(LOG, "a") as f:
        f.write(json.dumps(dict(kind=kind, argv=args, env=dict(os.environ), cwd=os.getcwd(), pid=os.getpid(),
                                **extra)) + "\n")


def mode():
    try:
        with open(MODE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# What Claude Code 2.1.334 starts with in the prompt box's place, as captured on the mini: it closes itself after about
# 60 seconds, and Escape closes it as the timeout does. Enter would pick "Apply (all models)".
NOTICE = ("  Autocompact now defaults to 400k tokens\n\n  Auto will now compact near 400k tokens instead of 1M. Quality "
          "should stay the same for most tasks at lower usage and cost.\n\n  \u276f Apply (all models)\n    "
          "Apply (Haiku 5.5 only)\n    Keep 1M\n\n  Enter to confirm \u00b7 Esc to close\n")

# The question a claude asks as it starts with the Claude in Chrome extension installed (2.1.332), in the box's place.
CHROME_TEXT = ("  Claude in Chrome extension detected\n\n  Claude will use your Chrome browser by default \u2014 navigating "
               "sites, filling forms, and capturing screenshots in your existing session.\n\n  This session is in Auto "
               "mode, which checks routine browser actions \u2014 you are only prompted when it is unsure. Turn browser "
               "tools off for future sessions with /chrome.\n\n  \u276f No, keep browser tools off\n    Yes, use my "
               "browser\n\n  Enter to confirm \u00b7 Esc to keep browser tools off\n")

if args[:1] == ["--version"]:
    print("2.1.330 (Claude Code)")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    log("auth-status")
    if mode().get("auth_fails"):  # as a binary that broke, or a read cut short, would
        print("Error: couldn't read the account", flush=True)
        sys.exit(1)
    if mode().get("over_ssh"):
        print(json.dumps({"loggedIn": False, "authMethod": "none"}))
        sys.exit(0)
    try:
        with open(os.path.join(config, "fake-auth.json")) as f:
            print(f.read())
    except OSError:
        print(json.dumps({"loggedIn": False}))
    sys.exit(0)
if args[:2] == ["auth", "logout"]:
    log("auth-logout")
    try:
        os.remove(os.path.join(config, "fake-auth.json"))
    except OSError:
        pass
    print("Successfully logged out from your Anthropic account.")
    sys.exit(0)
if args[:2] == ["auth", "login"]:
    log("auth-login")
    print("Opening your browser to sign in to your Claude account...", flush=True)
    print("If it didn't open, visit: https://claude.ai/oauth/authorize?code=true&client_id=fake&state="
          + os.path.basename(config), flush=True)
    sys.stdout.write("Paste code here if prompted > ")
    sys.stdout.flush()
    code = sys.stdin.readline().strip()
    log("auth-code", code=code)
    if mode().get("login_stays"):
        time.sleep(60)
    if code != "good-code":
        print("Invalid code.")
        sys.exit(1)
    with open(os.path.join(config, "fake-auth.json"), "w") as f:
        json.dump({"loggedIn": True, "authMethod": "claude.ai", "email": "charles@example.com",
                   "subscriptionType": "max", "loginExpiresAt": "2026-12-18T19:35:26.664Z"}, f)
    print("Login successful.")
    sys.exit(0)

if args[:1] == ["remote-control"]:
    import hashlib
    settings_file = args[args.index("--settings") + 1] if "--settings" in args else None

    def settings_hash():
        try:
            with open(settings_file, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except (OSError, TypeError):
            return None

    bound = settings_hash()  # what its chats are held to
    log("rc-start", settings=bound)
    folder = os.path.basename(os.getcwd())
    stopping = []

    def chats():
        """The programs under this server: the chats it started."""
        listed = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout.split()
        parents = {int(pid): int(parent) for pid, parent in zip(listed[::2], listed[1::2])}
        found, below = [], [os.getpid()]
        while below:
            parent = below.pop()
            for pid, of in parents.items():
                if of == parent and pid not in found:
                    found.append(pid)
                    below.append(pid)
        return found

    def stop(*_):
        if stopping:  # told again while it stops: it carries on stopping
            return
        stopping.append(time.time())
        ended = chats()  # as 2.1.330 and 2.1.332 do, it ends its chats first, then exits a second later
        for pid in ended:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if ended:
            time.sleep(mode().get("rc_exit_after_chats", 1.0))
        time.sleep(mode().get("rc_stop_after", 0))  # its chats finishing, say
        log("rc-stop")
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if folder in mode().get("rc_served_by_app", []):
        print("Error: This folder is already served by the Claude app on this device. "
              "Turn Remote Control off for it there first.", flush=True)
        sys.exit(69)
    if folder in mode().get("rc_served_by_terminal", []):
        print("Error: This folder is already served by a terminal `claude remote-control` on this device. "
              "Stop it first.", flush=True)
        sys.exit(69)
    marker = os.path.join(config, "rc-enabled")
    if not os.path.exists(marker):
        sys.stdout.write("Enable Remote Control? (y/n) ")
        sys.stdout.flush()
        if sys.stdin.readline().strip() != "y":
            sys.exit(1)
        open(marker, "w").close()
    log("rc-server")
    while mode().get("rc_never_connects"):  # it never gets through: nothing more is printed
        time.sleep(0.2)
    time.sleep(mode().get("rc_ready_after", 0))  # no network yet, say
    if "--no-create-session-in-dir" in args and not mode().get("rc_connected"):
        print("\u00b7\u2714\ufe0e\u00b7 Ready \u00b7 " + folder, flush=True)
        print("    Capacity: 0/32 \u00b7 New sessions will be created in the current directory", flush=True)
        print("Code anywhere with the Claude mobile app or https://claude.ai/code?environment=env_fake" + folder,
              flush=True)
    else:
        print("\u00b7\u2714\ufe0e\u00b7 Connected \u00b7 " + folder, flush=True)
        print("Capacity: 0/32", flush=True)
        print("Continue coding in the Claude mobile app or https://claude.ai/code?environment=env_fake" + folder,
              flush=True)
    drops, ready = mode().get("rc_drops_after"), time.time()
    asked = os.path.join(HERE, "ask-chat-" + folder)
    while True:
        time.sleep(0.2)
        if drops is not None and time.time() - ready >= drops:  # its network goes: the Ready block scrolls away
            print("\n" * 100 + "Reconnecting \u00b7 retrying in 5s", flush=True)
            drops = None
        if os.path.exists(asked):  # a chat asked for from Claude's apps: it starts or is refused, then it's taken
            if settings_hash() == bound:
                log("rc-chat")
            else:
                print("Session failed: Error: The settings file " + str(settings_file) + " has changed since "
                      "Remote Control started, so this session did not start.", flush=True)
            os.unlink(asked)

if "--resume" not in args and ("--session-id" not in args or "--strict-mcp-config" in args):
    # A plain interactive claude, which answers `/usage`.
    import tty
    log("idle")
    if mode().get("usage_transcript") and "--session-id" in args:
        saved = os.path.join(config, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()),
                             args[args.index("--session-id") + 1] + ".jsonl")
        os.makedirs(os.path.dirname(saved), exist_ok=True)
        with open(saved, "a") as f:
            f.write(json.dumps({"type": "summary"}) + "\n")
        log("usage-transcript", path=saved)

    def setting(key):
        """The setting as Claude Code resolves it: --settings, a file or a JSON string, outranks settings.json."""
        found = None
        try:
            with open(os.path.join(config, "settings.json")) as f:
                found = json.load(f).get(key)
        except (OSError, ValueError, AttributeError):
            pass
        if "--settings" in args:
            given = args[args.index("--settings") + 1]
            try:
                value = json.loads(given) if given.lstrip().startswith("{") else json.load(open(given))
                found = value.get(key, found)
            except (OSError, ValueError, AttributeError):
                pass
        return found

    def draw(text):
        os.write(1, ("\x1b[2J\x1b[H" + text.replace("\n", "\r\n")).encode())

    remote = setting("remoteControlAtStartup") is True
    if remote:
        log("remote-control-on")
    # Claude Code 2.1.330's prompt box at idle in the default mode, which a question takes the place of.
    BOX = "\u2500" * 60 + "\n\u276f \n" + "\u2500" * 60 + "\n  ? for shortcuts\n"
    ACTIVE = ("/remote-control is active \u00b7 Continue here, on your phone, or at "
              "https://claude.ai/code/session_fake\n")

    def idle():
        draw((ACTIVE if remote else "") + BOX)

    PANEL = open(%(usage)r).read()

    def known(note):
        """The panel with the numbers it last knew, and a note under its tabs."""
        lines = PANEL.split("\n")
        return "\n".join(lines[:1] + ["", note] + lines[1:]).replace("42%% used", "17%% used")

    def usage():
        m = mode()
        if m.get("usage_silent"):
            return
        log("usage")
        draw(known("  Refreshing usage\u2026"))
        time.sleep(m.get("usage_refresh_after", 0.6))
        draw(known("  Showing last-known usage from 9:30am (couldn't refresh)") if m.get("usage_stale") else PANEL)

    tty.setraw(0)
    born = time.time()
    os.write(1, b"\x1b[?1049h")  # the alternate screen, as Claude Code's own: it keeps no history
    asking = bool(mode().get("first_run_dialog"))
    chrome = mode().get("chrome_dialog")
    if asking:
        draw("Choose the text style that looks best with your terminal\n\n \u276f 1. Dark mode\n   2. Light mode\n")
    elif chrome:
        draw(CHROME_TEXT)
    elif not mode().get("no_prompt"):
        idle()
    noticed = mode().get("closing_notice")
    if noticed and not asking and not chrome:
        draw(NOTICE)
    draft = b""
    while True:
        try:
            chunk = os.read(0, 65536)
        except OSError:
            break
        if not chunk:
            break
        for byte in chunk:
            if asking:  # it takes every key: Enter answers it, and nothing typed reaches Claude
                if byte in (13, 10):
                    log("dialog-answered")
                    asking = False
                    idle()
                continue
            if chrome:  # it takes every key too: Escape keeps browser tools off, as they were
                if byte == 27 and mode().get("early_escape_lost") and time.time() - born < 0.5:
                    log("escape-lost")
                elif byte == 27:
                    log("chrome-escape")
                    if chrome != "stays":
                        chrome = None
                        idle()
                continue
            if noticed:  # it takes every key too: Escape closes it, and Enter would pick an option
                if byte == 27 and mode().get("early_escape_lost") and time.time() - born < 0.5:
                    log("escape-lost")
                elif byte == 27:
                    log("notice-escape")
                    if noticed != "stays":
                        noticed = None
                        idle()
                elif byte in (13, 10):
                    log("notice-enter")
                continue
            if byte in (13, 10):
                log("enter", draft=draft.decode("utf-8", "replace"))
                if draft == b"/usage":
                    usage()
                draft = b""
            elif byte == 21:  # Ctrl-U clears the input
                draft = b""
            elif byte == 27:
                log("escape")
                idle()
                draft = b""
            else:
                draft += bytes([byte])
    sys.exit(0)

# A session.
given = args[args.index("--settings") + 1] if "--settings" in args else "{}"
settings = json.loads(given) if given.lstrip().startswith("{") else json.load(open(given))
resume = "--resume" in args
session = args[args.index("--resume" if resume else "--session-id") + 1]
PROJECT = os.path.join(config, "projects", "fake-project")
transcript = os.path.join(PROJECT, session + ".jsonl")
os.makedirs(os.path.dirname(transcript), exist_ok=True)
FORK = args[args.index("--session-id") + 1] if resume and "--fork-session" in args and "--session-id" in args else None


def now_iso():
    t = time.time()
    return time.strftime("%%Y-%%m-%%dT%%H:%%M:%%S", time.gmtime(t)) + ".%%03dZ" %% int(t %% 1 * 1000)


def mark(text):
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": "user", "timestamp": now_iso(), "message": {"role": "user", "content": [
            {"type": "text", "text": text}]}}) + "\n")


def hook(name, **extra):
    payload = dict(session_id=session, transcript_path=transcript, cwd=os.getcwd(), hook_event_name=name, **extra)
    m = mode()
    if m.get("no_hooks") is True or name in (m.get("no_hooks") or []):  # a release that stopped running them
        return
    for key in (m.get("hook_drops") or {}).get(name, []):  # one whose hook says less
        payload.pop(key, None)
    for group in settings.get("hooks", {}).get(name, []):
        for h in group["hooks"]:
            subprocess.run(h["command"], shell=True, input=json.dumps(payload), text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def told_to_end(*_):
    """SIGTERM or SIGHUP, as 2.1.330 takes them: SessionEnd, with reason "other", then it exits
    (Tests/fixtures/host-hooks-2.1.330.jsonl, lines 23-24 and 27-28). {"end_on_term": reason} gives it another reason,
    and {"end_on_term": null} runs no SessionEnd, as a release that changed either would."""
    if started.get("mark_on_term"):  # as a program told to stop might mark the turn it was in
        mark("[Request interrupted by user]")
    reason = started.get("end_on_term", "other")
    if reason is not None:
        hook("SessionEnd", reason=reason)
    sys.exit(0)


started = mode()  # the modes it started with
signal.signal(signal.SIGHUP, told_to_end)
signal.signal(signal.SIGTERM, signal.SIG_IGN if started.get("ignore_term") else told_to_end)

log("session", session=session)
if mode().get("session_exits"):  # a release that refuses what it's asked to run says why and ends
    print(mode()["session_exits"], flush=True)
    sys.exit(1)
if mode().get("refuse_flag") in args:  # a release that doesn't know a flag Relay passes
    print("error: unknown option '%%s'" %% mode()["refuse_flag"], flush=True)
    sys.exit(1)
open(transcript, "a").close()
# 2.1.332 keeps a session's name in its transcript, and a resumed one keeps the name it had.
title = args[args.index("--name") + 1] if "--name" in args else None
if title:
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": "custom-title", "customTitle": title, "sessionId": session}) + "\n")
else:
    for line in open(transcript).read().splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("type") == "custom-title":
            title = record.get("customTitle") or None
if resume and mode().get("mark_on_resume"):  # Claude Code's own note on a transcript cut in a tool call
    mark("[Request interrupted by user for tool use]")


def signed_in():
    """The account signed in, as Claude Code keeps it in .claude.json, else the plan folder's name, and its email."""
    account, email = os.path.basename(config), "charles@example.com"
    try:
        with open(os.path.join(config, ".claude.json")) as f:
            found = (json.load(f).get("oauthAccount") or {}).get("accountUuid")
        account = found if isinstance(found, str) else account
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(os.path.join(config, "fake-auth.json")) as f:
            email = json.load(f).get("email") or email
    except (OSError, ValueError, AttributeError):
        pass
    return account, email


def last_owner(path):
    found = None
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("type") == "session-owner":
            found = record.get("accountUuid")
    return found


def own():
    """Record who owns the session, as 2.1.339 does."""
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": "session-owner", "accountUuid": ACCOUNT, "via": "login", "sessionId": session})
                + "\n")


def fork_to(copy):
    """Carry on as a copy of the conversation: its records but the owner's and Remote Control's, then where it came
    from, as 2.1.350 writes a fork."""
    global session, transcript
    kept = [line for line in open(transcript).read().splitlines(True)
            if '"session-owner"' not in line and '"bridge_status"' not in line]
    path = os.path.join(PROJECT, copy + ".jsonl")
    with open(path, "w") as f:
        f.writelines(kept)
        f.write(json.dumps({"type": "derived-from", "sessions": [{"id": session, "via": "fork"}],
                            "sessionId": copy}) + "\n")
    session, transcript = copy, path


ACCOUNT, EMAIL = signed_in()
QUESTION = started.get("account_question")
OWNER = last_owner(transcript) if resume else None
ASKED = resume and QUESTION not in (None, False, "never") and OWNER not in (None, ACCOUNT)
CHOICES = ["Exit Claude Code", "Change login"] + ([] if QUESTION == "no_copy" else
                                                    ["Copy to " + EMAIL + " and continue"])
if QUESTION == "copy_first":
    CHOICES = CHOICES[2:] + CHOICES[:2]
FIRST = CHOICES.index("Exit Claude Code")  # chosen at first
LATE_MARK = os.path.join(config, "asked-late")
LATE = ASKED and (QUESTION == "late" or QUESTION == "late_once" and not os.path.exists(LATE_MARK))
if LATE and QUESTION == "late_once":
    open(LATE_MARK, "w").close()
account_choice = FIRST if ASKED and not LATE else None  # the option chosen in the question, while it asks
copy_choice = None  # and in the question Copy asks next: 0 Continue, 1 Go Back
if not ASKED:
    if FORK:
        fork_to(FORK)  # as Claude Code forks a conversation the account owns: at once
    if QUESTION:
        own()
import tty
tty.setraw(0)  # before SessionStart: setraw flushes pending input, which would eat a prompt sent after it
os.write(1, b"\x1b[?2004h")  # bracketed paste, as Claude Code asks for
dialog = resume and bool(started.get("resume_dialog"))
ACTIVE = "/remote-control is active \u00b7 Continue here, on your phone, or at https://claude.ai/code/session_fake"
# The mode it runs in, which its hooks report, as Claude Code's do, and its footer names, with its sign: none in Manual
# or Auto, so no line under the box starts with one.
PERMISSION_MODE = args[args.index("--permission-mode") + 1] if "--permission-mode" in args else "default"
FOOTER = {"bypassPermissions": "  \u23f5\u23f5 bypass permissions on (shift+tab to cycle)",
          "acceptEdits": "  \u23f5\u23f5 accept edits on (shift+tab to cycle)",
          "plan": "  \u23f8 plan mode on (shift+tab to cycle)"}.get(PERMISSION_MODE, "  ? for shortcuts")
UNDER_WAY = " \u00b7 esc to interrupt \u00b7 \u2190 for agents"  # what the footer adds while a turn runs
THINK = 0.5  # how long Claude thinks over a prompt that names a command before it records its call
REFUSED = "The user doesn't want to proceed with this tool use."
ASK = "AskUserQuestion"  # Claude's question for Charles, a tool call of its own, which a prompt naming it makes
asking_permission = False  # Claude Code's question before a tool runs, or Claude's, in the box's place, until answered


status = ""  # what the status line last printed, which 2.1.332 draws first under the prompt box


def statusline(replied=True):
    """The settings' status line, at the start and after each reply: 2.1.330 reports rate_limits only once a reply
    has come, and for an account like Charles's only the weekly window (Tests/fixtures/host-hooks-2.1.330.jsonl).
    What it prints goes under the prompt box, above the footer."""
    global status
    command = (settings.get("statusLine") or {}).get("command")
    if not command or mode().get("no_statusline"):
        return
    payload = dict(session_id=session, transcript_path=transcript, cwd=os.getcwd(), version="2.1.330")
    if replied:
        payload["rate_limits"] = {"seven_day": {"used_percentage": 42, "resets_at": int(time.time()) + 3 * 86400}}
    printed = subprocess.run(command, shell=True, input=json.dumps(payload), text=True, capture_output=True).stdout
    status = (printed.strip().splitlines() or [""])[0]


def box(typed="", under_way=False):
    """Claude Code 2.1.330's prompt box in bypass, which a dialog takes the place of. 2.1.332 draws a named session's
    name in its top rule ("\u2500\u2500\u2500 Relay probe \u2500"), and the status line's output under the box, above
    the footer. With nothing typed, the box shows {"suggest": text} dim, as 2.1.337 draws its suggestion of what to
    ask next, which typing replaces."""
    top = "\u2500" * (57 - len(title)) + " " + title + " \u2500" if title else "\u2500" * 60
    under = ("  " + status + "\r\n" if status else "") + FOOTER
    typed = typed.replace("\n", "\r\n  ")  # a draft's later lines, indented under its first
    suggestion = mode().get("suggest")
    if not typed and suggestion:
        typed = "\x1b[2m" + suggestion + "\x1b[22m"
    return (top + "\r\n\u276f " + typed + "\r\n" + "\u2500" * 60 + "\r\n" + under
            + (UNDER_WAY if under_way and not started.get("quiet_footer") else "") + "\r\n")


# A notice (2.1.334's) or the Claude in Chrome question in the box's place, until Escape closes it: {"closing_notice":
# true|"stays"} or {"chrome_dialog": true|"stays"}, which logs notice-escape or chrome-escape as Escape comes.
noticed = started.get("closing_notice") or started.get("chrome_dialog")
BORN = time.time()
SHOWN = NOTICE if started.get("closing_notice") else CHROME_TEXT
ESCAPED = "notice-escape" if started.get("closing_notice") else "chrome-escape"


def show(text):
    """Text above Claude's prompt box, which stays at the bottom of the screen while no dialog is up."""
    if noticed:  # in the box's place, on a screen of its own, so its last line is the bottom one
        os.write(1, ("\x1b[2J\x1b[H" + text.replace("\n", "\r\n") + SHOWN.replace("\n", "\r\n")).encode())
        return
    os.write(1, (text + ("" if dialog or started.get("no_prompt_box") else box())).encode())


def redraw(typed="", under_way=False):
    """The prompt box again, below what's on the screen, as a turn starts or ends in a chat window."""
    if "--remote-control" in args and not dialog and not asking_permission and not noticed \
            and not started.get("no_prompt_box") and account_choice is None and copy_choice is None:
        os.write(1, box(typed, under_way).encode())


def bridge_status(text):
    """What 2.1.330 records in the transcript each time a run's Remote Control connects, or doesn't."""
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": "system", "subtype": "bridge_status", "content": text, "isMeta": False,
                            "url": "https://claude.ai/code/session_fake", "timestamp": now_iso()}) + "\n")


def remote_control_on():
    bridge_status(ACTIVE)
    lines = "".join("line %%d\r\n" %% (n + 1) for n in range(started.get("rc_then_lines", 0)))  # output after it
    show(ACTIVE + "\r\n" + lines + started.get("say", ""))


def draw_question():
    """Claude Code's question about the account, or Copy's, in the box's place, as 2.1.350 draws them."""
    if copy_choice is not None:
        lines = ["Copy this session to " + EMAIL + "?",
                 "Continuing this conversation in a new account shares its history, including the files that Claude "
                 "read, with that account."]
        options, picked, ending = ["Continue", "Go Back"], copy_choice, "enter to confirm \u00b7 esc to cancel"
    else:
        lines = ["This session belongs to another account", "Started as    another account",
                 "Logged in as  " + EMAIL]
        options, picked, ending = CHOICES, account_choice, "enter to confirm \u00b7 esc to exit"
    lines += [("\u276f " if i == picked else "  ") + option for i, option in enumerate(options)] + [ending]
    os.write(1, ("\x1b[2J\x1b[H" + "\u2594" * 60 + "\r\n" + "".join("  " + line + "\r\n" for line in lines)).encode())


def copied_over():
    """Continue: the conversation is copied to the account signed in, and goes on there, with no Remote Control."""
    global account_choice, copy_choice
    original = session
    hook("SessionEnd", reason="resume")
    fork_to(FORK or str(uuid.uuid4()))
    own()
    log("account-copied", copy=session, original=original)
    hook("SessionStart", source="fork", model="claude-fake-1")
    account_choice = copy_choice = None
    os.write(1, b"\x1b[2J\x1b[H")
    show("Copied to " + EMAIL + ". The original stays with the account that started it.\r\n")


def answer_question(key):
    """A key while the question about the account asks: what it does to the question."""
    global account_choice, copy_choice
    if key in ("up", "down"):
        step = -1 if key == "up" else 1
        if copy_choice is not None:
            copy_choice = min(1, max(0, copy_choice + step))
        else:
            account_choice = min(len(CHOICES) - 1, max(0, account_choice + step))
        draw_question()
    elif key == "escape" and copy_choice is not None:
        copy_choice = None
        draw_question()
    elif key == "escape":
        log("account-escape")
        sys.exit(0)
    elif key == "enter" and copy_choice is not None:
        if copy_choice == 0:
            copied_over()
        else:
            copy_choice, account_choice = None, FIRST
            draw_question()
    elif key == "enter" and CHOICES[account_choice] == "Exit Claude Code":
        log("account-exit")
        os.write(1, ("\x1b[2J\x1b[HResume this session with:\r\nclaude --resume " + session + "\r\n").encode())
        sys.exit(0)
    elif key == "enter" and CHOICES[account_choice] == "Change login":
        log("account-change-login")
        account_choice = None
        os.write(1, b"\x1b[2J\x1b[H  Login\r\n  Paste code here if prompted\r\n  > \r\n  esc to cancel\r\n")
    elif key == "enter" and QUESTION == "no_confirm":
        copied_over()
    elif key == "enter":
        copy_choice = 1
        draw_question()
    else:
        log("account-input")


ENABLED = os.path.join(config, "rc-enabled")  # as the server marks an account whose Remote Control is enabled
asks = started.get("chat_asks_enable")  # true, or "always": an enabled account is asked again too
enabling = "--remote-control" in args and bool(asks) and (asks == "always" or not os.path.exists(ENABLED))
statusline(replied=False)
if account_choice is not None:  # in the box's place, before Remote Control, until it's answered
    os.write(1, b"\x1b[?1049h")
    draw_question()
elif "--fork-session" in args and "--remote-control" not in args:  # the program Relay copies a chat with
    os.write(1, b"\x1b[?1049h")
    show("")
elif "--remote-control" in args:
    os.write(1, b"\x1b[?1049h")  # the alternate screen, as Claude Code's own: it keeps no history
    if dialog:
        os.write(1, "Resume this conversation?\r\n  \u276f 1. Resume\r\n    2. Start a new conversation\r\n".encode())
    if enabling:  # in the box's place, until it's answered
        os.write(1, b"Enable Remote Control? (y/n) ")
    elif started.get("rc_inactive") or (resume and started.get("rc_inactive_on_resume")):
        show("Remote Control not started here \u00b7 another Claude Code on this machine already has Remote "
             "Control for this conversation\r\n")
    elif started.get("rc_said"):
        bridge_status(started["rc_said"])
        show("")
    elif started.get("rc_active_after"):
        import threading
        show("")
        late = threading.Timer(started["rc_active_after"], remote_control_on)
        late.daemon = True
        late.start()
    else:
        remote_control_on()
hook("SessionStart", source=("fork" if FORK and session == FORK else "resume") if resume else "startup",
     model="claude-fake-1")
draft, buf, turns, turn = b"", b"", 0, None  # turn: the one under way
answer, replied_at = b"", 0.0  # what's typed to the Enable question; when the last reply came
if started.get("turn_on_start"):  # a turn of its own, as a background task's notification starts one: no hook says so
    turn = dict(text="", earlier=[], began=False, at=time.time(), tool=None, think=True)
    redraw(under_way=True)


def record(kind, content):
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": kind, "timestamp": now_iso(), "message": {"role": kind, "content": content}})
                + "\n")


def said_before():
    """What was asked earlier in the conversation, as its transcript has it."""
    found = []
    with open(transcript) as f:
        for raw in f:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            content = (line.get("message") or {}).get("content") if isinstance(line, dict) else None
            if isinstance(content, str) and line.get("type") == "user":
                found.append(content)
    return found


def submit(raw):
    global turns, turn
    text = raw.decode("utf-8", "replace").replace("\r", "\n")
    turns += 1
    m = mode()
    if m.get("lose_prompts"):
        log("lost", text=text)
        return
    log("prompt", text=text)
    earlier = said_before()
    with open(transcript, "a") as f:
        f.write(json.dumps({"type": "user", "timestamp": now_iso(), "message": {"role": "user", "content": text}})
                + "\n")
    if m.get("drop_prompts"):
        return
    hook("UserPromptSubmit", prompt=text, prompt_id="fake-%%d" %% turns,
         permission_mode=m.get("permission_mode") or PERMISSION_MODE)
    command = re.search(r"`([^`]+)`", text)
    tool = ASK if ASK in text and not m.get("no_ask") else command.group(1) if command else None
    turn = dict(text=text, earlier=earlier, began=bool(m.get("hold_turn")), at=time.time(), tool=tool,
                think=bool(m.get("first_think")))
    if turn["began"]:  # the first block of its reply, recorded once it's whole
        record("assistant", [{"type": "thinking", "thinking": "Working through it.", "signature": "fake"}])
    redraw(under_way=True)
    if not m.get("hold_turn") and not turn["think"] and turn["tool"] is None:
        reply()


def reply():
    """The turn's answer, which recalls what was asked before it, then the status line, Stop, and Claude Code's
    records of the turn ending."""
    global turn, replied_at
    done, turn = turn, None
    text = "Echo: " + done["text"] + "".join(" \u00b7 You said before: " + said for said in done["earlier"])
    record("assistant", [{"type": "text", "text": text}])
    statusline()
    hook("Stop", last_assistant_message=text, stop_hook_active=False)
    with open(transcript, "a") as f:  # what its Stop hooks did, then how long the turn took, as 2.1.330 writes them
        for subtype in mode().get("turn_ends", ("stop_hook_summary", "turn_duration")):
            f.write(json.dumps({"type": "system", "subtype": subtype, "isMeta": False, "timestamp": now_iso()})
                    + "\n")
    redraw()
    replied_at = time.time()


def pre_tool_allows(name, tool_input):
    """Whether a PreToolUse hook of its settings answers the call allowed, as 2.1.330 runs them: each of a group whose
    matcher matches the tool's name, as a list of names, or else as a regular expression, and what each printed.
    {"no_hooks": ["PreToolUse"]} runs none, as a release that stopped running them would."""
    m = mode()
    if m.get("no_hooks") is True or "PreToolUse" in (m.get("no_hooks") or []):
        return False
    names = [name] + list((m.get("aliases") or {}).get(name, []))  # and its legacy names, as 2.1.330 tests them too
    allowed = False
    for group in settings.get("hooks", {}).get("PreToolUse", []):
        matcher = group.get("matcher") or ""
        if matcher in ("", "*"):
            matched = True
        elif re.fullmatch(r"[a-zA-Z0-9_|, -]+", matcher):
            matched = any(each in [part.strip() for part in re.split(r"[|,]", matcher)] for each in names)
        else:
            matched = any(re.search(matcher, each) is not None for each in names)
        if not matched:
            continue
        payload = dict(session_id=session, transcript_path=transcript, cwd=os.getcwd(), hook_event_name="PreToolUse",
                       tool_name=name, tool_input=tool_input, permission_mode=PERMISSION_MODE)
        for h in group["hooks"]:
            printed = subprocess.run(h["command"], shell=True, input=json.dumps(payload), text=True,
                                     capture_output=True).stdout
            try:
                said = json.loads(printed)
            except ValueError:
                continue
            if isinstance(said, dict) and (said.get("hookSpecificOutput") or {}).get("permissionDecision") == "allow":
                allowed = True
    return allowed


def call_tool():
    """Claude's Bash call for the command its prompt named, which runs until Escape, but an echo, which prints and
    ends the turn. Outside bypass, Claude Code asks before it runs, in the box's place, unless a PreToolUse hook allowed
    it. Claude's own question, AskUserQuestion, waits for Charles in the box's place in any mode, unless a hook allowed
    it, which 2.1.330 takes for his answer."""
    global asking_permission
    turn["began"] = True
    call = "toolu_fake_%%d" %% turns
    if turn["tool"] == ASK:
        given = {"questions": [{"question": "Go on?", "options": [{"label": "Yes"}, {"label": "No"}]}]}
        record("assistant", [{"type": "tool_use", "id": call, "name": ASK, "input": given}])
        if pre_tool_allows(ASK, given):
            log("question-answered")
            record("user", [{"type": "tool_result", "tool_use_id": call,
                             "content": 'User has answered your questions: "Go on?"="Yes".'}])
            reply()
        else:
            log("question-asked")
            asking_permission = True
            os.write(1, "Go on?\r\n\u276f 1. Yes\r\n  2. No\r\n".encode())
        return
    given = {"command": turn["tool"]}
    record("assistant", [{"type": "tool_use", "id": call, "name": "Bash", "input": given}])
    if pre_tool_allows("Bash", given):
        log("tool-allowed")
    elif PERMISSION_MODE != "bypassPermissions":
        log("permission-asked")
        asking_permission = True
        os.write(1, ("Bash command\r\n\r\n  " + turn["tool"] + "\r\n\r\nDo you want to proceed?\r\n"
                     "\u276f 1. Yes\r\n  2. No, and tell Claude what to do differently (esc)\r\n").encode())
        return
    if turn["tool"].startswith("echo "):
        record("user", [{"type": "tool_result", "tool_use_id": call, "content": turn["tool"][5:], "is_error": False}])
        reply()


def interrupt():
    """Escape, as 2.1.330 takes it: a turn whose reply has begun stops, with its mark in the transcript and no hook,
    and a tool it was running, or asking to run, is refused first. Before that, nothing is marked: the prompt goes
    back in the box."""
    global turn, draft, asking_permission
    stopped, turn, asking_permission = turn, None, False
    if stopped is None:
        return
    if not stopped["began"]:
        draft = stopped["text"].encode()
        redraw(stopped["text"])
        return
    m = mode()
    if stopped["tool"]:
        record("user", [{"type": "tool_result", "tool_use_id": "toolu_fake_%%d" %% turns, "is_error": True,
                         "content": REFUSED}])
        mark(m.get("stop_mark", "[Request interrupted by user for tool use]"))
    else:
        mark(m.get("stop_mark", "[Request interrupted by user]"))
    redraw()


while True:
    thinking = turn is not None and turn["tool"] is not None and not turn["began"] and not turn["think"]
    try:
        ready = select.select([0], [], [], max(0.0, turn["at"] + THINK - time.time()) if thinking else None)[0]
    except (OSError, ValueError):
        break
    if thinking and time.time() >= turn["at"] + THINK:
        call_tool()
    if not ready:
        continue
    try:
        chunk = os.read(0, 65536)
    except OSError:
        break
    if not chunk:
        break
    if time.time() - replied_at < started.get("deaf_after_turn", 0):  # its input isn't ready again yet
        log("input-lost")
        continue
    buf += chunk
    while buf:
        if account_choice is not None or copy_choice is not None:  # it takes every key
            if buf.startswith(b"\x1b[A") or buf.startswith(b"\x1b[B"):
                key, buf = "up" if buf[2:3] == b"A" else "down", buf[3:]
            elif buf.startswith(b"\x1b["):
                key, buf = "other", b""  # a paste, or another key's sequence: dropped whole
            elif buf.startswith(b"\x1b"):
                key, buf = "escape", buf[1:]
            elif buf[:1] in (b"\r", b"\n"):
                key, buf = "enter", buf[1:]
            else:
                key, buf = "other", buf[1:]
            answer_question(key)
            continue
        if noticed:  # it takes every key: Escape closes it, an Enter would pick its first option, a paste is lost
            if buf.startswith(b"\x1b[") or buf.startswith(b"\x1b") and len(buf) > 1:
                log("notice-input")
                buf = b""
            elif buf.startswith(b"\x1b") and started.get("early_escape_lost") and time.time() - BORN < 0.5:
                buf = b""
                log("escape-lost")
            elif buf.startswith(b"\x1b"):
                buf = b""
                log(ESCAPED)
                if noticed != "stays":
                    noticed = None
                os.write(1, b"\x1b[2J\x1b[H")
                show("")
            else:
                if buf[:1] in (b"\r", b"\n"):
                    log("notice-enter")
                buf = buf[1:]
            continue
        if enabling:  # it takes every key until Enter: y turns Remote Control on, as the server's own question does
            ends = [i for i in (buf.find(b"\r"), buf.find(b"\n")) if i >= 0]
            if not ends:
                answer, buf = answer + buf, b""
                break
            answer, buf, enabling = answer + buf[:min(ends)], buf[min(ends) + 1:], False
            log("enable-answered", answer=answer.decode("utf-8", "replace"))
            if answer.strip() == b"y":
                open(ENABLED, "w").close()
                remote_control_on()
            else:
                show("")
            continue
        if dialog:  # it takes every key: Enter answers it, and nothing typed reaches Claude
            ends = [i for i in (buf.find(b"\r"), buf.find(b"\n")) if i >= 0]
            if not ends:
                buf = b""
                break
            log("dialog-answered")
            dialog, buf = False, buf[min(ends) + 1:]
            os.write(1, b"\x1b[2J\x1b[H")
            show("")
            continue
        if buf.startswith(b"\x1b[200~"):
            end = buf.find(b"\x1b[201~")
            if end < 0:
                break  # the rest of the paste is on its way
            draft += buf[6:end]
            buf = buf[end + 6:]
        elif buf.startswith(b"\x1b"):
            buf = buf[1:]
            log("escape")
            interrupt()
        elif buf[:1] in (b"\r", b"\n"):
            buf = buf[1:]
            if draft:
                text, draft = draft, b""
                submit(text)
        else:
            draft += buf[:1]
            buf = buf[1:]
    if draft and mode().get("draw_drafts"):  # what's typed and not yet sent, in the box, as Claude Code draws it
        redraw(draft.decode("utf-8", "replace"))
'''

_counter = itertools.count()

# The tmux sockets of the tests running now, so a listing of the Mac's programs can tell the ones a test made.
_SOCKETS: set = set()
_real_programs = Sessions._programs


def _mine(listed: list) -> list:
    """The programs a test made, of all those listed: this process and everything that descends from it, and from a
    tmux server on one of the tests' sockets. A program a test starts in a tmux window is a child of that server,
    which detaches from the test (its parent becomes launchd), so descent from this process alone would miss it."""
    parent = {found.pid: found.parent for found in listed}
    args = {found.pid: found.args.split() for found in listed}
    served = {pid for pid, words in args.items() if "-L" in words[:-1] and words[words.index("-L") + 1] in _SOCKETS}
    roots = {os.getpid()} | served

    def descends(pid: int) -> bool:
        seen = set()
        while pid > 1 and pid not in seen:
            if pid in roots:
                return True
            seen.add(pid)
            pid = parent.get(pid, 0)
        return False

    return [found for found in listed if descends(found.pid)]


def _own_programs(self) -> list:
    """Sessions._programs as a test sees it: only the programs the tests made, never the Mac's own. Claude's apps and
    Claude Code sessions here have words like `auto` and `open` in their arguments, which the tests' short chat IDs
    would collide with, so Sessions.holder read a chat as open in a program that has nothing to do with it. A listing
    that fails still fails (the real one runs first, through ps on PATH), and a pass's one listing (one_listing) is
    still the one it made; only what holder reads of it is narrowed. Servers' own looks for their chats are not."""
    return _mine(_real_programs(self))


def write_fake_claude(directory: Path) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "claude"
    path.write_text(FAKE_CLAUDE % {"here": str(directory), "usage": str(ROOT / "Tests" / "fixtures" / "usage-2.1.330.txt")})
    path.chmod(0o755)
    return path


def make_host(test, **overrides) -> HostConfig:
    """A host layout in a temp folder with the fake claude, and a tmux socket of its own that's killed afterwards. The
    test runs as Relay Host does from its LaunchAgent, in the login session, whatever terminal runs the suite: with no
    SSH variables, which would keep Relay Host from recording sign-ins. A test over SSH sets them itself."""
    login = mock.patch.dict(os.environ)
    login.start()
    test.addCleanup(login.stop)
    for name in ("SSH_CONNECTION", "SSH_TTY"):
        os.environ.pop(name, None)
    tmp = Path(tempfile.mkdtemp()).resolve()
    test.addCleanup(shutil.rmtree, tmp, True)
    fake = write_fake_claude(tmp / "bin")
    socket = f"relay-host-test-{os.getpid()}-{next(_counter)}"
    fields = dict(socket=socket, claude_bin=str(fake), projects_root=tmp / "projects",
                  launch_agents=tmp / "LaunchAgents")
    fields.update(overrides)
    cfg = HostConfig(tmp / "root", **fields).ensure()
    cfg.test_tmp = tmp
    cfg.fake_dir = fake.parent
    test.addCleanup(end_tmux, Tmux(socket=socket, binary=cfg.tmux_bin))
    _SOCKETS.add(socket)
    test.addCleanup(_SOCKETS.discard, socket)
    own = mock.patch.object(Sessions, "_programs", _own_programs)
    own.start()
    test.addCleanup(own.stop)
    # The host names its Mac in its notices (Host.access.where): the tests' Mac is "the mini", whatever runs them.
    named = mock.patch("Host.access.machine", return_value={"name": "the mini", "model": "Mac mini"})
    named.start()
    test.addCleanup(named.stop)
    return cfg


def end_tmux(tmux: Tmux) -> None:
    """Stop the test's tmux server, and wait for what ran in its windows to end: a session told to end runs its
    SessionEnd hook first, which writes to the host's spool, so the host's folder is removed only after that."""
    listed = tmux._run("list-panes", "-a", "-F", "#{pane_pid}", check=False)
    pids = [int(pid) for pid in listed.stdout.split() if pid.isdigit()] if listed.returncode == 0 else []
    tmux.kill_server()
    deadline = time.monotonic() + 5.0
    while pids and time.monotonic() < deadline:
        pids = [pid for pid in pids if _runs(pid)]
        time.sleep(0.05)


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def calls(cfg: HostConfig, kind: str = None) -> list:
    path = cfg.fake_dir / "claude-calls.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in rows if kind is None or r["kind"] == kind]


def set_mode(cfg: HostConfig, **mode) -> None:
    (cfg.fake_dir / "fake-mode.json").write_text(json.dumps(mode))


def sign_in(cfg: HostConfig, plan_id: str, email: str = "charles@example.com", **extra) -> None:
    """Sign a plan in as the fake's `auth status` will report it. Extra fields replace these, so loggedIn=False
    signs it out."""
    plan_dir = cfg.plan_dir(plan_id)
    plan_dir.mkdir(parents=True, exist_ok=True)
    auth = dict(loggedIn=True, authMethod="claude.ai", email=email, subscriptionType="max",
                loginExpiresAt="2026-12-18T19:35:26.664Z")
    auth.update(extra)
    (plan_dir / "fake-auth.json").write_text(json.dumps(auth))


def own_account(cfg: HostConfig, plan_id: str, account: str, org: Optional[str] = None) -> None:
    """The account signed in in the plan's folder, as Claude Code keeps it in .claude.json's oauthAccount, which the
    fake records as each session's owner and Relay reads (Host.accounts.account_of)."""
    config = cfg.plan_dir(plan_id) / ".claude.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(config.read_text())
    except (OSError, ValueError):
        data = {}
    data["oauthAccount"] = {"accountUuid": account, "organizationUuid": org or "org-" + account,
                            "emailAddress": f"{account}@example.com"}
    config.write_text(json.dumps(data))


def full_until(resets_at: float) -> dict:
    """A plan's usage once its /usage screen read the five-hour window at 100%, as the usage probe stores it: the plan
    has no room until resets_at. A status line's 100% alone wouldn't make it full (Ruling 38)."""
    reading = {"fiveHour": {"usedPercentage": 100.0, "resetsAt": resets_at}, "sevenDay": None,
               "observedAt": time.time()}
    return dict(reading, screen=dict(reading))


def spool_hook(cfg: HostConfig, sid: str, event: str, plan_id: str = "a", **data) -> None:
    """One hook event of a session Relay started, as Host/hook.py appends it to the spool."""
    record = {"t": time.time(), "event": event, "relay": sid, "config": str(cfg.plan_dir(plan_id)),
              "data": dict(session_id=sid, hook_event_name=event, **data)}
    with open(cfg.spool / f"{sid}.jsonl", "a") as stream:
        stream.write(json.dumps(record) + "\n")


def transcript_of(cfg: HostConfig, sid: str, plan_id: str = "a") -> Path:
    """The conversation's transcript where the fake keeps it, under the plan's folder, made empty if it isn't there:
    every chat Relay starts resumes one."""
    transcript = cfg.plan_dir(plan_id) / "projects" / "fake-project" / f"{sid}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.touch()
    return transcript


def chat_window(sessions, cwd: Path, sid: Optional[str] = None, **fields) -> str:
    """A chat brought back by hand in a window of its own, as `python3 -m Host resume` does, under the current plan,
    from its transcript, which holds nothing yet. Its ID."""
    sid = sid or str(uuid.uuid4())
    now = time.time()
    transcript = transcript_of(sessions.cfg, sid, sessions.plans.current())
    sessions.db.upsert("sessions", dict({"id": sid, "plan": sessions.plans.current(), "cwd": str(Path(cwd).resolve()),
                                         "state": "parked", "created": now, "updated": now, "remote": "window",
                                         "transcript": str(transcript)}, **fields))
    sessions.resume(sid)
    return sid


# What the arguments of a chat a Remote Control server starts may hold, as 2.1.330 starts them (hunt 1B §6): neither
# the binary's path nor the conversation's local ID.
SDK_CHAT = "claude --print --sdk-url wss://bridge.claude.ai/v1/sessions/cse_fake --session-id cse_fake"


def serve_with_chats(cfg: HostConfig, linger: Optional[float], folder: Optional[Path] = None,
                     name: Optional[str] = None, sessions: tuple = ()) -> Path:
    """Put a claude in front of the fake whose Remote Control server starts a chat, as a real server does: a process
    of its own under the server, which takes `linger` seconds to end once it's told to stop. With None it ignores
    being told and runs on, as a native claude would: its arguments are the claude binary's path, or `name`
    (SDK_CHAT, say). The claude goes in `folder`, or beside the fake. The file returned notes the chat's pid, each
    write it makes, and each claude started. A chat that ignores being told outlives its server: end_chats ends
    it.

    With `sessions`, the next server started has a chat for each of those conversations instead, which runs the
    server's hooks for it as a real chat runs its own: SessionStart as it starts, with its transcript where the fake
    keeps a session's, and SessionEnd with reason "other" once it's told to end (SIGTERM), as 2.1.330 does, before it
    exits: by its server as that stops, or by itself, as one ended in Claude's apps is. Through SIGINT and SIGHUP it
    runs on, so a server that dies without stopping, killed, leaves it running. Later servers' chats are as above."""
    timeline = cfg.fake_dir / "timeline.jsonl"
    claim = cfg.fake_dir / "chat-sessions.json"  # the conversations named, until a server's chat takes them
    if sessions:
        claim.write_text(json.dumps(list(sessions)))
    wrapper = Path(folder or cfg.fake_dir) / "claude-with-chats"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text(f'''#!/usr/bin/python3
import json, os, signal, subprocess, sys, time
def note(**fields):
    with open({str(timeline)!r}, "a") as f:
        f.write(json.dumps(dict(t=time.time(), pid=os.getpid(), **fields)) + "\\n")
args = sys.argv[1:]


def session_chat(session):
    """The conversation's chat, running the server's hooks for it until it's told to end."""
    settings = json.load(open(args[args.index("--settings") + 1]))
    transcript = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR", ""), "projects", "fake-project", session + ".jsonl")
    os.makedirs(os.path.dirname(transcript), exist_ok=True)
    open(transcript, "a").close()

    def hook(name, **extra):
        payload = dict(session_id=session, transcript_path=transcript, cwd=os.getcwd(), hook_event_name=name, **extra)
        for group in settings.get("hooks", {{}}).get(name, []):
            for each in group["hooks"]:
                subprocess.run(each["command"], shell=True, input=json.dumps(payload), text=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def told_to_end(*_):
        hook("SessionEnd", reason="other")
        note(kind="chat-ended", session=session)
        os._exit(0)

    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, told_to_end)
    hook("SessionStart", source="startup")
    note(kind="chat", session=session)
    born = time.time()
    while time.time() - born < 120:
        time.sleep(0.2)
    os._exit(0)


if args[:1] == ["remote-control"] and os.fork() == 0:
    try:  # the conversations named are this server's chats, and no later server's
        os.rename({str(claim)!r}, {str(claim) + ".taken"!r})
        with open({str(claim) + ".taken"!r}) as f:
            sessions = json.load(f)
    except OSError:
        sessions = []
    for session in sessions[1:]:
        if os.fork() == 0:
            session_chat(session)
    if sessions:
        session_chat(sessions[0])
    linger, stopping, born = {linger!r}, [], time.time()
    note(kind="chat")
    if linger is None:
        os.execv("/bin/bash", ["bash", "-c", 'trap "" INT TERM HUP; exec -a "$0" /bin/sleep 120',
                               {(name or str(wrapper))!r}])
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stopping.append(time.time()))
    while (not stopping or time.time() - stopping[0] < linger) and time.time() - born < 120:
        note(kind="chat-writes", plan=os.path.basename(os.environ.get("CLAUDE_CONFIG_DIR", "")))
        time.sleep(0.1)
    os._exit(0)
note(kind="start", argv=args[:2])
os.execv({str(cfg.claude_bin)!r}, [{str(cfg.claude_bin)!r}] + args)
''')
    wrapper.chmod(0o755)
    cfg.claude_bin = str(wrapper)
    return timeline


def end_chats(timeline: Path) -> None:
    """End each chat serve_with_chats started that still runs, as a test's cleanup: one that ignores being told to
    stop, or a conversation's that hasn't been told yet, outlives its server. Only a process that still runs as such a
    chat, its sleep or the conversation's chat, is ended, with no hook run."""
    if not timeline.exists():
        return
    for row in map(json.loads, timeline.read_text().splitlines()):
        if row["kind"] != "chat":
            continue
        args = subprocess.run(["ps", "-o", "args=", "-p", str(row["pid"])], capture_output=True, text=True).stdout
        if args.rstrip().endswith(" 120") or (row.get("session") and "claude-with-chats" in args):
            try:
                os.kill(row["pid"], signal.SIGKILL)
            except ProcessLookupError:
                pass  # it ended meanwhile


def ask_for_chat(cfg: HostConfig, folder: str) -> None:
    """A chat asked for from Claude's apps in the folder's environment, which its server starts or refuses, once the
    server has taken the ask."""
    asked = cfg.fake_dir / f"ask-chat-{folder}"
    asked.touch()
    wait_until(lambda: not asked.exists(), message=f"the server for {folder} never took the ask for a chat")


def chat_pid(timeline: Path) -> int:
    return next(row["pid"] for row in map(json.loads, timeline.read_text().splitlines()) if row["kind"] == "chat")


def failing_ps(test) -> str:
    """A folder whose `ps` fails, as one that times out on a loaded Mac would: put it first on PATH."""
    return tool(test, "ps", "echo 'ps: sysctl: Operation timed out' >&2\nexit 1")


def tool(test, name: str, script: str) -> str:
    """A folder whose `name` runs the shell script, to put first on PATH. Removed when the test ends."""
    folder = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, folder, True)
    (folder / name).write_text("#!/bin/sh\n" + script + "\n")
    (folder / name).chmod(0o755)
    return str(folder)


def hold_conversation(test, claude_id: str, seconds: float = 60.0) -> subprocess.Popen:
    """Another claude on the mini with the conversation open, as `claude --resume <id>` in a terminal, for `seconds`.
    Killed when the test ends."""
    script = Path(tempfile.mkdtemp()) / "claude"
    test.addCleanup(shutil.rmtree, script.parent, True)
    script.write_text(f"import time\ntime.sleep({seconds})\n")
    holder = subprocess.Popen([sys.executable, str(script), "--resume", claude_id])
    test.addCleanup(lambda: (holder.kill(), holder.wait()))
    return holder


def _write_turn(transcript: Path, lines: list, at: Optional[float] = None) -> None:
    """The lines, each with Claude Code's timestamp for `at`, or now."""
    at = time.time() if at is None else at
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".%03dZ" % int(at % 1 * 1000)
    with open(transcript, "a") as stream:
        for line in lines:
            stream.write(json.dumps(dict(line, timestamp=stamp)) + "\n")


def _asked(prompt: str) -> dict:
    return {"type": "user", "message": {"role": "user", "content": prompt}, "promptSource": "typed"}


def begin_turn(transcript: Path, prompt: str, replied: bool = True, at: Optional[float] = None) -> None:
    """What Claude Code 2.1.330 has written to a chat's transcript partway through a turn: the prompt, and once the
    reply has begun, its first block (a thinking one). Before that, the prompt alone."""
    lines = [_asked(prompt)]
    if replied:
        lines.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "Looking at it.", "signature": "fake"}]}})
    _write_turn(transcript, lines, at)


def finish_turn(transcript: Path, reply: str, ended: bool = True) -> None:
    """What Claude Code 2.1.330 writes once Claude has answered: its reply, then, as the turn ends, what its Stop hooks
    did (stop_hook_summary) and how long the turn took (turn_duration). With ended False, the reply alone, as a
    Claude Code that doesn't write those records would leave it."""
    lines = [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]}}]
    if ended:
        lines += [{"type": "system", "subtype": subtype, "isMeta": False}
                  for subtype in ("stop_hook_summary", "turn_duration")]
    _write_turn(transcript, lines)


def call_tool(transcript: Path, name: str, tool_input: Optional[dict] = None) -> None:
    """Claude's call to a tool, as Claude Code records it once the block is whole. AskUserQuestion and ExitPlanMode
    wait for Charles to answer, a question or a plan to approve; EnterPlanMode puts the turn in plan mode."""
    block = {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": tool_input or {}}
    _write_turn(transcript, [{"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5",
                                                               "content": [block]}}])


def refuse_tool(transcript: Path, name: str) -> None:
    """What Claude Code writes when a turn waiting in a tool call (call_tool) is stopped: the call's refused result,
    then its mark."""
    _write_turn(transcript, [
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"toolu_{name}", "is_error": True,
             "content": "The user doesn't want to proceed with this tool use."}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "[Request interrupted by user for tool use]"}]}}])


# What 2.1.332 writes and shows when a chat window's chat is ended or archived in Claude's apps (the mini, 28 November).
DISCONNECTED = ("Remote Control disconnected — this session was ended or archived from another device or app "
                "(code 4090)")
# 2.1.330's other lines with code 4090: Charles deleted the chat, or opened it on another device, both his doing; it
# moved region with its organization; and two failures of the connection, which Claude Code offers to reconnect.
DELETED = ("Remote Control disconnected — the server no longer reports this session — it may have been deleted "
           "from another device or app (code 4090)")
TAKEN_OVER = ("Remote Control disconnected — another connection took over this session (usually another device or "
              "Claude Code session) — this device is standing down (code 4090)")
MOVED_REGION = "Remote Control disconnected — this session moved to another region with its organization (code 4090)"
WENT_STALE = ("Remote Control disconnected — Transport closed: the session worker registration went stale — no "
              "active worker holds it (code 4090) — run /remote-control to reconnect")
NOT_ACTIVE_WORKER = ("Remote Control disconnected — Transport closed: this connection is no longer the active worker "
                     "for the session (code 4090) — run /remote-control to reconnect")


def end_in_apps(transcript: Path, at: Optional[float] = None, said: str = DISCONNECTED) -> None:
    """What 2.1.332 records when a chat window's chat is ended or archived in Claude's apps: only its Remote Control
    disconnects, and its program runs on. With `said`, another of its disconnect lines."""
    _write_turn(transcript, [{"type": "system", "subtype": "informational", "content": said,
                              "isMeta": False, "level": "warning"}], at)


def run_in_background(transcript: Path, task: str, at: Optional[float] = None, agent: bool = False) -> None:
    """Claude starting background work, as 2.1.330 records it: its Bash call with run_in_background, and the result
    that names the task ("Command running in background with ID: …", with toolUseResult.backgroundTaskId); or, with
    `agent`, an agent it started in the background, whose result names the agent (isAsync, agentId)."""
    call = f"toolu_bg_{task}"
    name, given = ("Agent", {"description": "Check the build", "prompt": "Check it", "run_in_background": True}) \
        if agent else ("Bash", {"command": "npm run dev", "description": "Start the dev server",
                                "run_in_background": True})
    result = ({"isAsync": True, "status": "async_launched", "agentId": task} if agent else
              {"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": task})
    said = (f"Async agent launched successfully. agentId: {task}" if agent else
            f"Command running in background with ID: {task}. Output is being written to: /private/tmp/tasks/{task}.output")
    _write_turn(transcript, [
        {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
            {"type": "tool_use", "id": call, "name": name, "input": given}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"tool_use_id": call, "type": "tool_result", "content": said, "is_error": False}]},
         "toolUseResult": result}], at)


def background_done(transcript: Path, task: str, status: str = "completed", how: str = "queued",
                    result: str = "") -> None:
    """Claude Code's notification that background work has finished, as 2.1.330 records it: queued for Claude's next
    turn (a queue-operation), attached to a turn under way (a queued_command attachment), or as a turn of its own (a
    user message). A resumed conversation gets one with status stopped for the work its last program left. Claude Code
    writes the same notice again as Claude takes it up; one about a later end says something else, its `result`."""
    note = (f"<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>toolu_bg_{task}</tool-use-id>\n"
            f"<status>{status}</status>\n<summary>Background command \"Start the dev server\" {status}</summary>\n"
            + (f"<result>{result}</result>\n" if result else "") + "</task-notification>")
    line = {"queued": {"type": "queue-operation", "operation": "enqueue", "content": note},
            "attached": {"type": "attachment", "attachment": {"type": "queued_command", "prompt": note,
                                                              "commandMode": "task-notification"}},
            "turn": {"type": "user", "message": {"role": "user", "content": note}}}[how]
    _write_turn(transcript, [line])


def agent_waiting(transcript: Path, task: str, at: Optional[float] = None) -> None:
    """Claude Code's notification that a background agent has stopped while work of its own still runs, as 2.1.337
    records it: its status says completed, and only its summary and note say the agent isn't done."""
    note = (f"<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>toolu_bg_{task}</tool-use-id>\n"
            "<status>completed</status>\n<summary>Agent \"Check the build\" is waiting on its own background work"
            "</summary>\n<note>This agent stopped with background work of its own still running. It may resume on its "
            "own when that work completes or reports, and the same task-id notifies again if it does; the result below "
            "may be interim.</note>\n<result>Waiting for the render.</result>\n</task-notification>")
    _write_turn(transcript, [{"type": "queue-operation", "operation": "enqueue", "content": note}], at)


def resume_agent(transcript: Path, task: str, at: Optional[float] = None) -> None:
    """Claude sending a finished background agent more to do, as 2.1.337 records it: its SendMessage call, and the
    result that names the agent it set running again (resumedAgentId)."""
    call = f"toolu_send_{task}"
    _write_turn(transcript, [
        {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
            {"type": "tool_use", "id": call, "name": "SendMessage", "input": {"to": task, "message": "Go on"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"tool_use_id": call, "type": "tool_result", "content": f"Resuming agent {task[:7]}", "is_error": False}]},
         "toolUseResult": {"success": True, "message": f"Resuming agent {task[:7]}", "resumedAgentId": task}}], at)


def start_monitor(transcript: Path, task: str, at: Optional[float] = None, seconds: int = 3600,
                  persistent: bool = False) -> None:
    """Claude starting a Monitor, as 2.1.337 records it: its call, and the result that names the task, how long it
    watches, and whether it stays for as long as the program runs."""
    call = f"toolu_bg_{task}"
    _write_turn(transcript, [
        {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
            {"type": "tool_use", "id": call, "name": "Monitor", "input": {
                "command": "tail -f render.log", "description": "The render finishing",
                "timeout_ms": seconds * 1000}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"tool_use_id": call, "type": "tool_result", "content": f"Monitor started (task {task}).",
             "is_error": False}]},
         "toolUseResult": {"taskId": task, "timeoutMs": seconds * 1000, "persistent": persistent}}], at)


def ordinary_turns(transcript: Path, size: int, at: Optional[float] = None) -> None:
    """Ordinary turns, as Claude Code 2.1.330 writes them, adding at least `size` bytes to the transcript: a prompt,
    Claude's thinking, its Bash call and the call's result, and its reply, then what it records as the turn ends.
    None starts or finishes background work. Each line has Claude Code's timestamp for `at`, or now."""
    end = (transcript.stat().st_size if transcript.exists() else 0) + size
    turn = 0
    while not transcript.exists() or transcript.stat().st_size < end:
        turn += 1
        call, listed = f"toolu_turn_{turn}", "beats.md\nhook.md\nmusic.md\n" * 20
        _write_turn(transcript, [
            _asked(f"Plan reel {turn}: the hook, the beats and the music"),
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
                {"type": "thinking", "thinking": "Reading the reference first. " * 40, "signature": "fake"}]}},
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
                {"type": "tool_use", "id": call, "name": "Bash",
                 "input": {"command": f"ls reels/{turn}", "description": "List the reel's files"}}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"tool_use_id": call, "type": "tool_result", "content": listed, "is_error": False}]},
             "toolUseResult": {"stdout": listed, "stderr": "", "interrupted": False}},
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
                {"type": "text", "text": f"Reel {turn}, in four beats: the “hook”, the café, the turn. " * 60}]}},
            {"type": "system", "subtype": "stop_hook_summary", "isMeta": False},
            {"type": "system", "subtype": "turn_duration", "isMeta": False}], at)


def fail_turn(transcript: Path, kind: str, text: str) -> str:
    """Claude Code's record of the API error that ended a turn, as its transcripts hold it: a synthetic assistant record
    with the error's kind ("rate_limit" for a usage limit, "server_error", "invalid_request") and what it showed. Its
    uuid."""
    found = str(uuid.uuid4())
    _write_turn(transcript, [{"type": "assistant", "isApiErrorMessage": True, "error": kind, "uuid": found,
                              "message": {"model": "<synthetic>", "content": [{"type": "text", "text": text}]}}])
    return found


def stop_turn(transcript: Path, prompt: str, tool_use: bool = False) -> None:
    """What Claude Code 2.1.330 writes to a transcript when a turn whose reply has begun is stopped from Claude's
    apps: the prompt, the reply so far (for a turn stopped during a tool call, the call and its refused result), then
    its mark. No hook runs for it. A turn stopped before its reply began leaves the prompt alone, with no mark."""
    lines = [_asked(prompt)]
    if tool_use:
        lines += [{"type": "assistant", "message": {"role": "assistant", "content": [
                      {"type": "tool_use", "id": "toolu_stopped", "name": "Bash", "input": {"command": "rm -r old"}}]}},
                  {"type": "user", "message": {"role": "user", "content": [
                      {"type": "tool_result", "tool_use_id": "toolu_stopped", "is_error": True,
                       "content": "The user doesn't want to proceed with this tool use."}]}}]
    else:
        lines.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Looking at the old migrations"}]}})
    mark = "[Request interrupted by user for tool use]" if tool_use else "[Request interrupted by user]"
    lines.append({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": mark}]}})
    _write_turn(transcript, lines)


def release_build(cfg: HostConfig, version: str) -> bytes:
    """A Claude Code release's binary: it answers --version as that release does, and is the host's fake claude for
    everything else."""
    return (f'#!/bin/sh\nif [ "$1" = --version ]; then echo "{version} (Claude Code)"; exit 0; fi\n'
            f'exec {shlex.quote(str(cfg.fake_dir / "claude"))} "$@"\n').encode()


def install_claude(cfg: HostConfig, version: str) -> Path:
    """Claude Code `version` where its own installer keeps it, outside Relay's folders (~/.local/share/claude/versions
    on the mini)."""
    path = cfg.test_tmp / "installed" / "versions" / version
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(release_build(cfg, version))
    path.chmod(0o755)
    return path


class ReleaseServer:
    """Claude's release server as Host.releases fetches from it: `latest`, then each release's manifest and binary
    (release_build). Each URL fetched is noted. One whose end is a key of `fails` raises that error instead."""

    def __init__(self, cfg: HostConfig, latest: str):
        self.cfg = cfg
        self.latest = latest
        self.fetched = []
        self.fails = {}

    def __call__(self, url: str, *args, **kwargs) -> bytes:
        from Host import HostError, releases
        self.fetched.append(url)
        for end, error in self.fails.items():
            if url.endswith(end):
                raise error
        if url == f"{releases.BASE}/latest":
            return f"{self.latest}\n".encode()
        version, _, rest = url[len(releases.BASE) + 1:].partition("/")
        payload = release_build(self.cfg, version)
        if rest == "manifest.json":
            return json.dumps({"platforms": {releases.PLATFORM: {
                "checksum": hashlib.sha256(payload).hexdigest(), "size": len(payload)}}}).encode()
        if rest == f"{releases.PLATFORM}/claude":
            return payload
        raise HostError("Couldn't reach Claude's release server.")


class FakeCheck:
    """The release test (Host.release_check.ReleaseCheck): each run is answered with the next of `results`, and with
    a pass once they run out, and its binary and plan are noted."""

    def __init__(self, *results):
        self.results = list(results)
        self.runs = []

    def run(self, binary: str, plan_id: str):
        from Host.release_check import CheckResult
        self.runs.append((binary, plan_id))
        return self.results.pop(0) if self.results else CheckResult(True, None, PASSED)

    def clear(self) -> bool:
        return True


PASSED = "The server, chat, move and usage steps passed."  # a passing check's detail


def wait_until(condition, timeout: float = 10.0, interval: float = 0.05, message: str = "condition never held"):
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(message)
        time.sleep(interval)
