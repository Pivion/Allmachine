"""A mention for a session that Codex's desktop app has open: the app answers it."""

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from allmachine import worker
from tests.test_chat_sessions import (
    LATE,
    NONE,
    NOTE,
    ROOT,
    Responding,
    Stop,
    alive,
    eventually,
    nothing,
)

OPEN = "(Still running in the Codex app, or waiting there for your approval. The answer will be in the app.)"
REMOVED = "(Not run: the message was removed in the Codex app.)"
SHUT = "(The command ended with status 1.)\n(The session is open in the Codex app. Close it there, or ask in the app.)"
# A responder in a process of its own, on the test's chat.
RESPONDER = """
import sys, time, types
sys.path.insert(0, sys.argv[1])
from allmachine import worker
from allmachine.chat import Chat

chat = Chat(sys.argv[2], lambda: ["website"], types.SimpleNamespace(general=dict(chat_access="operator")))
worker.CHAT_LOOK = 0.02
worker.chat_cli(["respond", "--run", "codex exec", "--as", "codex"], lambda body: chat.handle(body, "desktop", "main"),
                sys.argv[3], sleep=lambda seconds: time.sleep(0.02))
"""


@unittest.skipIf(os.name == "nt", "the stand-in agents are scripts")
class OpenApp(Responding):
    name, command = "codex", "codex exec"

    def setUp(self):
        super().setUp()
        self.assertEqual((worker.CHAT_TAKE, worker.CHAT_AGAIN, worker.CHAT_REPLY), (60, 60, 15))
        self.assertEqual((worker.CHAT_LIST, worker.CHAT_GONE), (5, 15))
        for name, value in dict(CHAT_TAKE=0.3, CHAT_LOOK=0.02, CHAT_LIST=0.1, CHAT_GONE=0.3).items():
            patch = mock.patch.object(worker, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def begin(self, does):
        """One mention was answered, and then the app opened the session."""
        self.run_responder(self.says("@codex a"))
        self.path = self.session_file(self.record()["id"])
        self.writer = self.path.with_name(self.path.name + ".writer")
        self.app_does(does)

    def app_does(self, does):
        self.writer.write_text(does)

    def lines(self, name):
        path = self.home / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def asked_for(self, method):
        return [ask["params"] for ask in self.lines("asked.jsonl") if ask["method"] == method]

    def queue(self):
        path = self.home / "queue.json"
        return json.loads(path.read_text()) if path.exists() else []

    def handed(self):
        """What was given to the app, once it is sure that nothing of it is left."""
        for server in self.lines("servers.jsonl"):
            self.assertEqual(server["args"], ["app-server"])
            self.assertTrue(eventually(lambda pid=server["pid"]: not alive(pid), 1))
        return self.asked_for("thread/queue/add")

    def test_a_mention_is_answered_by_the_open_app(self):
        self.begin("answers")
        size = self.path.stat().st_size
        self.run_responder(self.agent_says("the news", "x"), self.says("@codex b"), lambda: self.later(200), nothing)
        self.assertEqual(self.answers(), ["turn 1", "from the app t2"])
        (item,) = self.handed()
        self.assertEqual((item["threadId"], len(self.lines("refused.jsonl"))), (self.record()["id"], 1))
        record = self.record()
        # As after any other run, and the turn is no work in the app.
        self.assertEqual((record["mark"], record["given"], record["turns"][1:]), ("t2", 4, [["t2", 1]]))
        self.assertEqual((set(record) & {"running", "broken", "left"}, self.notes()), (set(), []))
        self.assertGreater(self.path.stat().st_size, size)
        # Once the app is closed it goes on as ever, and nothing is told twice.
        self.writer.unlink()
        self.run_responder(self.says("@codex c"))
        self.assertEqual(self.answers()[2:], ["turn 3"])
        self.assertNotIn("\n| ", self.calls()[-1]["prompt"])

    def test_each_hand_over_is_one_run_with_an_id_of_its_own(self):
        self.begin("answers")
        self.run_responder(self.says("@codex b"), self.says("@codex c"), self.says("@codex d"), more=("--max-per-hour", "2"))
        self.assertEqual(self.answers()[1:], ["from the app t2", "from the app t3"])
        first, second = self.handed()
        self.assertNotEqual(first["clientUserMessageId"], second["clientUserMessageId"])
        for item in (first, second):
            self.assertRegex(item["clientUserMessageId"], r"^[0-9a-f]{8}-[0-9a-f]{4}-4")

    def test_the_prompt_is_never_an_argument(self):
        self.begin("answers")
        self.run_responder(self.agent_says("from & whoami", "x"), self.says("@codex secret-word"))
        (item,) = self.handed()
        ((part,), keys) = item["input"], set(item)
        self.assertEqual((keys, part["type"]), ({"threadId", "clientUserMessageId", "input"}, "text"))
        self.assertTrue(part["text"].endswith("-----\n@codex secret-word\n-----"))
        self.assertRegex(part["text"], r"\n\| .*: from & whoami\n")
        for run in self.lines("servers.jsonl") + self.lines("refused.jsonl"):
            self.assertNotRegex(" ".join(run["args"]), "secret-word|whoami|mentioned")
        methods = [(ask["method"], ask.get("params")) for ask in self.lines("asked.jsonl")]
        self.assertEqual(methods[:2], [
            ("initialize", dict(clientInfo=dict(name="allmachine", version="0"), capabilities=dict(experimentalApi=True))),
            ("initialized", None),
        ])  # fmt: skip
        # Nor does an ID leave the computer.
        for one in (item["clientUserMessageId"], item["threadId"], "q1"):
            self.assertNotIn(one, json.dumps(self.asked))

    def test_windows_starts_it_as_it_starts_the_agent(self):
        self.begin("answers")
        self.program("codex.cmd", "")
        agent = worker.chat_agent(shlex.split("codex.cmd exec"), self.home) or worker.chat_agent(["codex", "exec"], self.home)
        agent.command[0] = "codex.cmd"
        with (
            mock.patch.object(worker, "WINDOWS", True),
            mock.patch.dict(os.environ, COMSPEC="cmd.exe"),
            mock.patch.object(subprocess, "Popen", side_effect=OSError("seen enough")) as popen,
        ):
            self.assertEqual(agent.hand_over(self.record()["id"], "secret-word", time.monotonic() + 5)[0], "failed")
        self.assertEqual(popen.call_args.args[0], ["cmd.exe", "/d", "/c", str(self.root / "bin/codex.cmd"), "app-server"])

    def test_a_message_the_app_does_not_take_is_withdrawn(self):
        self.begin("ignores")
        before = self.record()
        states = []

        def look():
            states.append((dict(self.responder.activity), len(self.lines("refused.jsonl"))))

        def closed():
            self.assertEqual((self.answers(), self.record(), self.queue()), (["turn 1"], before, []))
            self.assertEqual([d["queuedSubmissionId"] for d in self.asked_for("thread/queue/delete")], ["q1"] * 2)
            self.writer.unlink()
            self.later(61)

        self.run_responder(self.agent_says("the news", "x"), self.says("@codex b"), look, look, lambda: self.later(50), look,
                           lambda: self.later(11), look, look, closed)  # fmt: skip
        waiting = dict(website="waiting")
        # Not each round, but after a minute.
        self.assertEqual(states, [(waiting, 1), (waiting, 1), (waiting, 1), (waiting, 2), (waiting, 2)])
        self.assertEqual(self.answers(), ["turn 1", "turn 2"])
        self.assertIn(": the news\n", self.calls()[-1]["prompt"])
        self.assertEqual((self.notes(), self.responder.activity), ([], {}))
        self.handed()

    def test_it_is_tried_again_once_the_app_was_used(self):
        self.begin("ignores")
        self.run_responder(self.says("@codex b"), self.app_starts, nothing, lambda: self.app_does("answers"), nothing,
                           lambda: self.assertEqual(len(self.handed()), 1), self.app_ends, nothing)  # fmt: skip
        self.assertEqual(self.answers(), ["turn 1", NOTE, "from the app t3"])

    def test_the_wait_ends_ten_minutes_after_the_mention(self):
        self.begin("ignores")
        self.run_responder(self.says("@codex b"), lambda: self.later(599), lambda: self.later(2), nothing, nothing)
        self.assertEqual((self.answers(), len(self.handed())), (["turn 1", LATE], 2))
        self.assertEqual(self.responder.activity, {})

    def test_taken_at_the_last_moment_counts_as_taken(self):
        for does in ("late", "later"):
            self.prepare()
            self.begin(does)
            self.run_responder(self.says("@codex b"), lambda: self.later(200), nothing)
            self.assertEqual((len(self.handed()), len(self.asked_for("thread/queue/delete"))), (1, 1))
            self.assertEqual((self.answers(), self.notes()), (["turn 1", "from the app t2"], []), does)

    def test_a_taken_message_may_show_a_moment_later(self):
        self.begin("ignores")
        self.turn = "t2"
        follow = worker._CodexTurn(self.path, self.path.stat().st_size, "c1")
        self.assertFalse(follow.shows())
        item = dict(type="UserMessage", client_id="c1")
        said = dict(type="event_msg", payload=dict(type="item_completed", turn_id="t2", item=item))
        threading.Timer(0.1, lambda: self.app_writes(said)).start()
        self.assertTrue(follow.shows())

    def test_a_turn_of_the_apps_own_comes_first(self):
        # Longer than a message may lie there while the app does nothing.
        self.begin("busy")
        self.run_responder(self.says("@codex b"), lambda: self.later(200), nothing)
        self.assertEqual(self.asked_for("thread/queue/delete"), [])
        # What the app did before is told of as after any run during which it was used.
        self.assertEqual(self.answers(), ["turn 1", "from the app t3", NONE])
        self.assertEqual(self.record()["mark"], "t3")
        self.handed()

    def test_an_app_at_work_is_given_nothing(self):
        self.begin("answers")
        os.environ["FAKE"] = "app-first"
        self.run_responder(self.says("@codex b"), lambda: self.assertEqual((self.handed(), self.answers()), ([], ["turn 1"])),
                           lambda: os.environ.pop("FAKE"))  # fmt: skip
        self.assertEqual(self.handed(), [])
        self.run_responder(self.says("@codex c"))
        self.assertEqual(self.answers()[-1], "from the app t3")

    def test_an_unfinished_turn_says_where_the_answer_is(self):
        self.begin("unfinished")
        self.turn = "t2"
        self.run_responder(
            self.says("@codex b"), lambda: self.assertEqual(self.answers(), ["turn 1", OPEN]), self.says("@codex c"),
            lambda: self.assertEqual(self.responder.activity, dict(website="waiting")), lambda: self.app_does("answers"),
            self.app_ends, nothing, more=("--run-timeout", "1"),
        )  # fmt: skip
        self.assertEqual(self.answers(), ["turn 1", OPEN, NOTE, "from the app t3"])
        # It was read there, so it is not given again.
        self.assertNotIn(": @codex b\n", self.handed()[-1]["input"][0]["text"])
        self.assertEqual(self.asked_for("thread/queue/delete"), [])

    def test_the_turn_is_known_by_its_message_and_not_by_the_text(self):
        self.begin("answers untold")
        self.run_responder(self.says("@codex b"), lambda: self.later(200), nothing)
        self.assertEqual((self.answers(), self.record()["mark"]), (["turn 1", "from the app t2"], "t2"))
        # Nor does a file without that text pass for one that cannot be read.
        self.prepare()
        self.begin("unfinished untold")
        self.path.write_text(self.path.read_text().replace(worker.CHAT_ASKED, "Asked in "))
        self.turn = "t2"
        self.run_responder(self.says("@codex b"), self.app_ends, lambda: self.later(200), nothing, more=("--run-timeout", "1"))
        self.assertEqual(self.answers(), ["turn 1", OPEN, NOTE])

    def test_a_turn_that_ends_just_after_is_noted_too(self):
        self.begin("unfinished")
        self.turn, real = "t2", worker.CodexSessions.hand_over

        def hand_over(*args, **options):
            found = real(*args, **options)
            self.app_ends()
            return found

        with mock.patch.object(worker.CodexSessions, "hand_over", hand_over):
            self.run_responder(self.says("@codex b"), lambda: self.later(200), nothing, more=("--run-timeout", "1"))
        self.assertEqual(self.answers(), ["turn 1", OPEN, NOTE])

    def respond(self, number, when):
        """A responder in a process of its own is ended at a certain moment of a mention."""
        log = self.root / "log"
        with open(log, "w") as out:
            responder = subprocess.Popen(
                [sys.executable, "-u", "-c", RESPONDER, str(ROOT), str(self.root / "db.sqlite"), str(self.state)],
                stdout=out, stderr=subprocess.DEVNULL,
            )  # fmt: skip
        self.addCleanup(responder.wait)
        self.addCleanup(responder.kill)
        # What was there before it is not its concern.
        self.assertTrue(eventually(lambda: "Answering" in log.read_text(), 10))
        self.says("@codex b")()
        self.assertTrue(eventually(lambda: self.lines("refused.jsonl"), 10))
        self.assertTrue(eventually(when))
        responder.send_signal(number)
        # Sooner than the desktop's service, which waits five seconds.
        self.assertNotEqual(responder.wait(4), 0)

    def running(self):
        return self.record().get("running", {})

    def test_a_restart_never_leaves_a_message_behind(self):
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
            self.prepare()
            self.begin("ignores")
            before = self.record()
            self.respond(number, lambda: self.running().get("queued"))
            if number == signal.SIGKILL:
                self.assertEqual((len(self.queue()), self.running()["queued"]), (1, "q1"))
                for server in self.lines("servers.jsonl"):
                    self.assertTrue(eventually(lambda pid=server["pid"]: not alive(pid), 2))
                self.run_responder(nothing)
            self.assertEqual((self.queue(), self.record()), ([], before), number)
            # What it had been about to be told is told with the next one.
            self.writer.unlink()
            self.run_responder(lambda: self.later(200), self.says("@codex c"))
            self.assertEqual((self.answers(), self.notes()), (["turn 1", "turn 2"], []))
            self.assertIn(": @codex b\n", self.calls()[-1]["prompt"])

    def app_says(self, text):
        self.app_writes(dict(type="event_msg", payload=dict(type="task_complete", turn_id=self.turn, last_agent_message=text)))

    def test_an_answer_that_nobody_waited_for_is_posted_once(self):
        for ends in ("before", "after", "stale", "with more"):
            self.prepare()
            self.begin("unfinished")
            self.turn = "t2"
            self.respond(signal.SIGKILL, lambda: "t2" in self.path.read_text())
            if ends in ("before", "with more"):
                self.app_says("done\x1b it")
                if ends == "with more":
                    self.app_turn()
                self.run_responder(nothing, nothing)
                self.run_responder(nothing, lambda: self.later(200), nothing)
                self.assertEqual(self.answers(), ["turn 1", "done it", *([NOTE] if ends == "with more" else [])])
                self.assertEqual(self.record()["turns"][1], ["t2", 1])
            else:
                self.run_responder(nothing, nothing)
                self.assertEqual(self.answers(), ["turn 1", OPEN], ends)
                if ends == "stale":
                    self.later(700)
                self.run_responder(nothing, lambda: self.app_says("done"), nothing, lambda: self.later(200), nothing)
                # Its answer is in the app, as was said, and it is no work of the app's own.
                self.assertEqual((self.answers(), self.notes()), (["turn 1", OPEN], []), ends)
                self.run_responder(self.app_turn, lambda: self.later(200), nothing)
                self.assertEqual(self.answers()[2:], [NOTE])
            self.assertEqual(set(self.record()) & {"running", "note", "quiet", "left"}, set())

    def test_that_answer_is_posted_once_whenever_the_responder_ends(self):
        def at_post(arrives):
            def ask(body):
                if body["op"] == "post":
                    if arrives:
                        self.ask(body)
                    raise Stop
                return self.ask(body)

            return ask

        for arrives in (False, True):
            self.prepare()
            self.begin("unfinished")
            self.turn = "t2"
            self.respond(signal.SIGKILL, lambda: "t2" in self.path.read_text())
            self.app_says("done")
            self.run_responder(ask=at_post(arrives))
            self.run_responder(nothing, nothing)
            self.assertEqual(self.answers(), ["turn 1", "done"], arrives)

    def test_other_work_before_that_answer_is_told_of(self):
        for done in (True, False):
            self.prepare()
            self.begin("unfinished")
            self.respond(signal.SIGKILL, lambda: "t2" in self.path.read_text())
            text = self.path.read_text()
            at = text.index('{"type": "event_msg", "payload": {"type": "task_started", "turn_id": "t2"')
            own = [json.dumps(dict(type="event_msg", payload=dict(type=t, turn_id="own"))) + "\n" for t in ("task_started", "task_complete")]
            self.path.write_text(text[:at] + "".join(own) + text[at:])
            self.turn = "t2"
            if done:
                self.app_says("done")
            self.run_responder(nothing, nothing)
            self.assertEqual(self.answers(), ["turn 1", ("done" if done else OPEN) + "\n" + NONE])
            if not done:
                # Also where the app rests for long before it goes on.
                self.run_responder(lambda: self.later(700), nothing, lambda: self.app_says("x"), lambda: self.later(200), nothing)
                self.assertEqual(len(self.answers()), 2)

    def test_a_kill_before_the_queues_id_is_known_leaves_nothing_behind(self):
        self.begin("silent ignores")
        before = self.record()
        # Someone else's message waits there too, and is on the first page.
        other = dict(id="q0", input=[], clientUserMessageId="someone")
        (self.home / "queue.json").write_text(json.dumps([other]))
        self.respond(signal.SIGKILL, lambda: len(self.queue()) == 2)
        self.assertNotIn("queued", self.running())
        self.run_responder(nothing)
        self.assertEqual((self.queue(), self.record(), self.answers()), ([other], before, ["turn 1"]))
        self.assertEqual([p.get("cursor") for p in self.asked_for("thread/queue/list")], [None, "1"])

    def test_a_message_the_person_removes_is_not_waited_for(self):
        # Before the end of the wait, and just as it was to be withdrawn.
        for does in ("removed", "vanishes"):
            self.prepare()
            self.begin(does)
            before = self.record()
            began = time.monotonic()
            self.run_responder(self.agent_says("the news", "x"), self.says("@codex b"), nothing, lambda: self.later(61), nothing,
                               more=("--run-timeout", "5"))  # fmt: skip
            self.assertLess(time.monotonic() - began, 4)
            self.assertEqual((self.answers(), self.record()), (["turn 1", REMOVED], before), does)
            self.assertEqual(len(self.handed()), 1)
            self.app_does("answers")
            self.run_responder(self.says("@codex c"))
            self.assertRegex(self.handed()[-1]["input"][0]["text"], r"\| .*: the news\n\| .*: @codex b\n")

    def test_one_removed_while_no_responder_runs(self):
        self.begin("ignores")
        before = self.record()
        self.respond(signal.SIGKILL, lambda: self.running().get("queued"))
        (self.home / "queue.json").write_text("[]")
        self.run_responder(nothing, lambda: self.assertEqual(self.answers(), ["turn 1"]), lambda: self.later(16), nothing, nothing)
        self.assertEqual((self.answers(), self.record()), (["turn 1", REMOVED], before))

    def test_the_queue_is_not_asked_all_the_time(self):
        self.begin("ignores")
        with mock.patch.object(worker, "CHAT_LIST", 0.2):
            self.run_responder(self.says("@codex b"))
        self.assertEqual(len(self.asked_for("thread/queue/list")), 1)

    def test_a_message_withdrawn_just_as_it_is_taken(self):
        self.begin("ignores late")
        self.respond(signal.SIGKILL, lambda: self.running().get("queued"))
        self.run_responder(nothing, nothing, lambda: self.later(200), nothing)
        self.assertEqual((self.queue(), self.notes(), self.answers()), ([], [], ["turn 1", "from the app t2"]))
        self.assertNotIn("running", self.record())
        self.assertEqual([turn for turn, _ in self.record()["turns"]][1], "t2")

    def test_one_that_may_never_have_been_queued(self):
        """The responder was killed before it was told that the message is queued."""
        for taken in (True, False):
            self.prepare()
            self.begin("answers")
            before = self.record()
            run = dict(ends=1, chats=1, process=0, after=2, undo=dict(given=1, ahead=[]), client="c1", since=self.now())
            worker.ChatSessions(self.state, "codex").put("website", dict(before, given=2, running=run))

            def app(taken=taken):
                self.assertIn("running", self.record())
                if taken:
                    self.app_starts()
                    item = dict(type="UserMessage", client_id="c1")
                    self.app_writes(dict(type="event_msg", payload=dict(type="item_completed", turn_id=self.turn, item=item)))
                    self.app_says("late")

            self.run_responder(nothing, app, lambda: self.later(16), nothing, lambda: self.later(200), nothing)
            self.assertEqual((self.answers(), self.notes()), (["turn 1", *(["late"] if taken else [])], []))
            if taken:
                self.assertEqual((self.record()["given"], len(self.record()["turns"])), (2, 2))
            else:
                self.assertEqual(self.record(), before)

    def test_a_message_that_cannot_be_withdrawn_now_is_withdrawn_later(self):
        self.begin("ignores keeps")
        self.run_responder(self.says("@codex b"), nothing, nothing, lambda: self.assertEqual(len(self.queue()), 1),
                           lambda: self.app_does("ignores"), nothing, lambda: self.later(61), nothing)  # fmt: skip
        self.assertEqual((self.answers(), self.queue()), (["turn 1", SHUT], []))
        self.assertNotIn("running", self.record())
        # Once by the server that queued it, once by another, and then each minute.
        self.assertEqual(len(self.asked_for("thread/queue/delete")), 4)
        # Where that never works, the session is not blocked for good.
        self.app_does("ignores keeps")
        self.run_responder(self.says("@codex c"), nothing, lambda: self.later(700), nothing)
        self.assertNotIn("running", self.record())
        self.handed()

    def test_an_app_server_of_another_kind_fails_as_before(self):
        for does in ("old", "refuses", "ends", "silent", "missing"):
            self.prepare()
            self.begin(does)
            before = self.record()
            server = worker._chat_server
            patch = mock.patch.object(worker, "_chat_server", lambda argv, **options: server(["gone"], **options))  # noqa: B023
            if does != "missing":
                patch = mock.patch.object(worker, "CHAT_REPLY", 0.5)
            with patch:
                self.run_responder(self.agent_says("the news", "x"), self.says("@codex b"), nothing)
            self.assertEqual(self.answers(), ["turn 1", SHUT], does)
            self.assertEqual((self.record(), self.queue()), (before, []), does)
            self.handed()

    def test_a_codex_that_lists_nothing_still_withdraws(self):
        self.begin("ignores unlisted")
        before = self.record()
        self.run_responder(self.says("@codex b"), nothing)
        self.assertEqual((self.answers(), self.queue(), self.record()), (["turn 1"], [], before))

    def test_a_long_answer_that_nobody_waited_for_fits_a_message(self):
        self.begin("unfinished")
        self.turn = "t2"
        self.respond(signal.SIGKILL, lambda: "t2" in self.path.read_text())
        self.app_says("x" * 5000)
        self.run_responder(nothing, nothing)
        self.assertTrue(self.answers()[-1].endswith("x\n(Cut: the rest is in the session. Use Open session.)"))
        self.assertEqual(len(self.answers()), 2)

    def test_a_record_that_cannot_be_saved_queues_nothing(self):
        self.begin("answers")
        with mock.patch.object(worker.ChatSessions, "_write", side_effect=OSError("disk full")):
            self.run_responder(self.says("@codex b"), nothing)
        self.assertEqual((self.answers(), self.handed()), (["turn 1", SHUT], []))

    def test_other_failures_are_said_as_before(self):
        for mode, status in (("other", 1), ("fail", 3), ("early", 5)):
            self.prepare()
            self.begin("answers")
            if mode == "fail":
                self.writer.unlink()
            os.environ["FAKE"] = mode
            self.run_responder(self.says("@codex b"))
            self.assertEqual(self.answers(), ["turn 1", f"(The command ended with status {status}.)"])
            self.assertEqual(self.lines("servers.jsonl"), [])

    def test_a_run_that_read_the_prompt_was_not_refused(self):
        self.begin("answers")
        self.writer.unlink()
        os.environ["FAKE"] = "held"
        self.run_responder(self.says("@codex b"), nothing, lambda: self.later(61), nothing)
        self.assertEqual(self.answers(), ["turn 1", "(The command ended with status 1.)"])
        self.assertEqual((len(self.calls()), self.lines("servers.jsonl")), (2, []))

    def test_claude_is_never_handed_over(self):
        self.name, self.command = "claude", "claude -p"
        self.run_responder(self.says("@claude a"))
        path = self.session_file(self.record()["id"])
        path.with_name(path.name + ".writer").write_text("answers")
        self.run_responder(self.says("@claude b"))
        self.assertEqual(self.answers(), ["turn 1", "(The command ended with status 1.)"])
        self.assertEqual(self.lines("servers.jsonl"), [])

    def test_only_what_is_added_is_read(self):
        self.begin("ignores")
        follow = worker._CodexTurn(self.path, self.path.stat().st_size, "c1")
        self.path.write_bytes(b"x" * self.path.stat().st_size)  # Not looked at again.
        item = dict(type="event_msg", payload=dict(type="item_completed", turn_id="t9", item=dict(type="UserMessage", client_id="c1")))
        text = json.dumps(item) + "\n"
        with open(self.path, "a") as file:
            file.write('{"type": 7}\n[]\n' + text[:20])
            file.flush()
            follow.look()
            self.assertIsNone(follow.turn)
            file.write(text[20:])
            file.flush()
            follow.look()
        self.assertEqual(follow.turn, "t9")
        self.path.unlink()
        follow.look()

    def test_an_end_while_the_app_is_asked_is_no_deadlock(self):
        # The message is queued, and the responder is told to end before it learns its ID.
        self.begin("silent")
        thread = threading.Thread(target=lambda: eventually(self.queue) and os.kill(os.getpid(), signal.SIGTERM))
        thread.start()
        began = time.monotonic()
        with self.assertRaises(SystemExit):
            self.run_responder(self.says("@codex b"))
        thread.join()
        self.assertLess(time.monotonic() - began, 4)
        self.assertEqual((self.queue(), self.running()), ([], {}))
        self.handed()


if __name__ == "__main__":
    unittest.main()
