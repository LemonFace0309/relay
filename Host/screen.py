"""What Claude Code 2.1.330 draws in an interactive window, as Relay reads it off the screen."""
from __future__ import annotations

import re
from typing import Optional

# The prompt box at idle, which a question takes the place of: a rule, its "❯" input line, a rule, and the footer,
# which in bypass names the mode ("⏵⏵ bypass permissions on (shift+tab to cycle)").
RULE = re.compile(r"\u2500{8,}")
BYPASS_FOOTER = ("\u23f5\u23f5", "bypass permissions on")
# What the footer adds while a turn runs ("⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt · ← for
# agents"), and drops once it's over.
UNDER_WAY = "esc to interrupt"


def _footers(screen: str) -> list:
    """The footer of each prompt box at the bottom of the screen: a rule, a line starting "❯" (empty, typed, or a
    placeholder), a rule, then at most three lines, the first of them the footer ("" when there are none)."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    found = []
    for i in range(max(0, len(lines) - 6), len(lines) - 2):
        if RULE.fullmatch(lines[i]) and lines[i + 1].startswith("\u276f") and RULE.fullmatch(lines[i + 2]):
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
