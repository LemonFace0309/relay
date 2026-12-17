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
# What Claude Code 2.1.339 and later asks in the box's place before it carries on a conversation another account owns
# (Host.accounts), and asks again once Copy is chosen, each option on a line of its own under the title and the one
# chosen marked ❯: "Exit Claude Code" at first, which Enter and Escape would both do, and "Go Back" in the second
# (2.1.350, the mini). Only Host.accounts answers them, and only with Copy and Continue.
ACCOUNT_ASK = "This session belongs to another account"
COPY_ASK = "Copy this session to"  # "Copy this session to <account>?"
# Each known by its title and the options it always has: Copy isn't one, as Claude Code leaves it out for a conversation
# an organization keeps from being copied.
ACCOUNT_QUESTIONS = {ACCOUNT_ASK: ("Exit Claude Code", "Change login"), COPY_ASK: ("Continue", "Go Back")}
ACCOUNT_REACH = 12  # lines under the title an option can be on: the second's sentence wraps in a narrowed window
# What a claude starting with the Claude in Chrome extension installed asks in place of its prompt (2.1.332), whose
# Escape keeps browser tools off, as they were. Only the usage reader answers it (Host.usage_probe): it isn't among
# the QUESTIONS, so a chat window's screen is read as before. Its words run to more lines than a QUESTION's in a
# narrowed window, so its options are looked for further below its title.
CHROME_ASK = "Claude in Chrome extension detected"
CHROME_OPTIONS = ("No, keep browser tools off", "Yes, use my browser")
ENABLE_ASK = "Enable Remote Control? (y/n)"  # asked once per account, at the bottom of the screen
PERMISSION_ASK = "Do you want to proceed?"  # what Claude Code asks in the box's place before a tool runs, unallowed
# What the footer adds while a turn runs ("⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt · ← for
# agents"), and drops once it's over.
UNDER_WAY = "esc to interrupt"
# Claude Code 2.1.334 starts with an announcement in place of its prompt box for about 60 seconds, which closes itself
# (and on Escape, which changes no setting: Enter would pick its first option). Its last line is "Enter to confirm ·
# Esc to close", with " · Closes in 19s" after it from about 40 s on. Relay presses Escape on it, never faster than
# every NOTICE_EVERY seconds.
CLOSES = "Esc to close"
NOTICE_EVERY = 3.0
# The first line of the list of a conversation's agents that Claude Code 2.1.337 draws under the prompt box's footer,
# after a blank line, while agents it started in the background are listed: the main thread, with its sign
# ("⏺ main"). Each agent follows, a line of its own ("◯ general-purpose  Checking p2-quiet.sh …").
AGENTS = re.compile(r"\S\s+main")
# What a screen captured with its colours (HostTmux.capture with colours) draws them with, and a run of dim text,
# which Claude Code 2.1.337 draws its suggestion of what to ask next in: up to the code that ends it, or the line's end.
COLOURS = re.compile(r"\x1b\[[0-9;:]*m")
DIM = re.compile(r"\x1b\[2m.*?(?=\x1b\[(?:0|22)?m|$)")
REMOTE_ACTIVE = "/remote-control is active"  # what 2.1.330 says once a chat's Remote Control is on, as it records it


def _top_rule(line: str) -> bool:
    """Whether the line is the box's top rule: a plain one, or one carrying the conversation's name between runs of
    ─, however short a long name, or a window an attached terminal narrowed, leaves them. A reply of words and dashes
    isn't one: only the name sits between runs of ─, and the rest of the box must follow (_under_boxes)."""
    return bool(RULE.fullmatch(line) or TITLED_RULE.fullmatch(line))


def _without_agents(screen: str) -> str:
    """The screen above the list of the conversation's agents at its bottom (AGENTS), which is the last of what's
    drawn under a blank line, or the whole screen when it shows none."""
    lines = screen.rstrip().splitlines()
    blank = next((i for i in range(len(lines) - 1, -1, -1) if not lines[i].strip()), None)
    if blank is not None and blank + 1 < len(lines) and AGENTS.fullmatch(lines[blank + 1].strip()):
        return "\n".join(lines[:blank])
    return screen


def _boxes(screen: str) -> list:
    """Each prompt box at the bottom of the screen, as the index of its "❯" line among the screen's lines and the
    lines under it, at most three of them, above the list of agents that may follow (_without_agents). A box is a top
    rule (_top_rule), a line starting "❯" (empty, typed, or a placeholder), the indented lines of a draft that runs on
    below it, as a prompt of two lines Claude Code puts back in the box does, and a plain rule."""
    every = _without_agents(screen).splitlines()
    shown = [i for i, line in enumerate(every) if line.strip()]  # where each line drawn is on the screen
    drawn = [every[i].rstrip() for i in shown]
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
            found.append((shown[start], lines[end + 1:]))
    return found


def _under_boxes(screen: str) -> list:
    """The lines under each prompt box at the bottom of the screen (_boxes)."""
    return [below for _, below in _boxes(screen)]


def typed_in_box(screen: str) -> str:
    """What's typed in Claude's prompt box at the bottom of a screen captured with its colours (COLOURS): its "❯"
    line's text, without what Claude Code draws there dim, its suggestion of what to ask next, which typing replaces.
    "" when nothing is typed, or no box is up."""
    raw = screen.splitlines()
    boxes = _boxes("\n".join(COLOURS.sub("", line) for line in raw))
    if not boxes:
        return ""
    after = raw[max(index for index, _ in boxes)].split("\u276f", 1)[-1]
    return COLOURS.sub("", DIM.sub("", after)).replace("\xa0", " ").strip()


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
    for title, options in QUESTIONS.items():
        if _shows(lines, title, options, reach=7):
            return title
    question = account_question(screen)
    if question is not None:
        return question
    shown = [line for line in lines if line]
    return ENABLE_ASK if shown and shown[-1].endswith(ENABLE_ASK) else None


def account_question(screen: str) -> Optional[str]:
    """Which of Claude Code's questions about a conversation another account owns is on the screen (ACCOUNT_QUESTIONS):
    COPY_ASK once Copy was chosen, else ACCOUNT_ASK, each known by its title with its own options below it, or None. A
    reply that only quotes a title isn't one."""
    lines = [line.strip() for line in screen.splitlines()]
    for title in (COPY_ASK, ACCOUNT_ASK):
        if _shows(lines, title, ACCOUNT_QUESTIONS[title], reach=ACCOUNT_REACH):
            return title
    return None


def chosen(screen: str, title: str) -> Optional[str]:
    """The option a question in the box's place has chosen, in its own words, without the ❯ that marks it: the first
    line so marked under the last line that holds the question's title. None when the screen shows no such line."""
    lines = [line.strip() for line in screen.splitlines()]
    at = max((i for i, line in enumerate(lines) if title in line), default=None)
    if at is None:
        return None
    return next((line[1:].strip() for line in lines[at + 1:at + 1 + ACCOUNT_REACH] if line.startswith("\u276f")), None)


def chrome_asking(screen: str) -> bool:
    """Whether a starting claude is asking whether to use Claude in Chrome (CHROME_ASK), known as asking() knows its
    questions: by its title, with its own options on lines below it."""
    return _shows([line.strip() for line in screen.splitlines()], CHROME_ASK, CHROME_OPTIONS, reach=12)


def closing_notice(screen: str) -> bool:
    """Whether a notice Claude Code closes itself is on the screen in place of its prompt box (CLOSES): no box is up,
    and the bottom line, the only one read, says Esc closes it, with or without its countdown after."""
    shown = [line.strip() for line in screen.splitlines() if line.strip()]
    return bool(shown) and not prompt_up(screen, footer=None) and bool(
        re.search(r"\bEsc to close(?: \u00b7 Closes in \d+s)?$", shown[-1]))


def chrome_question(screen: str) -> bool:
    """Whether a starting claude is asking whether to use Claude in Chrome (chrome_asking) in place of its prompt box:
    one that a reply quotes above a live box isn't."""
    return chrome_asking(screen) and not prompt_up(screen, footer=None)


def escape_closes(screen: str) -> bool:
    """Whether what stands in the prompt box's place is one Escape answers, and answers harmlessly: a notice Claude
    Code closes itself, or the Claude in Chrome question, whose Escape keeps browser tools off, as they were. Neither
    takes the first Escape it is sent every time, as one that isn't taking keys yet loses it, so Relay presses again
    every NOTICE_EVERY seconds while it shows."""
    return closing_notice(screen) or chrome_question(screen)


def _shows(lines: list, title: str, options: tuple, reach: int) -> bool:
    """Whether a line holds the question's title, with each of its options on one of the `reach` lines below it."""
    return any(title in line and all(any(_option(text, label) for text in lines[i + 1:i + 1 + reach])
                                     for label in options)
               for i, line in enumerate(lines))


def _option(text: str, label: str) -> bool:
    """Whether the line is a question's option with this label: "❯ 1. Resume", "2. Start a new conversation"."""
    return bool(re.match(r"(?:[\u276f\u203a>]\s*)?(?:\d+\.\s*)?" + re.escape(label) + r"(?:\s|$)", text))

