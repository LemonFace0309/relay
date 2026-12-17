from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host.screen import (ACCOUNT_ASK, COPY_ASK, account_question, asking, chosen, chrome_asking,  # noqa: E402
                         closing_notice, escape_closes, prompt_up, turn_under_way, typed_in_box)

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
        # So does a window an attached terminal narrowed: a dash each side is still the box's rule (E8).
        self.assertTrue(prompt_up(screen("─" * 2 + f" {long} " + "─", "❯ ", RULE, BYPASS)))
        # Only the top rule carries it.
        self.assertFalse(prompt_up(screen(RULE, "❯ ", "─" * 40 + " Relay probe ─", BYPASS)))

    def test_a_draft_that_runs_on_below_the_boxs_first_line_is_still_in_the_box(self):   # E8 (hunt 2B m1)
        # A prompt of two lines that Claude Code put back in the box when Charles stopped it before Claude's first
        # reply, and a long one that wraps: the lines after the first are indented under it.
        for draft in (["❯ Count from 1 to 3000,", "  one number per line"],
                      ["❯ Fix the login screen: the form posts twice, and the button stays grey after the",
                       "  error comes back, so nobody can try again without", "  reloading", "  the page"]):
            with self.subTest(lines=len(draft)):
                shown = screen("Done.", RULE, *draft, RULE, "  Haiku 5.5 · 7d 42%", BYPASS + " · ← for agents")
                self.assertTrue(prompt_up(shown))
                self.assertFalse(turn_under_way(shown))
                self.assertTrue(turn_under_way(shown.replace("← for agents", "esc to interrupt · ← for agents")))
        # Lines that aren't indented under a "❯" line aren't a draft: a reply between rules isn't a box.
        self.assertFalse(prompt_up(screen(RULE, "Results", "  all passed", RULE, BYPASS)))
        self.assertFalse(prompt_up(screen(RULE, "❯ first", "second", RULE, BYPASS)))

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

    def test_the_list_of_agents_under_the_boxs_footer_leaves_the_box_at_the_bottom(self):
        # Claude Code 2.1.337 in a 200-column window whose chat started agents in the background, captured on the mini
        # on 5 December: under the footer, after a blank line, its list of the conversation's agents, the main
        # thread first.
        status = "  Opus 5.5 · 5h 100% · 7d 26%"
        footer = "  ⏵⏵ bypass permissions on · 3 shells · ⧉ Pathlete for Apple Watch · ↓ to manage"
        agents = ("  ⏺ main",
                  "  ◯ general-purpose       Checking p2-quiet.sh filming progress" + " " * 70
                  + "failed · 3h 6m 28s · ↓ 314.0k to",
                  "  ◯ general-purpose (+1)  Waiting on critique agent" + " " * 82
                  + "failed · 1h 17m 4s · ↓ 343.7k to")
        box = ["─" * 200, "❯ show me the 3D mockups when they're ready", "─" * 200, status]
        idle = screen("  req_011Chia1fGS11CcpiwCeZtcS, model sent to the API: claude-opus-5-5)", *box, footer, "",
                      *agents, "")
        self.assertTrue(prompt_up(idle))
        self.assertFalse(turn_under_way(idle))
        self.assertTrue(turn_under_way(idle.replace("↓ to manage", "esc to interrupt · ↓ to manage")))
        # The list is known by its main thread, first: other lines under a blank one leave no box at the bottom.
        for below in (("  Done.", "  ⏺ main"), ("Results", "  ⏺ main", "  ◯ general-purpose"),
                      ("  ⏺ maintenance", "  ◯ general-purpose")):
            with self.subTest(below=below):
                self.assertFalse(prompt_up(screen(*box, footer, "", *below)))

    def test_what_is_typed_in_the_box_is_told_from_claude_codes_dim_suggestion(self):
        # Claude Code 2.1.337 suggests what to ask next in an empty box, drawn dim, which typing replaces: a capture
        # with the screen's colours (tmux capture-pane -e) tells the two apart.
        def shown(line):
            return screen("⏺ Done.", "", RULE, line, RULE, "  Opus 5.5 · 5h 2% · 7d 27%", BYPASS)
        for line, typed in (("❯ \x1b[2mcommit the follow-up files\x1b[22m", ""),
                            ("\x1b[39m❯\x1b[39m \x1b[2mcommit the follow-up files\x1b[0m", ""),
                            ("❯ \x1b[2mcommit the follow-up files", ""), ("❯ ", ""), ("❯", ""),
                            ("❯ half a thought", "half a thought"),
                            ("❯ \x1b[1mhalf\x1b[22m a\xa0thought", "half a thought")):
            with self.subTest(line=line):
                self.assertEqual(typed_in_box(shown(line)), typed)
        # Only the box at the bottom counts, below the list of agents if one follows: a draft above it doesn't.
        above = (RULE, "❯ old draft", RULE, "", "Done.")
        self.assertEqual(typed_in_box(screen(*above, RULE, "❯ ", RULE, BYPASS, "", "  ⏺ main")), "")
        self.assertEqual(typed_in_box(screen(*above, RULE, "❯ new", RULE, BYPASS, "", "  ⏺ main")), "new")
        # With a question in the box's place, nothing is typed in a box.
        self.assertEqual(typed_in_box(screen("Do you want to proceed?", "❯ 1. Yes", "  2. No")), "")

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

    def test_the_claude_in_chrome_question_is_known_by_its_title_and_its_options(self):
        # Claude Code 2.1.332 asks it in place of the prompt as a claude starts, with the extension installed, as it
        # did on the mini on 29 November.
        title = "  Claude in Chrome extension detected"
        body = ("  Claude will use your Chrome browser by default \u2014 navigating sites, filling forms, and "
                "capturing screenshots in your existing session.",
                "  This session is in Auto mode, which checks routine browser actions \u2014 you are only prompted "
                "when it is unsure. Turn browser tools off for future sessions with /chrome.")
        options = ("  \u276f No, keep browser tools off", "    Yes, use my browser")
        footer = "  Enter to confirm \u00b7 Esc to keep browser tools off"
        drawn = screen(title, "", body[0], "", body[1], "", *options, "", footer)
        captured = screen(title, *body, *options, footer)  # the coordinator's capture, its blank lines dropped
        # In a window an attached terminal narrowed, its words run to more lines.
        narrow = screen(title, "", *[line for text in body for line in (text[:80], "  " + text[80:])], "", *options)
        for shown in (drawn, captured, narrow):
            with self.subTest(shown=shown):
                self.assertTrue(chrome_asking(shown))
                self.assertFalse(prompt_up(shown, footer=None))
                # A chat window's screen doesn't know it: what a chat window does about it is unchanged.
                self.assertIsNone(asking(shown))
        # A reply that names it, above Claude's prompt, isn't it; nor is the title without its options, nor another
        # question.
        quoted = screen("Claude in Chrome extension detected, it said.", RULE, "\u276f ", RULE, BYPASS)
        theme = screen("Choose the text style that looks best with your terminal", "", " \u276f 1. Dark mode",
                       "   2. Light mode")
        for shown in (quoted, screen(title, *body), theme, ""):
            with self.subTest(shown=shown):
                self.assertFalse(chrome_asking(shown))

    def test_a_notice_claude_code_closes_itself_is_known_by_the_line_at_the_bottom(self):
        # Claude Code 2.1.334 starts with this in place of its prompt box, captured on the mini on 2 December. From
        # about 40 s on its last line also counts down.
        body = ("  Autocompact now defaults to 400k tokens", "  Auto will now compact near 400k tokens instead of 1M.",
                "  \u276f Apply (all models)", "    Apply (Haiku 5.5 only)", "    Keep 1M")
        for last in ("  Enter to confirm \u00b7 Esc to close", "  Enter to confirm \u00b7 Esc to close \u00b7 Closes in 19s"):
            with self.subTest(last=last):
                shown = screen(RULE, *body, "", last)
                self.assertTrue(closing_notice(shown))
                self.assertFalse(prompt_up(shown, footer=None))
                self.assertIsNone(asking(shown))
        # Other dialogs: Esc to exit or cancel, a reply quoting it above a live box, a quote that isn't the last line.
        for shown in (screen(*body, "  Enter to confirm \u00b7 Esc to exit"),
                      screen(*body, "  Enter to confirm \u00b7 Esc to cancel"),
                      screen("Press Esc to close it, it said.", RULE, "\u276f ", RULE, BYPASS),
                      screen("  Enter to confirm \u00b7 Esc to close", "  Something else is drawn below it"),
                      screen("Press Esc to close it, it said.", RULE, "\u276f ", RULE, BYPASS, "  Esc to close"), ""):
            with self.subTest(shown=shown):
                self.assertFalse(closing_notice(shown))


class AccountQuestionTests(unittest.TestCase):
    # What Claude Code 2.1.350 draws, captured on the mini on 16 December 2026 (its account's address made a stand-in),
    # in place of the prompt box, as a chat that another account owns is resumed: under the conversation so far.
    HISTORY = ("\u276f Run ping -c 20 127.0.0.1 in the shell and wait for it to finish, then reply with just: done.",
               "  No result recorded for 1 call", "  \u23bf  $ ping -c 20 127.0.0.1",
               "  \u23bf  Interrupted \u00b7 What should Claude do instead?")
    TOP = "\u2594" * 200

    def question(self, chosen_at):
        options = ("Exit Claude Code", "Change login", "Copy to charles@example.com and continue")
        return screen(*self.HISTORY, self.TOP, "  This session belongs to another account",
                      "  Started as    another account", "  Logged in as  charles@example.com",
                      *(("  \u276f " if i == chosen_at else "    ") + option for i, option in enumerate(options)),
                      "  enter to confirm \u00b7 esc to exit")

    def confirm(self, chosen_at):
        return screen(*self.HISTORY, self.TOP, "  Copy this session to charles@example.com?",
                      "  Continuing this conversation in a new account shares its history, including the files "
                      "that Claude read, with that account.",
                      *(("  \u276f " if i == chosen_at else "    ") + option
                        for i, option in enumerate(("Continue", "Go Back"))),
                      "  enter to confirm \u00b7 esc to cancel")

    def test_claude_codes_question_about_another_accounts_chat_is_known_with_its_choice(self):
        for at, option in enumerate(("Exit Claude Code", "Change login", "Copy to charles@example.com and continue")):
            with self.subTest(option=option):
                shown = self.question(at)
                self.assertEqual(account_question(shown), ACCOUNT_ASK)
                self.assertEqual(asking(shown), ACCOUNT_ASK)  # so a continue message waits, and says why
                self.assertEqual(chosen(shown, ACCOUNT_ASK), option)
                self.assertFalse(prompt_up(shown, footer=None))
                self.assertFalse(escape_closes(shown))  # its Escape exits Claude Code: never pressed
        for at, option in enumerate(("Continue", "Go Back")):
            with self.subTest(option=option):
                shown = self.confirm(at)
                self.assertEqual(account_question(shown), COPY_ASK)
                self.assertEqual(asking(shown), COPY_ASK)
                self.assertEqual(chosen(shown, COPY_ASK), option)
                self.assertFalse(escape_closes(shown))

    def test_a_reply_quoting_the_question_is_no_question(self):
        quoted = screen("\u23fa It says: This session belongs to another account. Copy this session to it?", RULE,
                        "\u276f Exit Claude Code", RULE, BYPASS)
        copied = screen(*self.HISTORY, "\u2237 Copied to charles@example.com. The original stays with the account that "
                        "started it.", RULE, "\u276f ", RULE, "  \u23f5\u23f5 auto mode on (shift+tab to cycle)")
        for shown in (quoted, copied, screen(*self.HISTORY), ""):
            with self.subTest(shown=shown):
                self.assertIsNone(account_question(shown))
        self.assertTrue(prompt_up(copied, footer=None))
        self.assertIsNone(chosen(screen(*self.HISTORY), ACCOUNT_ASK))

    def test_a_question_without_copy_is_still_the_question(self):
        # Claude Code leaves Copy out for a conversation an organization keeps from being copied: still the question,
        # which Relay must know so it neither waits nor presses anything there.
        shown = screen(self.TOP, "  This session belongs to another account", "  Started as    another account",
                       "  Logged in as  charles@example.com", "  \u276f Exit Claude Code", "    Change login",
                       "  enter to confirm \u00b7 esc to exit")
        self.assertEqual(account_question(shown), ACCOUNT_ASK)
        self.assertEqual(chosen(shown, ACCOUNT_ASK), "Exit Claude Code")


if __name__ == "__main__":
    unittest.main()
