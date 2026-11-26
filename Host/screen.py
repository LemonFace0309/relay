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
# What the footer adds while a turn runs ("⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt · ← for
# agents"), and drops once it's over.
UNDER_WAY = "esc to interrupt"


def _top_rule(line: str) -> bool:
    """Whether the line is the box's top rule: a plain one, or one carrying the conversation's name, with at least
    eight ─ in all. A reply of words and dashes isn't one: only the name sits between runs of ─."""
    if RULE.fullmatch(line):
        return True
    titled = TITLED_RULE.fullmatch(line)
    return bool(titled) and len(titled.group(1)) + len(titled.group(2)) >= 8


def _footers(screen: str) -> list:
    """The footer of each prompt box at the bottom of the screen: a top rule (_top_rule), a line starting "❯" (empty,
    typed, or a placeholder), a plain rule, then at most three lines, the first of them the footer ("" when there are
    none)."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    found = []
    for i in range(max(0, len(lines) - 6), len(lines) - 2):
        if _top_rule(lines[i]) and lines[i + 1].startswith("\u276f") and RULE.fullmatch(lines[i + 2]):
            below = lines[i + 3:]
            if len(below) <= 3:
                found.append(below[0] if below else "")
    return found


def prompt_up(screen: str, footer: Optional[tuple] = BYPASS_FOOTER) -> bool:
    """Whether Claude's prompt box is at the bottom of the screen. With `footer`, the line under it names the mode,
    with one of its signs; with None, the mode can be any."""
    return any(footer is None or any(sign in found for sign in footer) for found in _footers(screen))


def turn_under_way(screen: str) -> bool:
    """Whether the footer under Claude's prompt box says a turn is running, which Escape would stop."""
    return any(UNDER_WAY in found for found in _footers(screen))
