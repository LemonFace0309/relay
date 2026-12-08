"""What Relay tells Charles of a chat, in the words every screen shows. A notice names the chat (chat_name), and one
that waits for him ends with the command that brings it back on the mini (by_hand). Each is a pure function of the
chat's row and what happened to it, which Host.sessions stores (HostDB.notice)."""
from __future__ import annotations

from Host import access
from Host.ingest import CONTINUE_BACKGROUND
from Host.titles import custom_title, readable_title

import os
from typing import Optional

# What Relay did to a chat's program, as a notice says it.
_DID = {"move": "moved", "restart": "restarted", "stop": "stopped"}


def chat_name(row: dict) -> str:
    """How a notice names a session: its folder and title ("gleam: Fix the login screen"), or whichever it has, else
    its id. The title is the one Claude's apps list it by (custom_title), so Charles can find it there, else Relay's
    own (its first prompt). Every caller passes at least {"id": …}, a session's row that's gone among them."""
    folder = os.path.basename(row.get("cwd") or "")
    title = custom_title(row.get("transcript")) or readable_title(row.get("title") or "") or None
    return f"{folder}: {title}" if folder and title else title or folder or row["id"]


def chat_list(names: list, most: int = 3) -> str:
    """Chats named as a sentence lists them, the first `most` by name and how many more: "a, b and c", "a, b, c and 2
    others"."""
    shown = names[:most] + ([f"{len(names) - most} others"] if len(names) > most + 1 else names[most:])
    return " and ".join(filter(None, (", ".join(shown[:-1]), shown[-1]))) if shown else ""


def by_hand(command: str, sid: str) -> str:
    """A command to run on the mini for a chat, with the short ID the command line takes: "python3 -m Host resume
    7f3c9a1e" brings it back, as no screen of Relay's has a Resume (Ruling 27), and "attach" shows its window. A
    notice ends with it, whole, to copy."""
    return f"python3 -m Host {command} {sid[:8]}"


def _sentence(text: str) -> str:
    """The text, ending as a sentence does."""
    return text if text.endswith((".", "!", "?", "…")) else text + "."


def cut_turn(continuing: object) -> str:
    """What a notice adds when a continue message waited for the chat (`continuing`, its prompt or the prompts): its
    cut-off turn won't carry on, or the background work a stop cut won't be restarted."""
    if not continuing:
        return ""
    prompts = continuing if isinstance(continuing, list) else [continuing]
    if any(prompt.get("text") == CONTINUE_BACKGROUND for prompt in prompts):
        return ", and its stopped background work won't be restarted"
    return ", and its cut-off turn won't carry on"


def _lead(name: str, cause: str) -> str:
    """How a notice opens on what cut the chat's turn off: "Relay moved …" for a "move", "Relay restarted …" for a
    "restart", and "… ended" for a program that ended on its own ("end")."""
    return f"{name} ended" if cause == "end" else f"Relay {_DID[cause]} {name}"


def unanswered(row: dict, cause: str) -> str:
    """A turn under way when its program stopped didn't carry on, as Claude hadn't begun to answer its prompt
    (Sessions.tell_unanswered)."""
    so = "Relay didn't send it on when it came back." if cause == "end" else "it didn't send it on."
    return (f"{_lead(chat_name(row), cause)} before Claude answered its last prompt, so {so} Send it again if you "
            "still want it.")


def kept(row: dict, cause: str) -> str:
    """A cut-off turn didn't carry on, though Claude had begun to answer, as it was waiting for Charles
    (Sessions.tell_kept)."""
    so = "Relay didn't carry it on when it came back." if cause == "end" else "it didn't carry on."
    return (f"{_lead(chat_name(row), cause)} while Claude was waiting for you, so {so} Reply to Claude there if you "
            "still want it to go on.")


def cut_short(row: dict, cut: str, stopped: Optional[str] = None, lost: bool = False,
              background: bool = False) -> str:
    """A cut-off turn didn't carry on (Sessions._cut_short): the program its continue message waited for ended first,
    on its own, or as Relay stopped it (`stopped`: "move", "restart" or "stop"), or the message was `lost` on its way
    to Claude Code. `cut` is what cut the turn off: "move", "restart", or "end" for a program that ended on its own.
    With `background`, the message was the one asking Claude to restart the background work a move or a restart
    stopped (CONTINUE_BACKGROUND)."""
    if background:
        if lost:
            ended = "its message didn't reach Claude Code"
        elif stopped is None:
            ended = "Claude Code ended there first"
        else:
            ended = f"Relay {_DID[stopped]} it" + (" again" if stopped == cut else "") + " first"
        return (f"The {cut} stopped background work in {chat_name(row)}, and Relay couldn't ask Claude to restart it: "
                f"{ended}. Ask Claude there to start it again if you still want it.")
    if lost:
        ended = "Relay's continue message didn't reach Claude Code"
    elif stopped is None:
        ended = "Claude Code ended there" + (" again" if cut == "end" else "") + " before Relay could continue it"
    else:
        ended = f"Relay {_DID[stopped]} it" + (" again" if stopped == cut else "") + " before it could continue"
    by = "" if cut == "end" else f" by the {cut}"
    return (f"Claude's reply in {chat_name(row)} was cut off{by} and didn't carry on: {ended}. Ask Claude to continue "
            "if you still want it.")


def stopped_mid_turn(row: dict) -> str:
    """A chat whose program ended mid-turn without Charles ending it, which waits for him (Sessions._rest)."""
    return (f"Claude Code stopped mid-turn in {chat_name(row)}. Bring it back on {access.where()} with: "
            f"{by_hand('resume', row['id'])}")


def folder_removed(row: dict) -> str:
    """A server's chat that stopped mid-turn as its folder was removed from Relay (Sessions._rest_ended)."""
    return (f"{chat_name(row)} stopped mid-turn because its folder was removed from Relay. Bring it back on {access.where()} "
            f"with: {by_hand('resume', row['id'])}")


def window_kept(row: dict) -> str:
    """Relay's own window for a chat another program took up won't close (Sessions.yield_window)."""
    return (f"{chat_name(row)} was opened in another program on {access.where()}, but Relay's own window for it won't close, "
            f"so both have it open. Relay keeps trying. See it with: {by_hand('attach', row['id'])}")


def window_closed(row: dict) -> str:
    """Relay closed its own window for a chat another program took up (Sessions.yield_window)."""
    return f"{chat_name(row)} was opened in another program on {access.where()}, so Relay closed its own window for it."


def unchecked(row: dict, continuing: object) -> str:
    """A chat that didn't come back, as Relay couldn't list the mini's programs to see who has it open
    (Sessions._bring_back)."""
    return (f"Relay couldn't check whether another program on {access.where()} has {chat_name(row)} open, so it didn't start "
            f"it again{cut_turn(continuing)}. Try again on {access.where()} with: {by_hand('resume', row['id'])}")


def held(row: dict, continuing: object) -> str:
    """A chat that didn't come back, as another program on the mini has it open (Sessions._bring_back)."""
    return (f"{chat_name(row)} is open in another program on {access.where()}, so Relay didn't start it again"
            f"{cut_turn(continuing)}. Once it's closed there, bring it back with: {by_hand('resume', row['id'])}")


def start_failed(row: dict, continuing: object) -> str:
    """A chat Relay couldn't start again (Sessions._bring_back)."""
    return (f"Relay couldn't start {chat_name(row)} again{cut_turn(continuing)}. Try again on {access.where()} with: "
            f"{by_hand('resume', row['id'])}")


def not_at_prompt(row: dict, why: str, background: bool = False) -> str:
    """A chat window that wasn't at Claude's prompt in time for its continue message (Sessions._hold): the question
    Claude Code asks there, by its title, or "prompt" for anything else. With `background`, the message was the one
    about the background work a stop cut (CONTINUE_BACKGROUND)."""
    state = (f'Claude Code is asking "{why}" in its window' if why != "prompt"
             else "its window isn't at Claude's prompt")
    missed = (f"couldn't ask Claude to restart the background work in {chat_name(row)}" if background
              else f"didn't carry on the cut-off turn in {chat_name(row)}")
    return f"Relay {missed}: {state}. See it with: {by_hand('attach', row['id'])}"


def remote_failed(row: dict, continuing: object, said: str) -> str:
    """A chat window whose Remote Control didn't come on, which Relay stopped (Sessions.watch_remote), with what Claude
    Code `said` of it, if anything."""
    text = f"Remote Control didn't start for {chat_name(row)}, so Relay stopped it there{cut_turn(continuing)}."
    if said:
        text += f" Claude Code said: {_sentence(said[:200])}"
    return text + f" Try again on {access.where()} with: {by_hand('resume', row['id'])}"


# What a stop of a chat's program would cut, as Sessions.under_way says it, in a notice's words.
_RUNS = {"turn": "a reply", "background": "background work"}
# What Restart now does to what runs, as the notice that offers it says (restart_waits).
_RESTART_NOW = ("Restart now stops it: replies pick up where they stopped, and Relay asks Claude to restart the "
                "background work where it can.")


def restart_waits(busy: list, refusing: list, settings: bool, version: Optional[str]) -> str:
    """The warning that asks Charles whether to restart now (HostApp._ask): what waits to restart and why, the chats
    whose work holds it, each `busy` as (its row, "turn" or "background"), and what Restart now would stop. Relay never
    stops that work on its own. `refusing` names the folders whose server takes no new chat meanwhile; `settings`, a
    restart for Relay's settings, which starts every folder and chat window again; `version`, the Claude Code that
    goes in."""
    if refusing:
        one = len(refusing) == 1
        lead = (f"New chats in {chat_list(refusing)} fail until {'its server restarts' if one else 'their servers restart'}"
                ", as Relay's settings file changed.")
    elif settings:
        lead = "Relay Host's update needs every folder and chat to restart."
    else:
        lead = f"Claude Code {version} is ready."
    if settings and version:
        lead += f" Claude Code {version} goes in with it."
    named = chat_list([f"{chat_name(row)} ({_RUNS.get(runs, runs)})" for row, runs in busy])
    waits = "to install it" if not settings else "to restart"
    return f"{lead} Relay waits {waits} until this work is done: {named}. {_RESTART_NOW}"


def runs_on(folder: str, busy: list) -> str:
    """The warning that a folder's server ended unseen while chats it ran still work without it, each `busy` as (its
    row, "turn" or "background") (Sessions.running_on): Relay waits for that work before it brings them back, and
    never stops it to."""
    named = chat_list([f"{chat_name(row)} ({_RUNS.get(runs, runs)})" for row, runs in busy])
    one = len(busy) == 1
    return (f"The Remote Control server for {folder} stopped, but this work runs on without it: {named}. Relay brings "
            f"{'that chat' if one else 'those chats'} back in {'a window of its own' if one else 'windows of their own'}"
            f" once the work is done, and Claude's apps show {'it' if one else 'them'} disconnected until then.")
