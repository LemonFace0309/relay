from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host.screen import prompt_up, turn_under_way  # noqa: E402

RULE = "\u2500" * 60
BYPASS = "  \u23f5\u23f5 bypass permissions on (shift+tab to cycle)"


def screen(*lines):
    return "\n".join(lines) + "\n"


class ScreenTests(unittest.TestCase):
    def test_claudes_prompt_box_is_up_in_the_mode_asked_for(self):
        bypass = screen("Ready", "", RULE, "\u276f ", RULE, BYPASS)
        default = screen("Welcome back", "", RULE, '\u276f Try "write a test for <filepath>"', RULE,
                         "  ? for shortcuts")
        self.assertTrue(prompt_up(bypass))
        self.assertFalse(prompt_up(default))  # a chat window runs in bypass: any other footer isn't its own
        self.assertTrue(prompt_up(default, footer=None))
        self.assertTrue(prompt_up(bypass, footer=None))
        self.assertTrue(prompt_up(screen("Update installed", RULE, "\u276f ", RULE), footer=None))  # no footer at all

    def test_a_question_in_the_boxs_place_is_no_prompt(self):
        theme = screen("Choose the text style that looks best with your terminal", "", " \u276f 1. Dark mode",
                       "   2. Light mode")
        resume = screen(RULE, "Resume this conversation?", RULE, "\u276f 1. Resume", "  2. Start a new conversation")
        for shown in (theme, resume, ""):
            with self.subTest(shown=shown):
                self.assertFalse(prompt_up(shown, footer=None))

    def test_a_box_with_more_than_its_footer_below_is_no_prompt(self):
        self.assertFalse(prompt_up(screen(RULE, "\u276f ", RULE, BYPASS, "a", "b", "c")))
        self.assertFalse(prompt_up(screen(RULE, "\u276f ", RULE, "a", "b", "c", "d"), footer=None))

    def test_a_named_conversations_box_carries_its_name_in_its_top_rule(self):
        # Claude Code 2.1.332 in a 200-column window, for a session started with --name "Relay probe", and resumed.
        named = screen("─" * 186 + " Relay probe ─", '❯ Try "create a util logging.py that…"',
                       "─" * 200, BYPASS + " · ← for agents")
        self.assertEqual([len(line) for line in named.splitlines()], [200, 38, 200, 62])
        self.assertTrue(prompt_up(named))
        self.assertFalse(turn_under_way(named))
        # A long name leaves little rule, the end of it most of all.
        long = "A conversation with a name as long as a sentence, about the release check on the mini"
        self.assertTrue(prompt_up(screen("─" * 6 + f" {long} " + "─" * 2, "❯ ", RULE, BYPASS)))
        self.assertFalse(prompt_up(screen("─" * 5 + f" {long} " + "─" * 2, "❯ ", RULE, BYPASS)))
        # Only the top rule carries it.
        self.assertFalse(prompt_up(screen(RULE, "❯ ", "─" * 40 + " Relay probe ─", BYPASS)))

    def test_a_reply_of_words_and_dashes_is_no_rule(self):
        for top in ("Results ──────────",
                    "────────── done",
                    "──── a ──── b ────",
                    "──────────Relay probe─",
                    "──────────  ─"):
            with self.subTest(top=top):
                self.assertFalse(prompt_up(screen(top, "❯ ", RULE, BYPASS)))

    def test_a_status_line_comes_first_under_the_box_and_the_mode_footer_after_it(self):
        # Claude Code 2.1.332 in a 200-column window, for a session with a status line, as every chat of Relay's has.
        status = "  Haiku 5.5 · 7d 42%"
        idle = ["─" * 200, '❯ Try "create a util logging.py that…"', "─" * 200, status,
                BYPASS + " · ← for agents"]
        running = ["✶ Transfiguring… (5s · ↓ 94 tokens)", "─" * 200, "❯ ",
                   "─" * 200, status, BYPASS + " · esc to interrupt"]
        self.assertEqual([len(line) for line in idle], [200, 38, 200, 20, 62])
        self.assertEqual([len(line) for line in running], [35, 200, 2, 200, 20, 66])
        named = "─" * 186 + " Relay probe ─"  # with item 5's top rule, as a named chat draws it
        for top, shown in (("plain", idle), ("named", [named] + idle[1:])):
            with self.subTest(top=top, turn="idle"):
                self.assertTrue(prompt_up(screen(*shown)))
                self.assertFalse(turn_under_way(screen(*shown)))
        for top, shown in (("plain", running), ("named", running[:1] + [named] + running[2:])):
            with self.subTest(top=top, turn="running"):
                self.assertTrue(prompt_up(screen(*shown)))
                self.assertTrue(turn_under_way(screen(*shown)))

    def test_only_the_line_that_starts_with_the_modes_sign_is_its_footer(self):
        # A status line can print anything, the footer's words among them.
        says = "  bypass permissions on · esc to interrupt"
        self.assertFalse(prompt_up(screen(RULE, "❯ ", RULE, says)))
        self.assertFalse(turn_under_way(screen(RULE, "❯ ", RULE, says)))
        self.assertTrue(prompt_up(screen(RULE, "❯ ", RULE, says, BYPASS)))
        self.assertFalse(turn_under_way(screen(RULE, "❯ ", RULE, says, BYPASS)))
        # Plan mode's footer starts with its own sign: a box, but not in bypass.
        plan = "  ⏸ plan mode on (shift+tab to cycle)"
        self.assertFalse(prompt_up(screen(RULE, "❯ ", RULE, "  Haiku 5.5", plan)))
        self.assertTrue(prompt_up(screen(RULE, "❯ ", RULE, "  Haiku 5.5", plan), footer=None))
        self.assertTrue(turn_under_way(screen(RULE, "❯ ", RULE, "  Haiku 5.5", plan + " · esc to interrupt")))

    def test_the_footer_says_when_a_turn_is_under_way(self):
        # Claude Code 2.1.330 and 2.1.332, as they draw a turn running, and the same box at idle.
        running = screen("Counting\u2026", RULE, "\u276f ", RULE,
                         BYPASS + " \u00b7 esc to interrupt \u00b7 \u2190 for agents")
        idle = screen("Done.", RULE, "\u276f ", RULE, BYPASS)
        self.assertTrue(turn_under_way(running))
        self.assertTrue(prompt_up(running))  # the box is up while it runs: only the footer tells the two apart
        self.assertFalse(turn_under_way(idle))
        # A reply that only quotes the words, above an idle box, isn't a turn under way.
        self.assertFalse(turn_under_way(screen("Press esc to interrupt a turn.", RULE, "\u276f ", RULE, BYPASS)))
        self.assertFalse(turn_under_way(screen("esc to interrupt")))


if __name__ == "__main__":
    unittest.main()
