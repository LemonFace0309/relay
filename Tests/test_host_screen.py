from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host.screen import prompt_up  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
