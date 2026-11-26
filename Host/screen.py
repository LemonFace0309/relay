"""What Claude Code 2.1.330 draws in an interactive window, as Relay reads it off the screen."""
from __future__ import annotations

import re
from typing import Optional

# The prompt box at idle, which a question takes the place of: a rule, its "❯" input line, a rule, and the footer,
# which in bypass names the mode ("⏵⏵ bypass permissions on (shift+tab to cycle)").
RULE = re.compile(r"\u2500{8,}")
BYPASS_FOOTER = ("\u23f5\u23f5", "bypass permissions on")


def prompt_up(screen: str, footer: Optional[tuple] = BYPASS_FOOTER) -> bool:
    """Whether Claude's prompt box is at the bottom of the screen: a rule, a line starting "❯" (empty, typed, or a
    placeholder), a rule, then at most three lines. With `footer`, the first of those is the footer naming the mode,
    with one of its signs; with None, the mode can be any."""
    lines = [line.strip() for line in screen.splitlines() if line.strip()]
    for i in range(max(0, len(lines) - 6), len(lines) - 2):
        if not (RULE.fullmatch(lines[i]) and lines[i + 1].startswith("\u276f") and RULE.fullmatch(lines[i + 2])):
            continue
        below = lines[i + 3:]
        if len(below) <= 3 and (footer is None or (below and any(sign in below[0] for sign in footer))):
            return True
    return False
