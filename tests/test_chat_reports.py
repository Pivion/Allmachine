"""What a responder tells the server, and what a person asks of it: open a session, start over."""

import contextlib
import json
import os
import socket
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from starlette.exceptions import HTTPException

from allmachine import client, worker
from tests.test_chat_sessions import (
    AGENT,
    AWAY,
    LEFT,
    NONE,
    NOTE,
    RUNNING,
    Responding,
    eventually,
    for_both,
    nothing,
    soon,
)

# Stands in for the program that opens a link: writes down how it was started.
OPENER = """
import json, os, sys
from pathlib import Path
found = dict(args=sys.argv[1:], folder=os.getcwd(), session=os.getsid(0))
new = Path.home() / "opened.new"
new.write_text(json.dumps(found))
new.rename(Path.home() / "opened.json")
"""


@unittest.skipIf(os.name == "nt", "the stand-in agents are scripts")
class Reporting(Responding):
    """The real chat takes the reports, much more often than every three seconds."""

    def setUp(self):
        super().setUp()
        self.assertEqual((worker.CHAT_REPORT, worker.CHAT_BEAT, worker.CHAT_REFUSED), (3, 10, 600))
        self.often = mock.patch.multiple(worker, CHAT_REPORT=0.02, CHAT_BEAT=0.02)
        self.often.start()
        self.addCleanup(mock.patch.stopall)

    def prepare(self):
        super().prepare()
        for name in ("DISPLAY", "WAYLAND_DISPLAY"):
            os.environ.pop(name, None)
        self.requests = []  # given out as they are, whatever the server would say

    def ask(self, body):
        reply = super().ask(body)
        if body["op"] == "responder" and self.requests:
            reply["requests"].append(self.requests.pop(0))
        return reply

    def said(self, text):
        return sum(text in line for line in self.seen)

    def reports(self):
        return [body for body in list(self.asked) if body["op"] == "responder"]

    def reported(self, **fields):
        """Wait for a report that says this."""
        self.assertTrue(eventually(lambda: any(fields.items() <= r.items() for r in self.reports())), self.reports()[-1:])

    def person(self, op, group="website"):
        """A person asks, once the server knows that there is a session and no run."""
        ready = lambda: any(r["name"] == self.name and r["session"] and (op, r["state"]) != ("open", "working") for r in self.chat.responders(group))  # noqa: E731
        self.assertTrue(eventually(ready))
        self.chat.ask_responder(group, self.name, "desktop", "main", op)

    def fetched(self):
        """Whatever was asked for has reached the responder."""
        count = len(self.reports())
        self.assertTrue(eventually(lambda: not self.requests and len(self.reports()) > count + 1))

    def new(self):
        self.person("new")
        self.fetched()

    def display(self):
        """A screen, the agents' apps and what opens a link."""
        os.environ["DISPLAY"] = ":9"
        self.program("xdg-open", OPENER)
        app = self.root / "app"
        app.touch()
        mock.patch.dict(worker.CHAT_APPS, claude=str(app), codex=str(app)).start()

    def opened(self):
        path = self.home / "opened.json"
        self.assertTrue(eventually(path.exists))
        return json.loads(path.read_text())

    def link(self, record):
        if self.name == "codex":
            return f"codex://threads/{record['id']}"
        return f"claude://resume?session={record['id']}&cwd={record['folder'].replace('/', '%2F').replace(' ', '%20')}"


class Reports(Reporting):
    @for_both
    def test_it_reports_while_it_works(self):
        os.environ["FAKE"] = "hang"
        with soon():
            self.run_responder(self.says(f"@{self.name} a"), lambda: self.reported(sessions=["website"], activity={}))
        first = self.reports()[0]
        self.assertEqual(first, {"op": "responder", "as": self.name, "groups": None, "agent": self.name,
                                 "sessions": [], "app": False, "activity": {}})  # fmt: skip
        self.reported(activity=dict(website="working"))
        self.assertNotIn(self.record()["id"], json.dumps(self.asked))

    @for_both
    def test_it_tells_what_it_does_but_no_commands_or_folders(self):
        os.environ["FAKE"] = "works"
        real, shown = worker._chat_output, []

        def output(argv, text, limit, *rest, **more):
            return real(argv, text, 1.5, *rest, **more)

        with mock.patch.object(worker, "_chat_output", output):
            stop = threading.Event()

            def watch():
                while not stop.wait(0.02):
                    shown.extend(r["work"] for r in self.chat.responders("website") if "work" in r)

            thread = threading.Thread(target=watch)
            thread.start()
            try:
                self.run_responder(self.says(f"@{self.name} a"), self.fetched)
            finally:
                stop.set()
                thread.join()
        first = ["reading" if self.name == "claude" else "editing", "chat.js"]
        last = {k: v for k, v in shown[-1].items() if k != "seconds"}
        self.assertEqual(last, dict(now=["running", ""], steps=[first, ["running", ""]], count=2))
        said = json.dumps(self.reports())
        self.assertNotIn("secret", said)
        self.assertNotIn("hidden", said)
        # Nothing is left of it once the run is over.
        self.assertNotIn("work", self.reports()[-1])

    def test_an_older_server_gets_the_rest(self):
        os.environ["FAKE"] = "hang"
        refused = []

        def ask(body):
            if "work" in body:
                refused.append(body)
                raise ValueError("Unknown field in a responder's report.")
            return self.ask(body)

        with soon():
            self.run_responder(self.says("@claude a"), ask=ask)
        self.reported(activity=dict(website="working"))
        self.assertEqual((len(refused), self.said("took no report")), (1, 0))

    def test_what_a_command_is_for(self):
        for command, kind in {
            "python -m unittest discover -s tests": "testing", "node --test tests/web/*.mjs": "testing",
            "/bin/bash -lc 'cd /a/b && npm run test'": "testing", "cargo test": "testing",
            "rg -n secret": "searching", "bash -lc \"sed -n 1,20p a.py\"": "reading", "sed -i s/a/b/ x": "running",
            "cat a.txt": "reading", "git push": "running", "catalog": "running", "": "running",
        }.items():  # fmt: skip
            self.assertEqual(worker._chat_command_step(command), (kind, ""), command)
        for odd in (None, 7, ["git", "log"], {}):
            self.assertEqual(worker._chat_command_step(odd), ("running", ""))
        self.assertEqual(worker._chat_file_step("reading", "C:\\Users\\me\\a\n.txt"), ("reading", "a.txt"))
        self.assertEqual(worker._chat_file_step("reading", None), ("reading", ""))

    def test_the_server_takes_steps_only_as_they_are_meant(self):
        good = dict(seconds=5, now=["reading", "a.js"], steps=[["running", ""]], count=1)

        def report(work, activity=None):
            body = dict(op="responder", activity=activity or dict(website="working"), work=work, **{"as": "x"})
            return self.chat.handle(body, "desktop", "main")

        report(dict(website=good))
        self.chat.clock = lambda real=self.chat.clock: real() + 7
        self.assertEqual(self.chat.responders("website")[0]["work"], dict(good, seconds=12))
        for wrong in (
            [], dict(website=7), dict(website=dict(good, command="ls")), dict(general=good),
            dict(website=dict(good, seconds=-1)), dict(website=dict(good, count=True)),
            *[dict(website=dict(good, now=now)) for now in (["cooking", ""], ["reading"], ["reading", "/etc/x"],
                                                             ["reading", "a\nb"], ["reading", "x" * 81], [["reading"], ""], None)],
            dict(website=dict(good, steps=[["running", ""]] * 9)),
        ):  # fmt: skip
            with self.assertRaises(HTTPException, msg=wrong) as refused:
                report(wrong)
            self.assertEqual(refused.exception.status_code, 400)
        # One that is silent is not said to do anything.
        self.chat.clock = lambda real=self.chat.clock: real() + 60
        self.assertNotIn("work", self.chat.responders("website")[0])

    @for_both
    def test_an_agent_is_given_the_images(self):
        png = b"\x89PNG\r\n\x1a\n" + os.urandom(90_000)

        def says(text, name="owner", kind="person", count=1):
            ids = [self.chat.add_image(png + bytes([n]), kind, name)["image"] for n in range(count)]
            self.chat.post("website", name, kind, name, text, ids)
            return ids

        ids = {}
        self.run_responder(
            lambda: ids.update(before=says("a picture", "other", "machine")),
            lambda: ids.update(asked=says(f"@{self.name} look", count=2)),
            lambda: ids.update(later=says(f"@{self.name} and this")),
        )
        self.assertEqual(self.answers(), ["turn 1", "turn 2"])
        first, second = self.calls()
        named = lambda run: sorted(Path(p).stem for p in run["images"])  # noqa: E731
        self.assertEqual(named(first), sorted(ids["before"] + ids["asked"]))
        self.assertEqual(named(second), ids["later"])
        self.assertEqual(Path(second["images"][0]).read_bytes(), png + b"\0")
        # What others sent stays marked as such, and the request stays the end.
        self.assertRegex(first["prompt"], r"\n\| \[image /[^\n]*" + ids["before"][0] + r"\.png\]\n")
        self.assertTrue(first["prompt"].endswith(f"-----\n@{self.name} look\n-----"))

    def test_an_image_that_is_gone_does_not_stop_the_answer(self):
        def says():
            key = self.chat.add_image(b"GIF89a", "person", "owner")["image"]
            self.chat.post("website", "owner", "person", "owner", "@claude look", [key])
            (self.chat.folder / key).unlink()

        def ask(body):
            try:
                return self.ask(body)
            except HTTPException as exc:  # as every way to the server says it
                raise worker.server_error(exc.status_code, exc.detail) from None

        self.run_responder(says, ask=ask)
        self.assertEqual(self.answers(), ["turn 1"])
        self.assertIn("no longer kept", self.calls()[0]["prompt"])

    def test_a_mention_that_waits_for_its_turn_is_queued(self):
        def both():
            self.says("@claude a", "general")()
            self.says("@claude b")()

        busy = dict(general="working", website="queued")
        # Known before the run, or written during it by one who may.
        for steps in ((both,), (self.says("@claude a", "general"),)):
            self.prepare()
            real = worker._chat_output

            def output(argv, *rest, steps=steps, real=real, **options):
                if steps != (both,) and not self.calls():
                    self.agent_says("@claude x")()
                    self.reported(activity=dict(general="working"))
                    self.says("@claude b")()
                if not self.calls():
                    self.reported(activity=busy)
                    (found,) = self.chat.responders("website")
                    self.assertEqual(found["state"], "queued")
                return real(argv, *rest, **options)

            with mock.patch.object(worker, "_chat_output", output):
                self.run_responder(*steps, nothing, lambda: self.fetched())
            self.assertEqual((self.answers("general"), self.answers()), (["turn 1"], ["turn 1"]))
            self.assertEqual(self.reports()[-1]["activity"], {})

    def test_a_mention_that_waits_for_the_note_of_another_agent_is_queued(self):
        owed = [("codex", "website", "x")]
        with mock.patch.object(worker.ChatResponder, "_owed", lambda *args: set(owed)):
            self.run_responder(self.says("@claude a"), lambda: self.reported(activity=dict(website="queued")), owed.clear, nothing)
        self.assertEqual(self.answers(), ["turn 1"])

    def test_a_mention_written_during_a_run_is_not_lost_with_it(self):
        self.ended(self.says("@claude a", "general"),
                   when=lambda: self.says("@claude b")() or self.reported(activity=dict(general="working", website="queued")) or True)  # fmt: skip
        self.run_responder(nothing)
        self.assertEqual((self.answers("general"), self.answers()), ([LEFT], [LEFT]))

    def test_a_server_that_takes_no_reports_loses_no_mention(self):
        def ask(body):
            if body["op"] == "responder":
                raise ValueError("Unknown chat request.")
            return self.ask(body)

        def heard():
            self.says("@claude b")()
            return eventually(lambda: self.responder.unheard)

        self.ended(self.says("@claude a", "general"), when=heard, ask=ask)
        self.run_responder(nothing, ask=ask)
        self.assertEqual((self.answers("general"), self.answers()), ([LEFT], [LEFT]))

    def test_what_is_reported_of_other_responders(self):
        # The session of another agent under this name is not this one's, nor is that of another group.
        self.run_responder(self.says("@claude a"), self.says("@claude b", "general"))
        for command, more, agent, groups, sessions in (
            ("claude -p", ("--group", "general"), "claude", ["general"], ["general"]),
            ("codex exec", (), "codex", None, []),
            ("plain", (), None, None, []),
        ):
            self.asked.clear()
            self.run_responder(lambda: self.reported(activity={}), command=command, more=more)
            for report in self.reports():
                self.assertEqual((report["agent"], report["groups"], report["sessions"]), (agent, groups, sessions))

    def test_the_app_is_there_with_its_program_a_link_opener_and_a_screen(self):
        self.display()
        for name in ("claude", "codex"):
            self.assertIsNone(worker._chat_no_app(name))
        with mock.patch.dict(os.environ, DISPLAY="", WAYLAND_DISPLAY="wayland-0"):
            self.assertIsNone(worker._chat_no_app("claude"))
        with mock.patch.dict(os.environ, DISPLAY=""):
            self.assertIn("display", worker._chat_no_app("claude"))
        with mock.patch.dict(worker.CHAT_APPS, claude=str(self.root / "gone")):
            self.assertIn("gone", worker._chat_no_app("claude"))
        with mock.patch.object(worker.sys, "platform", "win32"):
            self.assertIn("Linux", worker._chat_no_app("claude"))
        self.run_responder(lambda: self.reported(app=True))
        (self.root / "bin/xdg-open").unlink()
        self.assertIn("xdg-open", worker._chat_no_app("claude"))

    def refusing(self, error):
        """The way to a server that takes no reports while there is an error."""
        self.tries = 0

        def ask(body):
            if body["op"] == "responder" and error:
                self.tries += 1
                raise error[0]
            return self.ask(body)

        return ask

    def test_an_old_server_is_not_asked_again_soon(self):
        def tried(times):
            time.sleep(0.1)
            self.assertEqual(self.tries, times)

        self.run_responder(
            self.says("@claude a"), lambda: tried(1), lambda: self.later(599), lambda: tried(1), lambda: self.later(2),
            lambda: self.assertTrue(eventually(lambda: self.tries == 2)), self.says("@claude b"), lambda: tried(2),
            ask=self.refusing([ValueError("Unknown chat request.")]),
        )  # fmt: skip
        self.assertEqual(self.answers(), ["turn 1", "turn 2"])
        self.assertEqual(self.said("Unknown chat request."), 1, self.seen)

    def test_an_unreachable_server_is_asked_again(self):
        error = [ConnectionError("not there")]
        many = lambda: self.assertTrue(eventually(lambda: self.tries > 5))  # noqa: E731
        self.run_responder(
            self.says("@claude a"), many, error.clear, lambda: self.reported(sessions=["website"]),
            lambda: error.append(TimeoutError("not there")), lambda: setattr(self, "tries", 0), many,
            ask=self.refusing(error),
        )  # fmt: skip
        self.assertEqual(self.answers(), ["turn 1"])
        # Once for each time that it went away.
        self.assertEqual(self.said("not there"), 2, self.seen)

    def test_nothing_that_comes_back_ends_the_reports(self):
        odd = [[], None, dict(), dict(requests=7), dict(requests=[7, {}, dict(op="new"), dict(op="x", group="website"),
                                                                 dict(op="open", group=["website"])])]  # fmt: skip

        def ask(body):
            return odd.pop() if body["op"] == "responder" and odd else self.ask(body)

        self.run_responder(lambda: self.reported(sessions=[]), self.says("@claude a"), ask=ask)
        self.assertEqual((odd, self.answers()), ([], ["turn 1"]))

    def test_reports_come_more_often_than_the_file_is_touched(self):
        touched = []
        with (
            mock.patch.object(worker, "CHAT_BEAT", 10),
            mock.patch.object(worker.ChatSessions, "touch", lambda sessions, when: touched.append(when)),
        ):
            self.run_responder(lambda: self.assertTrue(eventually(lambda: len(self.reports()) > 5)))
        self.assertEqual(len(touched), 1)

    def test_a_server_that_is_away_is_left_alone_for_ten_seconds(self):
        def tried(times):
            time.sleep(0.1)
            self.assertEqual(self.tries, times)

        with mock.patch.object(worker, "CHAT_BEAT", 10):
            self.run_responder(lambda: tried(1), lambda: self.later(11), lambda: tried(2),
                               ask=self.refusing([ConnectionError("not there")]))  # fmt: skip

    def test_a_mistake_of_ours_is_logged_once_and_ends_nothing(self):
        real = worker._chat_no_app
        with mock.patch.object(worker, "_chat_no_app", side_effect=TypeError("odd")) as wrong:
            self.run_responder(
                self.says("@claude a"), lambda: self.assertTrue(eventually(lambda: wrong.call_count > 5)),
                lambda: setattr(wrong, "side_effect", real), lambda: self.reported(sessions=["website"]),
            )  # fmt: skip
        self.assertEqual((self.answers(), self.said("TypeError('odd')")), (["turn 1"], 1), self.seen)

    def test_a_log_that_cannot_be_written_ends_nothing(self):
        self.display()
        self.run_responder(self.says("@claude a"))
        errors, real = [ConnectionError("not there")], self.seen.append

        class Log(list):
            def append(log, line):
                if "report" in line or "opened" in line:
                    raise UnicodeEncodeError("charmap", line, 0, 1, "no such character")
                real(line)

        self.seen = Log()
        self.asked.clear()
        ask = self.refusing(errors)

        def two():
            self.requests += [dict(group="website", op="open"), dict(group="website", op="new")]

        self.run_responder(lambda: self.assertTrue(eventually(lambda: self.tries > 3)), errors.clear, two, self.fetched, nothing,
                           lambda: self.assertIsNone(self.record()), ask=ask)  # fmt: skip

    def test_a_record_that_cannot_be_read_now_is_no_trouble_of_the_server(self):
        with mock.patch.object(worker.ChatSessions, "all", side_effect=PermissionError("not now")):
            self.run_responder(lambda: self.reported(sessions=[]))
        self.assertEqual(self.said("report"), 0, self.seen)

    def test_what_is_written_during_the_start_is_heard(self):
        real, says = worker.ChatResponder.see_to_app, [self.says("@claude a")]

        def see_to_app(responder):
            if says:
                says.pop()()
            real(responder)

        self.says("@claude before")()
        with mock.patch.object(worker.ChatResponder, "see_to_app", see_to_app):
            self.run_responder(nothing)
        self.assertEqual([call["prompt"].splitlines()[-2] for call in self.calls()], ["@claude a"])


class StartingOver(Reporting):
    @for_both
    def test_new_session_applies_after_the_run(self):
        real, asked = worker._chat_output, []

        def output(argv, *rest, **options):
            if len(self.calls()) == 1 and not asked:
                asked.append(True)
                self.new()
                self.assertIsNotNone(self.record())
            return real(argv, *rest, **options)

        with mock.patch.object(worker, "_chat_output", output):
            self.run_responder(self.says(f"@{self.name} a"), self.says(f"@{self.name} b"), self.says(f"@{self.name} c"))
        self.assertEqual((self.answers(), asked), (["turn 1", "turn 2", "turn 1"], [True]))
        # It is given what was written lately, with its own answers.
        self.assertIn(": turn 2\n", self.calls()[-1]["prompt"])

    def test_the_next_mention_is_in_the_new_session_however_soon_it_comes(self):
        self.run_responder(self.says("@claude a"))
        self.often.stop()
        self.asked.clear()

        def at_once():
            self.person("new")
            self.says("@claude b")()

        self.run_responder(at_once)
        self.assertEqual(self.answers(), ["turn 1", "turn 1"])
        # Once at the start and once for the mention.
        self.assertEqual(len(self.reports()), 2)

    @for_both
    def test_work_in_the_app_is_noted_first(self):
        self.run_responder(self.says(f"@{self.name} a"), self.app_turn, self.new, nothing,
                           lambda: self.assertIsNone(self.record()), self.says(f"@{self.name} b"))  # fmt: skip
        self.assertEqual(self.answers(), ["turn 1", NOTE, "turn 1"])

    def test_nothing_is_noted_where_that_is_switched_off(self):
        self.run_responder(self.says("@claude a"), self.app_turn, self.new, nothing, lambda: self.assertIsNone(self.record()),
                           more=("--no-notes",))  # fmt: skip
        self.assertEqual(self.answers(), ["turn 1"])

    def test_the_work_is_not_lost_while_the_server_is_away(self):
        away = []

        def ask(body):
            if away and body["op"] == "read":
                raise ConnectionError("away")
            return self.ask(body)

        self.run_responder(self.says("@claude a"), self.app_turn, lambda: away.append(1), self.new, nothing, nothing,
                           lambda: self.assertIsNotNone(self.record()), away.clear, nothing, ask=ask)  # fmt: skip
        self.assertEqual((self.answers(), self.record()), (["turn 1", NOTE], None))

    @for_both
    def test_it_gets_a_group_out_of_an_app_that_is_at_work(self):
        self.run_responder(
            self.says(f"@{self.name} a"), self.app_starts, self.says(f"@{self.name} b"), nothing,
            lambda: self.assertEqual(self.responder.activity, dict(website="waiting")), self.new, nothing, nothing,
        )  # fmt: skip
        # What the app did so far is told of, and the mention that waited is answered.
        self.assertEqual(self.answers(), ["turn 1", NONE, "turn 1"])
        self.assertEqual(self.responder.activity, {})

    @for_both
    def test_it_gets_a_group_out_of_a_folder_that_does_not_come_back(self):
        folder = self.work / "website"
        for work in (nothing, self.app_turn):
            self.prepare()
            folder = self.work / "website"
            folder.mkdir()
            self.run_responder(self.says(f"@{self.name} a"), work, folder.rmdir, self.says(f"@{self.name} b"),
                               lambda: self.assertEqual(self.answers()[-1], AWAY), self.new, nothing,
                               lambda: self.assertIsNone(self.record()), self.says(f"@{self.name} c"))  # fmt: skip
            self.assertEqual((self.answers()[-1], self.calls()[-1]["folder"]), ("turn 1", str(self.work)))

    def test_it_gets_a_group_out_of_a_session_that_cannot_be_read(self):
        self.run_responder(self.says("@claude a"))
        self.session_file(self.record()["id"]).write_text("")
        self.run_responder(self.says("@claude b"), nothing, self.new, nothing, nothing)
        self.assertEqual(self.answers(), ["turn 1", "turn 1"])

    def test_a_record_that_could_not_be_saved_is_left_too(self):
        def full():
            with mock.patch.object(worker.ChatSessions, "put", side_effect=OSError("disk full")):
                self.responder._save("website", self.record())
            self.assertIn("website", self.responder.unsaved)

        self.run_responder(self.says("@claude a"), full, self.new, nothing, self.says("@claude b"))
        self.assertEqual(self.answers(), ["turn 1", "turn 1"])

    @for_both
    def test_a_session_that_cannot_be_dropped_now_is_dropped_later(self):
        real, full, tries = worker.ChatSessions.drop, [], []

        def drop(sessions, group):
            tries.append(group)
            if full:
                raise OSError("disk full")
            real(sessions, group)

        def look(done):
            self.assertEqual((self.record() is None, self.said("starts a new session")), (done, int(done)))

        with mock.patch.object(worker.ChatSessions, "drop", drop):
            self.run_responder(
                self.says(f"@{self.name} a"), self.app_starts, lambda: full.append(1), self.new, nothing, nothing,
                lambda: look(False), full.clear, nothing, lambda: look(True), self.says(f"@{self.name} b"),
            )  # fmt: skip
        self.assertGreater(len(tries), 2)
        self.assertEqual(self.said("disk full"), 1, self.seen)
        # What the app did is told of once.
        self.assertEqual(self.answers(), ["turn 1", NONE, "turn 1"])

    def test_an_end_just_after_a_later_withdrawal_tells_nothing_untrue(self):
        self.codex_app("ignores")
        before, real, sessions = self.record(), worker._chat_server, worker.ChatSessions(self.state, "codex")
        run = dict(ends=1, chats=1, process=0, after=1, undo=dict(given=1, ahead=[]))
        sessions.put("website", dict(before, given=2, running=run))
        sessions.hand(dict(client="c1", session=before["id"], folder=before["folder"], group="website", program="codex",
                           since=self.now(), after=1, queued=True))  # fmt: skip
        (self.home / "queue.json").write_text(json.dumps([dict(id="q1", input=[], clientUserMessageId="c1")]))

        @contextlib.contextmanager
        def server(argv, **options):
            with real(argv, **options) as found:
                yield found
            raise SystemExit(143)

        with mock.patch.object(worker, "_chat_server", server), self.assertRaises(SystemExit):
            self.run_responder(nothing)
        self.assertEqual(self.waiting(), ([], []))
        self.run_responder(nothing, lambda: time.sleep(0.15), nothing, nothing)
        self.assertEqual((self.answers(), self.record()), (["turn 1"], before))

    def test_a_run_of_a_killed_responder_is_waited_for(self):
        self.run_responder(self.says("@claude a"))
        self.app_writes(dict(type="user", uuid="x", parentUuid=self.record()["mark"],
                             message=dict(role="user", content=worker.CHAT_ASKED)))  # fmt: skip
        record = dict(self.record(), running=dict(RUNNING, process=os.getpgid(0)))
        worker.ChatSessions(self.state, "claude").put("website", record)
        self.run_responder(self.new, nothing, lambda: self.assertIsNotNone(self.record()), lambda: self.later(700),
                           nothing, nothing)  # fmt: skip
        self.assertEqual((self.record(), self.answers()), (None, ["turn 1"]))

    def codex_app(self, does):
        """One mention was answered, and then Codex's app opened the session."""
        self.name, self.command = "codex", "codex exec"
        for name, value in dict(CHAT_TAKE=0.1, CHAT_LOOK=0.02, CHAT_LIST=0.05, CHAT_GONE=0.1).items():
            mock.patch.object(worker, name, value).start()
        self.run_responder(self.says("@codex a"))
        path = self.session_file(self.record()["id"])
        writer = path.with_name(path.name + ".writer")
        writer.write_text(does)
        return writer

    def waiting(self):
        """What is in Codex's queue, and what is on record of it."""
        return json.loads((self.home / "queue.json").read_text()), worker.ChatSessions(self.state, "codex").handed()

    def test_an_end_just_after_a_withdrawal_leaves_nothing_to_tell(self):
        self.codex_app("ignores")
        before, real = self.record(), worker._chat_server

        @contextlib.contextmanager
        def server(argv, **options):
            with real(argv, **options) as found:
                yield found
            raise SystemExit(143)

        with mock.patch.object(worker, "_chat_server", server), self.assertRaises(SystemExit):
            self.run_responder(self.says("@codex b"))
        self.assertEqual((self.waiting(), self.record()), (([], []), before))

    def test_a_message_that_waits_for_codex_is_still_withdrawn(self):
        writer = self.codex_app("ignores keeps")

        def dropped():
            self.assertIsNone(self.record())
            self.assertEqual([len(found) for found in self.waiting()], [1, 1])
            writer.write_text("ignores")

        self.run_responder(self.says("@codex b"), self.new, nothing, dropped, lambda: self.later(61), nothing,
                           self.says("@codex c"))  # fmt: skip
        self.assertEqual(self.waiting(), ([], []))
        self.assertEqual((len(self.answers()), self.answers()[-1]), (3, "turn 1"))


class Opening(Reporting):
    @for_both
    def test_open_starts_the_app_in_the_sessions_folder(self):
        self.display()
        folder = self.work / "website"
        folder.mkdir()
        self.run_responder(self.says(f"@{self.name} a"), lambda: self.person("open"), self.opened)
        opened, record = self.opened(), self.record()
        self.assertEqual((opened["args"], opened["folder"]), ([self.link(record)], str(folder)))
        # The end of the responder and of its group does not reach it.
        self.assertNotEqual(opened["session"], os.getsid(0))

    def test_open_does_not_wait_for_a_run_in_another_group(self):
        self.display()
        self.run_responder(self.says("@claude a"))
        os.environ["FAKE"] = "hang"
        real = worker._chat_output

        def output(argv, text, limit, *rest, **options):
            self.requests.append(dict(group="website", op="open"))
            return real(argv, text, 1, *rest, **options)

        with mock.patch.object(worker, "_chat_output", output):
            self.run_responder(self.says("@claude b", "general"), lambda: self.assertTrue((self.home / "opened.json").exists()))

    def test_open_without_a_free_session_does_nothing(self):
        self.display()
        with mock.patch.object(worker, "_chat_start_app") as start:
            # Not known, or of another agent.
            self.requests = [dict(group="website", op="open"), dict(group="../x", op="open")]
            self.run_responder(self.fetched)
            self.run_responder(self.says("@claude a"))
            self.requests = [dict(group="website", op="open")]
            self.run_responder(self.fetched, command="codex exec")
            os.environ["FAKE"] = "hang"
            real = worker._chat_output

            def output(argv, text, limit, *rest, **options):
                self.requests.append(dict(group="website", op="open"))
                return real(argv, text, 0.6, *rest, **options)

            with mock.patch.object(worker, "_chat_output", output):
                self.run_responder(self.says("@claude b"))
            start.assert_not_called()
        self.assertEqual(sum("not opened" in line for line in self.seen), 4, self.seen)

    def test_an_app_that_does_not_start_is_said_in_the_log(self):
        self.run_responder(self.says("@claude a"), lambda: self.requests.append(dict(group="website", op="open")), self.fetched)
        self.assertTrue(any("display" in line for line in self.seen), self.seen)
        self.display()
        self.run_responder(lambda: self.requests.append(dict(group="website", op="open")), self.fetched, self.says("@claude b"),
                           command="claude -p")  # fmt: skip
        self.opened()
        with mock.patch.object(worker.subprocess, "Popen", side_effect=FileNotFoundError("the folder is gone")):
            self.run_responder(lambda: self.requests.append(dict(group="website", op="open")), self.fetched)
        self.assertTrue(any("the folder is gone" in line for line in self.seen), self.seen)

    def open(self, *words):
        return worker.chat_cli(["open", *words], self.fail, self.state, self.seen.append)

    @for_both
    def test_the_open_command(self):
        with self.assertRaisesRegex(ValueError, f"^No session of {self.name} in website on this computer.$"):
            self.open(self.name, "website")
        self.run_responder(self.says(f"@{self.name} a"))
        record, started = self.record(), []
        os.chdir(self.root)
        with mock.patch.object(os, "execvp", lambda *args: started.append((os.getcwd(), *args))):
            self.open(self.name, "website")
        argv = [self.name, "--resume" if self.name == "claude" else "resume", record["id"]]
        self.assertEqual(started, [(str(self.work), self.name, argv)])
        # On Windows nothing takes another program's place, and none is taken from the
        # folder of the session or the one that this is started in.
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        os.chdir(elsewhere)
        for folder in (self.work, elsewhere):
            (folder / f"{self.name}.exe").touch()
        with mock.patch.object(worker, "WINDOWS", True), mock.patch.object(worker.subprocess, "call", return_value=3) as call:
            with self.assertRaisesRegex(ValueError, f"^{self.name} is not installed here"):
                self.open(self.name, "website")
            call.assert_not_called()
            self.program(f"{self.name}.exe", "")
            self.assertEqual(self.open(self.name, "website"), 3)
        self.assertEqual(call.call_args.args[0], [str(self.root / f"bin/{self.name}.exe"), *argv[1:]])
        self.assertEqual(call.call_args.kwargs["cwd"], str(self.work))
        self.assertEqual(call.call_args.kwargs["env"]["NoDefaultCurrentDirectoryInExePath"], "1")
        self.assertEqual(Path.cwd(), elsewhere)

    def test_on_windows_a_program_named_from_a_folder_is_recorded_whole(self):
        # Later it would mean another one, seen from wherever the person is.
        self.program("claude.exe", "")
        os.chdir(self.root)
        records = []
        with (
            mock.patch.object(worker, "WINDOWS", True),
            mock.patch.object(worker.ChatSessions, "put", lambda sessions, group, record: records.append(dict(record))),
            mock.patch.object(subprocess, "Popen", side_effect=OSError("seen enough")),
        ):
            for command in ("bin/claude.exe -p", "claude -p"):
                self.run_responder(self.says("@claude a"), command=command)
                self.assertEqual(records[-1]["program"], str(self.root / "bin/claude.exe") if "/" in command else "claude")

    def test_the_open_command_uses_the_responders_program_and_model(self):
        self.program("claude", AGENT.replace("args, mode = Path(sys.argv[0]).name, sys.argv[1:],",
                                             "args, mode = 'claude', [a for a in sys.argv[1:] if a not in ('--model', 'opus')],"), "bin/other")
        other = self.root / "bin/other/claude"
        self.run_responder(self.says("@claude a"), command=f"{other} -p --model opus")
        record = self.record()
        self.assertEqual((self.answers(), record["program"], record["model"]), (["turn 1"], str(other), "opus"))
        started = []

        def opened():
            with mock.patch.object(os, "execvp", lambda name, argv: started.append(argv)):
                self.open("claude", "website")
            return started.pop()

        self.assertEqual(opened(), [str(other), "--resume", record["id"], "--model", "opus"])
        # Continued by another command: that one is meant from now on.
        self.run_responder(self.says("@claude b"))
        self.assertEqual((self.record()["program"], "model" in self.record()), ("claude", False))
        self.assertEqual(opened(), ["claude", "--resume", record["id"]])
        # One that is gone, and a record of before.
        sessions = worker.ChatSessions(self.state, "claude")
        for changed in (dict(record, program=str(self.root / "gone/claude")),
                        {k: v for k, v in record.items() if k not in ("program", "model")}):  # fmt: skip
            sessions.put("website", changed)
            self.assertEqual(opened()[0], "claude")
        for wrong in (dict(program=7), dict(model=["x"])):
            sessions.put("website", dict(record, **wrong))
            self.assertEqual(self.record(), {})

    @for_both
    def test_the_open_command_can_open_the_app(self):
        self.run_responder(self.says(f"@{self.name} a"))
        with self.assertRaisesRegex(ValueError, "^The app cannot be opened: .*display"):
            self.open(self.name, "website", "--app")
        self.display()
        self.assertEqual(self.open(self.name, "website", "--app"), 0)
        self.assertEqual(self.opened()["args"], [self.link(self.record())])

    def test_the_open_command_says_why_it_cannot(self):
        with self.assertRaisesRegex(ValueError, "NAME GROUP"):
            self.open("claude")
        self.run_responder(self.says("@claude a"))
        sessions, record = worker.ChatSessions(self.state, "claude"), self.record()
        for changes, why in (
            (dict(running=RUNNING), "^claude is answering in website. Wait for the answer first.$"),
            (dict(folder=str(self.root / "gone")), "gone"),
            (dict(agent="other"), "^No session of claude in website on this computer.$"),
        ):
            sessions.put("website", dict(record, **changes))
            with mock.patch.object(os, "execvp") as start, self.assertRaisesRegex(ValueError, why):
                self.open("claude", "website")
            start.assert_not_called()
        sessions.put("website", record)
        (self.root / "bin/claude").unlink()
        with self.assertRaisesRegex(ValueError, "claude is not installed"):
            self.open("claude", "website")


class Away(unittest.TestCase):
    """A registered computer behind a proxy, and what counts as a server that is away."""

    def answer(self, status, text, length=None):
        class Door(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(status)
                self.send_header("Content-Length", str(len(text) if length is None else length))
                self.end_headers()
                self.wfile.write(text)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Door)
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        machine = dict(server=f"http://127.0.0.1:{server.server_port}", token="t", machine="pc")
        asked = []
        with mock.patch.object(worker, "chat_cli", lambda argv, ask, state: asked.append(ask)):
            client.chat_command(["groups"], machine, Path("."))
        try:
            return asked[0](dict(op="groups"))
        finally:
            thread.join()
            server.server_close()

    def test_a_proxy_without_its_server_is_a_server_that_is_away(self):
        for status in (500, 502, 503, 504, 507, 599):
            with self.assertRaisesRegex(worker.ServerTrouble, str(status)):
                self.answer(status, b"<html>Bad gateway</html>")
        with self.assertRaisesRegex(worker.ServerTrouble, "^Too many messages.$"):
            self.answer(429, b'{"detail": "Too many messages."}')
        self.assertTrue(issubclass(worker.ServerTrouble, ConnectionError))
        # The proxy's own page can be cut as well.
        with self.assertRaisesRegex(ConnectionError, "502"):
            self.answer(502, b"<html>", 40)
        for text, length in ((b"", None), (b'{"groups": [', None), (b'{"groups"', 40)):
            with self.assertRaises(ConnectionError):
                self.answer(200, text, length)

    def test_a_refusal_stays_one(self):
        self.assertEqual(self.answer(200, b'{"groups": []}'), dict(groups=[]))
        for status, text, why in (
            (400, b'{"detail": "Unknown chat request."}', "^Unknown chat request.$"),
            (403, b'{"error": "Registration revoked."}', "^Registration revoked.$"),
            (404, b"<html>", "^The server answered 404.$"),
        ):
            with self.assertRaisesRegex(ValueError, why):
                self.answer(status, text)

    def test_nobody_there_is_away_too(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            with self.assertRaises(OSError):
                worker.machine_post(f"http://127.0.0.1:{taken.getsockname()[1]}", "chat-machine", "t", {})


if __name__ == "__main__":
    unittest.main()
