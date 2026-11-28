"""What Claude Code 2.1.330 draws in an interactive window, as Relay reads it off the screen."""
from __future__ import annotations

import re
from typing import Optional

# The prompt box at idle, which a question takes the place of: a rule, its "❯" input line, a rule, and the footer,
# which in bypass names the mode ("⏵⏵ bypass permissions on (shift+tab to cycle)").
RULE = re.compile(r"\u2500{8,}")
# 2.1.332 writes a named conversation's name into the box's top rule, as a run of its own padded by a space each side
# ("──── Relay probe ─"): a session started with --name, and one resumed with the name its transcript keeps.
TITLED_RULE = re.compile(r"(\u2500+) [^\u2500\s](?:[^\u2500]*[^\u2500\s])? (\u2500+)")
BYPASS_FOOTER = ("\u23f5\u23f5", "bypass permissions on")
# The mode footer starts with its mode's sign: ⏵⏵ for accepting edits or bypass, ⏸ for plan mode. With a status
# line, 2.1.332 draws the status line's output first under the box and the mode footer after it.
MODE_SIGNS = ("\u23f5\u23f5", "\u23f8")
# Questions Claude Code can ask in a resumed window, each known by its title and the options it draws below it. They
# take any key: Relay's Enter would answer one.
QUESTIONS = {"Resume this conversation?": ("Resume", "Start a new conversation")}
ENABLE_ASK = "Enable Remote Control? (y/n)"  # asked once per account, at the bottom of the screen
PERMISSION_ASK = "Do you want to proceed?"  # what Claude Code asks in the box's place before a tool runs, unallowed
# What the footer adds while a turn runs ("⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt · ← for
# agents"), and drops once it's over.
UNDER_WAY = "esc to interrupt"
REMOTE_ACTIVE = "/remote-control is active"  # what 2.1.330 says once a chat's Remote Control is on, as it records it
# What 2.1.332 shows, as it records it (Host.transcripts.ended_in_apps), when a chat window's chat is ended or archived
# in Claude's apps: "Remote Control disconnected — this session was ended or archived from another device or app
# (code 4090)". Only its Remote Control disconnects, and its program runs on.
DISCONNECTED = re.compile(r"Remote Control disconnected\b.*\(code 4090\)")


def _top_rule(line: str) -> bool:
    """Whether the line is the box's top rule: a plain one, or one carrying the conversation's name between runs of
    ─, however short a long name, or a window an attached terminal narrowed, leaves them. A reply of words and dashes
    isn't one: only the name sits between runs of ─, and the rest of the box must follow (_under_boxes)."""
    return bool(RULE.fullmatch(line) or TITLED_RULE.fullmatch(line))


def _under_boxes(screen: str) -> list:
    """The lines under each prompt box at the bottom of the screen, at most three of them. A box is a top rule
    (_top_rule), a line starting "❯" (empty, typed, or a placeholder), the indented lines of a draft that runs on
    below it, as a prompt of two lines Claude Code puts back in the box does, and a plain rule."""
    drawn = [line.rstrip() for line in screen.splitlines() if line.strip()]
    lines = [line.strip() for line in drawn]
    found = []
    for end in range(len(lines) - 1, max(0, len(lines) - 4) - 1, -1):  # the bottom rule, at most three lines up
        if not RULE.fullmatch(lines[end]):
            continue
        start = end - 1
        while start > 0 and drawn[start][:1].isspace() and not lines[start].startswith("\u276f") \
                and not RULE.fullmatch(lines[start]):
            start -= 1  # a line of the draft, run on below the box's "❯" line
        if start > 0 and lines[start].startswith("\u276f") and _top_rule(lines[start - 1]):
            found.append(lines[end + 1:])
    return found


def _mode(below: list) -> Optional[str]:
    """The mode footer among the lines under a box: the first that starts with a mode's sign. A status line can print
    anything, the footer's own words among them, so no other line counts."""
    return next((line for line in below if line.startswith(MODE_SIGNS)), None)


def prompt_up(screen: str, footer: Optional[tuple] = BYPASS_FOOTER) -> bool:
    """Whether Claude's prompt box is at the bottom of the screen. With `footer`, the mode footer under it has one of
    its signs; with None, the mode can be any, or show no footer at all."""
    return any(footer is None or any(sign in (_mode(below) or "") for sign in footer)
               for below in _under_boxes(screen))


def turn_under_way(screen: str) -> bool:
    """Whether the mode footer under Claude's prompt box says a turn is running, which Escape would stop."""
    return any(UNDER_WAY in (_mode(below) or "") for below in _under_boxes(screen))


def asking(screen: str) -> Optional[str]:
    """The question Claude Code is asking on the screen, if it's one Relay knows: by its title with its own options
    on lines below it, or the Enable prompt waiting on the bottom line. A reply that only quotes a title isn't one."""
    lines = [line.strip() for line in screen.splitlines()]
    for i, line in enumerate(lines):
        for title, options in QUESTIONS.items():
            below = lines[i + 1:i + 8]
            if title in line and all(any(_option(text, label) for text in below) for label in options):
                return title
    shown = [line for line in lines if line]
    return ENABLE_ASK if shown and shown[-1].endswith(ENABLE_ASK) else None


def _option(text: str, label: str) -> bool:
    """Whether the line is a question's option with this label: "❯ 1. Resume", "2. Start a new conversation"."""
    return bool(re.match(r"(?:[\u276f\u203a>]\s*)?(?:\d+\.\s*)?" + re.escape(label) + r"(?:\s|$)", text))


def shows_ended_in_apps(screen: str) -> bool:
    """Whether the screen shows the chat's Remote Control disconnected as it was ended or archived in Claude's apps,
    below the last line that says its Remote Control is active: a run that connects again says so below it."""
    for line in reversed(screen.splitlines()):
        if REMOTE_ACTIVE in line:
            return False
        if DISCONNECTED.search(line):
            return True
    return False
