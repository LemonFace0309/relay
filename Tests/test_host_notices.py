from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host import notices  # noqa: E402
from Host.ingest import CONTINUE_BACKGROUND  # noqa: E402

CHAT = {"id": "7f3c9a1e-5b2d-4c8e", "cwd": "/Users/someone/Developer/gleam", "title": "Fix the login screen"}
NAME = "gleam: Fix the login screen"



# The host names its Mac in what it says (Host.access.where): here it's "the mini", whatever Mac runs the tests.
_NAMED = mock.patch("Host.access.machine", return_value={"name": "the mini", "model": "Mac mini"})


def setUpModule():
    _NAMED.start()


def tearDownModule():
    _NAMED.stop()

class NoticesTests(unittest.TestCase):
    def test_a_title_that_starts_with_a_files_mention_never_names_a_chat(self):
        cwd = "/Users/someone/Developer/gleam"
        cut = '@"/Users/studiomini/Library/Application Support/Claude Rela\u2026'
        self.assertEqual(notices.chat_name({"id": "s1", "cwd": cwd, "title": cut}), "gleam")
        self.assertEqual(notices.chat_name({"id": "s1", "cwd": cwd, "title": '@"/a b/up.docx" Fix it'}), "gleam: Fix it")
        self.assertEqual(notices.chat_name({"id": "s1", "title": cut}), "s1")

    def test_a_chat_is_named_by_its_folder_and_title_or_whichever_it_has(self):
        self.assertEqual(notices.chat_name(CHAT), NAME)
        self.assertEqual(notices.chat_name({"id": "s1", "cwd": "/Users/someone/Developer/gleam"}), "gleam")
        self.assertEqual(notices.chat_name({"id": "s1", "title": "Fix it"}), "Fix it")
        self.assertEqual(notices.chat_name({"id": "s1"}), "s1")

    def test_a_chat_is_named_by_the_title_claudes_apps_list_it_by(self):   # 2026-12-03
        # The notice of the release that restarted six chats named one "A few things:", its first prompt, when
        # Claude's apps listed it as "Apple Watch integration and History hold menu".
        import json, tempfile
        with tempfile.TemporaryDirectory() as folder:
            transcript = Path(folder) / "023c9c9c.jsonl"
            (Path(folder) / "023c9c9c").mkdir()
            (Path(folder) / "023c9c9c" / "custom-title.json").write_text(
                json.dumps({"customTitle": "Apple Watch integration and History hold menu", "by": "remote"}))
            row = {"id": "023c9c9c", "cwd": "/Users/someone/Developer/pathlete", "title": "A few things:",
                   "transcript": str(transcript)}
            self.assertEqual(notices.chat_name(row), "pathlete: Apple Watch integration and History hold menu")
            self.assertEqual(notices.chat_name({**row, "transcript": str(Path(folder) / "other.jsonl")}),
                             "pathlete: A few things:")

    def test_chats_are_listed_as_a_sentence_and_many_are_counted(self):
        self.assertEqual(notices.chat_list(["a"]), "a")
        self.assertEqual(notices.chat_list(["a", "b"]), "a and b")
        self.assertEqual(notices.chat_list(["a", "b", "c", "d"]), "a, b, c and d")
        self.assertEqual(notices.chat_list(["a", "b", "c", "d", "e", "f"]), "a, b, c and 3 others")
        self.assertEqual(notices.chat_list([]), "")

    def test_the_question_whether_to_restart_now_says_what_waits_and_what_it_would_stop(self):
        busy = [(CHAT, "background"), ({"id": "s2", "cwd": "/x/pathlete", "title": "Ship it"}, "turn")]
        self.assertEqual(notices.restart_waits(busy, [], False, "2.1.340"), (
            "Claude Code 2.1.340 is ready. Relay waits to install it until this work is done: gleam: Fix the login "
            "screen (background work) and pathlete: Ship it (a reply). Restart now stops it: replies pick up where "
            "they stopped, and Relay asks Claude to restart the background work where it can."))
        self.assertEqual(notices.restart_waits(busy[:1], [], True, None), (
            "Relay Host's update needs every folder and chat to restart. Relay waits to restart until this work is "
            "done: gleam: Fix the login screen (background work). Restart now stops it: replies pick up where they "
            "stopped, and Relay asks Claude to restart the background work where it can."))
        self.assertTrue(notices.restart_waits(busy, ["gleam", "relay"], True, "2.1.340").startswith(
            "New chats in gleam and relay fail until their servers restart, as Relay's settings file changed. Claude "
            "Code 2.1.340 goes in with it. Relay waits to restart until this work is done: "))

    def test_a_command_for_a_chat_takes_its_short_id(self):
        self.assertEqual(notices.by_hand("resume", CHAT["id"]), "python3 -m Host resume 7f3c9a1e")
        self.assertEqual(notices.by_hand("attach", CHAT["id"]), "python3 -m Host attach 7f3c9a1e")

    def test_a_cut_off_turn_that_wont_carry_on_is_said_only_when_one_waited(self):
        self.assertEqual(notices.cut_turn([{"id": "p-continue"}]), ", and its cut-off turn won't carry on")
        self.assertEqual(notices.cut_turn([]), "")
        self.assertEqual(notices.cut_turn(None), "")

    def test_each_cause_opens_a_notice_in_its_own_words(self):
        self.assertEqual(notices.unanswered(CHAT, "move"), (
            f"Relay moved {NAME} before Claude answered its last prompt, so it didn't send it on. Send it again if you "
            "still want it."))
        self.assertEqual(notices.unanswered(CHAT, "restart"), (
            f"Relay restarted {NAME} before Claude answered its last prompt, so it didn't send it on. Send it again if "
            "you still want it."))
        self.assertEqual(notices.unanswered(CHAT, "end"), (
            f"{NAME} ended before Claude answered its last prompt, so Relay didn't send it on when it came back. Send "
            "it again if you still want it."))

    def test_a_turn_kept_from_carrying_on_was_waiting_for_charles(self):   # Ruling 36: never for its mode
        self.assertEqual(notices.kept(CHAT, "move"), (
            f"Relay moved {NAME} while Claude was waiting for you, so it didn't carry on. Reply to Claude there if you "
            "still want it to go on."))
        self.assertEqual(notices.kept(CHAT, "restart"), (
            f"Relay restarted {NAME} while Claude was waiting for you, so it didn't carry on. Reply to Claude there if "
            "you still want it to go on."))
        self.assertEqual(notices.kept(CHAT, "end"), (
            f"{NAME} ended while Claude was waiting for you, so Relay didn't carry it on when it came back. Reply to "
            "Claude there if you still want it to go on."))

    def test_a_reply_cut_short_says_what_cut_it_and_what_ended_it(self):
        self.assertEqual(notices.cut_short(CHAT, "move", "restart"), (
            f"Claude's reply in {NAME} was cut off by the move and didn't carry on: Relay restarted it before it could "
            "continue. Ask Claude to continue if you still want it."))
        self.assertEqual(notices.cut_short(CHAT, "restart", "restart"), (
            f"Claude's reply in {NAME} was cut off by the restart and didn't carry on: Relay restarted it again before "
            "it could continue. Ask Claude to continue if you still want it."))
        self.assertEqual(notices.cut_short(CHAT, "end"), (
            f"Claude's reply in {NAME} was cut off and didn't carry on: Claude Code ended there again before Relay "
            "could continue it. Ask Claude to continue if you still want it."))
        self.assertEqual(notices.cut_short(CHAT, "move", lost=True), (
            f"Claude's reply in {NAME} was cut off by the move and didn't carry on: Relay's continue message didn't "
            "reach Claude Code. Ask Claude to continue if you still want it."))

    def test_background_work_nobody_could_be_asked_to_restart_is_said_so(self):   # 2026-12-09
        for stopped, lost, ended in ((None, False, "Claude Code ended there first"),
                                     ("restart", False, "Relay restarted it first"),
                                     ("move", False, "Relay moved it again first"),
                                     (None, True, "its message didn't reach Claude Code")):
            self.assertEqual(notices.cut_short(CHAT, "move", stopped, lost, background=True), (
                f"The move stopped background work in {NAME}, and Relay couldn't ask Claude to restart it: {ended}. "
                "Ask Claude there to start it again if you still want it."))
        waiting = [{"id": "p-continue", "text": CONTINUE_BACKGROUND}]
        lost_too = ", and its stopped background work won't be restarted"
        self.assertEqual((notices.cut_turn(waiting), notices.cut_turn(waiting[0])), (lost_too, lost_too))
        self.assertEqual(notices.not_at_prompt(CHAT, "prompt", background=True), (
            f"Relay couldn't ask Claude to restart the background work in {NAME}: its window isn't at Claude's prompt. "
            "See it with: python3 -m Host attach 7f3c9a1e"))

    def test_a_chat_that_waits_for_charles_ends_with_how_to_bring_it_back(self):
        self.assertEqual(notices.stopped_mid_turn(CHAT), (
            f"Claude Code stopped mid-turn in {NAME}. Bring it back on the mini with: python3 -m Host resume 7f3c9a1e"))
        self.assertEqual(notices.folder_removed(CHAT), (
            f"{NAME} stopped mid-turn because its folder was removed from Relay. Bring it back on the mini with: "
            "python3 -m Host resume 7f3c9a1e"))
        self.assertEqual(notices.unchecked(CHAT, []), (
            f"Relay couldn't check whether another program on the mini has {NAME} open, so it didn't start it again. "
            "Try again on the mini with: python3 -m Host resume 7f3c9a1e"))
        self.assertEqual(notices.held(CHAT, [{"id": "p-continue"}]), (
            f"{NAME} is open in another program on the mini, so Relay didn't start it again, and its cut-off turn "
            "won't carry on. Once it's closed there, bring it back with: python3 -m Host resume 7f3c9a1e"))
        self.assertEqual(notices.start_failed(CHAT, {"id": "p-continue"}), (
            f"Relay couldn't start {NAME} again, and its cut-off turn won't carry on. Try again on the mini with: "
            "python3 -m Host resume 7f3c9a1e"))

    def test_a_window_another_program_took_up_says_whether_it_closed(self):
        self.assertEqual(notices.window_closed(CHAT), (
            f"{NAME} was opened in another program on the mini, so Relay closed its own window for it."))
        self.assertEqual(notices.window_kept(CHAT), (
            f"{NAME} was opened in another program on the mini, but Relay's own window for it won't close, so both "
            "have it open. Relay keeps trying. See it with: python3 -m Host attach 7f3c9a1e"))

    def test_a_window_that_isnt_at_claudes_prompt_says_what_it_shows(self):
        self.assertEqual(notices.not_at_prompt(CHAT, "Resume this conversation?"), (
            f"Relay didn't carry on the cut-off turn in {NAME}: Claude Code is asking \"Resume this conversation?\" "
            "in its window. See it with: python3 -m Host attach 7f3c9a1e"))
        self.assertEqual(notices.not_at_prompt(CHAT, "prompt"), (
            f"Relay didn't carry on the cut-off turn in {NAME}: its window isn't at Claude's prompt. See it with: "
            "python3 -m Host attach 7f3c9a1e"))

    def test_remote_control_that_didnt_start_quotes_claude_code_as_a_sentence(self):
        self.assertEqual(notices.remote_failed(CHAT, [], ""), (
            f"Remote Control didn't start for {NAME}, so Relay stopped it there. Try again on the mini with: "
            "python3 -m Host resume 7f3c9a1e"))
        self.assertEqual(notices.remote_failed(CHAT, [{"id": "p-continue"}], "Remote Control failed to connect"), (
            f"Remote Control didn't start for {NAME}, so Relay stopped it there, and its cut-off turn won't carry on. "
            "Claude Code said: Remote Control failed to connect. Try again on the mini with: python3 -m Host resume "
            "7f3c9a1e"))
        self.assertEqual(notices.remote_failed(CHAT, [], "Is it on?"), (
            f"Remote Control didn't start for {NAME}, so Relay stopped it there. Claude Code said: Is it on? Try again "
            "on the mini with: python3 -m Host resume 7f3c9a1e"))


if __name__ == "__main__":
    unittest.main()
