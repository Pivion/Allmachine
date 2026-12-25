"""What agents are doing, the message for all of them, and the commands for both."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import HTTPException

from allmachine import client, presence, worker
from allmachine.accounts import transaction
from tests import test_agent, test_desktops

KEY, ORIGIN, URL = test_agent.KEY, test_agent.ORIGIN, test_agent.URL
ROOT = Path(__file__).resolve().parents[1]
ONE, TWO = {"as": "claude", "session": "a1"}, {"as": "claude", "session": "b2"}


class Kept(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path, self.time = Path(tmp.name) / "db.sqlite", 1_800_000_000
        with transaction(self.path) as db:
            db.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY, machine TEXT, project TEXT, status TEXT, created INT, updated INT)")
        self.p = presence.Presence(self.path, lambda name: name if name == "Game" else "", now=lambda: self.time)

    def hello(self, body, kind="desktop", origin="main"):
        return self.p.hello(body, kind, origin)

    def run_job(self, who=ONE, program="make", project="Game", why="", status="running"):
        with transaction(self.path) as db:
            job = db.execute(
                "INSERT INTO jobs(machine,project,status,created,updated) VALUES('pc',?,?,?,?)", (project, status, self.time, self.time)
            ).lastrowid
            self.p.ran(db, job, program, project, presence.identity(who, "desktop", "main"), why)
        return job

    def end(self, job, status):
        with transaction(self.path) as db:
            db.execute("UPDATE jobs SET status=?,updated=? WHERE id=?", (status, self.time, job))

    def agents(self):
        return self.p.overview()["agents"]

    def test_the_message_is_shown_until_it_is_cleared_and_knows_who_saw_it(self):
        self.hello(ONE)
        self.hello(TWO)
        self.p.tell(dict(op="message", text="Shutting down at 23:00"), "Ana")
        self.assertEqual([a["told"] for a in self.agents()], [False, False])
        for _ in range(2):
            said = self.hello(ONE)["message"]
            self.assertEqual((said["text"], said["author"]), ("Shutting down at 23:00", "Ana"))
        self.assertEqual({a["session"]: a["told"] for a in self.agents()}, dict(a1=True, b2=False))
        # The same words again are a new message that nobody has seen.
        self.p.tell(dict(op="message", text="Shutting down at 23:00"), "Ana")
        self.assertEqual({a["told"] for a in self.agents()}, {False})
        self.assertTrue(self.p.tell(dict(op="clear"), "Ana")["cleared"])
        self.assertIsNone(self.hello(ONE)["message"])

    def test_a_message_can_end_by_itself_and_has_limits(self):
        self.p.tell(dict(op="message", text="x", minutes=10), "Ana")
        self.time += 599
        self.assertTrue(self.hello(ONE)["message"])
        self.time += 1
        self.assertIsNone(self.hello(ONE)["message"])
        for bad in (dict(text=""), dict(text="a\nb"), dict(text="\x1b[2J"), dict(text="x" * 501), dict(text="x", minutes=0), dict(text="x", minutes="5"), dict(text=None)):
            with self.assertRaises(HTTPException, msg=bad):
                self.p.tell(dict(bad, op="message"), "Ana")
        with self.assertRaises(HTTPException):
            self.p.tell(dict(op="other"), "Ana")

    def test_every_running_job_of_an_agent_is_shown_then_the_last(self):
        a = self.run_job(why="building")
        b = self.run_job(program="pytest")
        (agent,) = self.agents()
        self.assertEqual([(j["job"], j["program"], j["why"]) for j in agent["running"]], [(b, "pytest", ""), (a, "make", "building")])
        self.assertIsNone(agent["last"])
        self.end(b, "success")
        self.assertEqual([j["job"] for j in self.agents()[0]["running"]], [a])
        self.time += 60
        self.end(a, "failed")
        (agent,) = self.agents()
        self.assertEqual((agent["running"], agent["last"]["program"], agent["last"]["status"]), ([], "pytest", "success"))

    def test_other_tools_count_and_looking_does_not(self):
        self.hello(dict(ONE, tool="nas", why="making room"))
        self.assertEqual((self.agents()[0]["last"]["program"], self.agents()[0]["last"]["why"]), ("allmachine nas", "making room"))
        self.time += 5
        self.hello(dict(ONE, tool="--token abc"))
        self.hello(ONE)
        self.assertEqual(self.agents()[0]["last"]["until"], self.time - 5)
        # What runs is said before what was done beside it.
        self.run_job()
        self.hello(dict(ONE, tool="vm"))
        self.assertEqual([j["program"] for j in self.agents()[0]["running"]], ["make"])

    def test_what_an_agent_says_it_does_stands_until_said_anew(self):
        self.hello(dict(ONE, doing="rewriting the docs", project="Game"))
        self.run_job(why="a test")
        (agent,) = self.agents()
        self.assertEqual((agent["doing"], agent["project"]), ("rewriting the docs", "Game"))
        self.hello(dict(ONE, doing="", project="gone"))
        self.assertEqual((self.agents()[0]["doing"], self.agents()[0]["project"]), ("", ""))

    def test_agents_are_told_apart_and_bad_names_stop_nothing(self):
        for body in (ONE, TWO, {}, {"as": "\x1b", "session": "../x"}, {"as": 5, "session": 5}, {"as": "claude"}):
            self.hello(body)
        self.hello(ONE, "machine", "pc")
        self.assertEqual(
            sorted((a["kind"], a["name"], a["session"]) for a in self.agents()),
            [("desktop", "agent", ""), ("desktop", "claude", ""), ("desktop", "claude", "a1"), ("desktop", "claude", "b2"), ("machine", "claude", "a1")],
        )

    def test_an_agent_goes_an_hour_after_its_last_command_unless_it_runs_something(self):
        job = self.run_job()
        self.hello(TWO)
        self.time += presence.ACTIVE
        self.assertEqual([a["session"] for a in self.agents()], ["a1"])
        self.end(job, "success")
        self.assertEqual(self.agents(), [])
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ran").fetchone()[0], 0)

    def test_one_place_cannot_crowd_out_the_others_or_fill_the_server(self):
        self.hello(ONE)
        self.p.tell(dict(op="message", text="Save everything"), "Ana")
        for n in range(400):
            said = self.hello({"as": "x", "session": f"{n:x}"}, "machine", "pc")
            # Over the limit nothing is kept, and the message is given all the same.
            self.assertEqual(said["message"]["text"], "Save everything")
        with transaction(self.path) as db:
            count = db.execute("SELECT count(*) FROM agent_presence").fetchone()[0]
        self.assertLessEqual(count, presence.PLACE + 1)
        self.assertIn("claude", [a["name"] for a in self.agents()])
        # Nobody has to look for old ones to go.
        self.time += presence.ACTIVE + 1
        self.hello(TWO)
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_presence").fetchone()[0], 1)

    def test_a_private_desktop_is_not_named_to_others(self):
        self.hello(dict(ONE, doing="secret plan", project="Game"), origin="hidden")
        self.hello(TWO)
        seen = self.p.overview(lambda kind, origin: "Name of " + origin, lambda kind, origin: origin != "hidden")
        self.assertNotIn("hidden", str(seen))
        self.assertNotIn("secret plan", str(seen))
        self.assertEqual(sorted(a["origin_name"] for a in seen["agents"]), ["A private desktop", "Name of main"])

    def test_there_is_an_end_to_how_many_are_kept(self):
        with patch.object(presence, "AGENTS", 3):
            for n in range(6):
                self.time += 1
                self.hello({"as": f"a{n}"})
            self.assertEqual([a["name"] for a in self.agents()], ["a5", "a4", "a3"])


class Server(unittest.TestCase):
    setUp = test_agent.AgentTests.setUp
    request = test_agent.AgentTests.request
    offer = test_agent.AgentTests.offer

    def post(self, body, code=200, action="agents", **headers):
        reply = self.c.post("/api/" + action, json=body, headers=headers or ORIGIN)
        self.assertEqual(reply.status_code, code, reply.text)
        return reply.json() if code == 200 else None

    def test_a_job_says_who_started_it_without_its_arguments(self):
        self.offer("a" * 34)
        body = dict(self.body, argv=["/opt/secret/tool", "--password", "hunter2"])
        self.request(**body, agent=dict(ONE, why="the nightly build"))
        shown = self.c.get("/api/state").json()["agents"]
        (agent,) = shown["agents"]
        (job,) = agent["running"]
        self.assertEqual((agent["name"], agent["origin"], agent["project"]), ("claude", "main", "Project"))
        self.assertEqual((job["program"], job["machine_name"], job["why"]), ("tool", "Desktop", "the nightly build"))
        for secret in ("hunter2", "/opt/secret"):
            self.assertNotIn(secret, str(shown))
        # What cannot be read is left out, and the job runs all the same.
        for odd in (None, "x", dict(why=5), {"as": "\x00", "why": "\n"}):
            self.request(action="stop", id=self.c.get("/api/state").json()["jobs"][0]["id"])
            self.assertEqual(self.request(**self.body, agent=odd)["status"], "queued")

    def test_the_way_in_for_desktops(self):
        self.post(dict(op="message", text="Save everything"))
        said = self.request(action="agents", op="hello", **ONE)
        self.assertEqual((said["message"]["text"], said["message"]["author"]), ("Save everything", "owner"))
        self.assertTrue(self.request(action="agents", op="list")["agents"][0]["told"])
        # The message has nothing to do with whether agents may run commands.
        self.q.sites.general["agent_commands"] = False
        self.assertTrue(self.request(action="agents", op="hello")["message"])
        for desktop in ("gone", "../x"):
            with self.assertRaises(HTTPException):
                self.request(action="agents", op="hello", desktop_id=desktop)
        with self.assertRaises(HTTPException):
            self.request(action="agents", op="message", text="x")

    def test_a_private_desktop_stays_unnamed_whoever_asks_as_it(self):
        """Desktops share one connection, so which one asks is only what it says."""
        self.q.sites.general["notes_enabled"] = True
        self.q.presence.hello(dict(ONE, doing="secret plan"), "desktop", "hidden")
        self.q.notes.handle(dict(op="add", text="from there"), "desktop", "hidden")
        shared = lambda kind, origin: origin != "hidden"  # noqa: E731
        with patch.object(self.q, "desktop_exists", lambda key: True, create=True), patch.object(self.q, "shared_place", shared):
            for body in (dict(action="agents", op="list"), dict(action="notes", op="read"), dict(action="notes", op="search", words="there")):
                said = str(self.request(**body, desktop_id="hidden"))
                self.assertNotIn("secret plan", said)
                self.assertNotIn("hidden", said)

    def test_the_way_in_for_computers(self):
        key = dict(authorization="Bearer " + KEY)
        self.post(dict(op="message", text="Save everything"))
        said = self.post(dict(ONE, op="hello", machine="client"), action="agents-machine", **key)
        self.assertEqual(said["message"]["text"], "Save everything")
        (agent,) = self.post(dict(op="list", machine="client"), action="agents-machine", **key)["agents"]
        self.assertEqual((agent["kind"], agent["origin_name"]), ("machine", "Desktop"))
        self.post(dict(op="message", text="x", machine="client"), 400, action="agents-machine", **key)
        self.post(dict(op="hello", machine="client"), 403, action="agents-machine", authorization="Bearer " + "b" * 42)
        self.q.machines["client"]["expires"] = 9e9
        self.post(dict(op="hello", machine="client"), 403, action="agents-machine", **key)

    def test_only_administrators_write_it(self):
        from allmachine.accounts import Accounts

        self.post(dict(op="message", text="x"), 403, origin="https://evil.example.org")
        for role, sees in (("operator", True), ("viewer", False)):
            with patch.object(Accounts, "user", return_value=dict(name="x", role=role)):
                self.post(dict(op="message", text="x"), 403)
                self.assertEqual(bool(self.c.get("/api/state").json()["agents"]), sees, role)

    def test_a_desktop_with_an_older_tool_finds_it_in_what_it_prints(self):
        import asyncio
        import json
        import os

        from allmachine import agent

        self.post(dict(op="message", text="Save everything"))
        path = self.root / "agent.sock"

        async def ask(body):
            listener = await agent.listen(self.q, path, uid=os.getuid(), gid=os.getgid())
            reader, writer = await asyncio.open_unix_connection(str(path), limit=2**20)
            writer.write(json.dumps(body).encode() + b"\n")
            reply = json.loads(await reader.readline())
            writer.close()
            listener.close()
            return reply

        self.assertIn("Save everything", asyncio.run(ask(dict(action="list")))["message"])
        self.assertNotIn("message", asyncio.run(ask(dict(action="list", told=True))))


@unittest.skipIf(sys.platform == "win32", "The desktop tool runs on Linux")
class Desktop(unittest.TestCase):
    """The allmachine command of a cloud desktop, with the dashboard behind it."""

    request = test_agent.AgentTests.request
    offer = test_agent.AgentTests.offer
    post = Server.post

    def setUp(self):
        test_agent.AgentTests.setUp(self)
        spec = importlib.util.spec_from_file_location("agent_tool", ROOT / "deploy/container/agent.py")
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)
        self.tool.refresh_guide = lambda: None  # It would be this computer's own home.
        self.ran, self.away = [], None

    def call(self, *argv, environment=(("CLAUDECODE", "1"), ("CLAUDE_CODE_SESSION_ID", "the-session"))):
        def exchange(body, timeout=12):
            if self.away:
                raise self.away
            try:
                return self.request(**json.loads(json.dumps(body)))
            except HTTPException as exc:
                return dict(error=exc.detail)

        def execv(tool, args):
            self.ran.append(args)
            raise SystemExit(0)  # The other program takes over.

        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(self.tool, "exchange", exchange), patch.object(self.tool.os, "execv", execv),
            patch.dict(os.environ, dict(environment), clear=True), patch.object(sys, "argv", ["allmachine", *argv]),
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
        ):  # fmt: skip
            try:
                self.tool.main()
            except SystemExit as stopped:
                if stopped.code:
                    raise
        return out.getvalue(), err.getvalue()

    def test_every_command_shows_the_message_first_and_keeps_its_output_clean(self):
        self.offer("a" * 34)
        self.post(dict(op="message", text="Shutting down at 23:00"))
        for argv in (["list"], ["context"], ["agents"]):
            out, err = self.call(*argv)
            self.assertIn("Message for every agent, from owner, just now: Shutting down at 23:00", err)
            self.assertNotIn("Shutting down", out)
        self.assertTrue(self.c.get("/api/state").json()["agents"]["agents"][0]["told"])
        self.post(dict(op="clear"))
        self.assertEqual(self.call("list")[1], "")

    def test_a_job_with_a_reason(self):
        self.offer("a" * 34)
        self.call("run", "-x", "nightly build", "client", "--wait", "0", "--", "make", "--secret")
        out, _ = self.call("agents")
        self.assertRegex(out, r'claude \(you\) · main\n +make on Desktop, since just now, job 1 · "nightly build"')
        self.assertNotIn("--secret", out)
        # Another session of the same program is another agent.
        out, _ = self.call("agents", environment=[("CLAUDECODE", "1"), ("CLAUDE_CODE_SESSION_ID", "x")])
        self.assertRegex(out, r"claude · main\n +make on Desktop")
        self.assertRegex(out, r"claude \(you\) · main\n +looked around")
        self.assertNotIn("the-session", str(self.c.get("/api/state").json()["agents"]))

    def test_a_reason_before_any_command_and_alone(self):
        self.offer("a" * 34)
        self.call("-x", "making room", "nas", "drop", "secret-name")
        self.assertEqual(self.ran, [["/usr/local/bin/allmachine-nas", "drop", "secret-name"]])
        out, _ = self.call("agents")
        self.assertIn('last: allmachine nas, just now · "making room"', out)
        self.assertNotIn("secret-name", out)
        self.assertIn("The others see it", self.call("-x", "rewriting the docs")[0])
        # It counts as having seen the message, so it shows it.
        self.post(dict(op="message", text="Save everything"))
        self.assertIn("Save everything", self.call("-x", "rewriting the docs")[1])
        self.assertTrue(self.c.get("/api/state").json()["agents"]["agents"][0]["told"])
        self.post(dict(op="clear"))
        self.assertIn('"rewriting the docs"', self.call("agents")[0])
        self.assertIn("Cleared", self.call("-x", "")[0])
        self.assertNotIn("rewriting", self.call("agents")[0])
        with self.assertRaises(SystemExit):
            self.call("-x")

    def test_a_server_that_is_away_or_older_stops_no_command(self):
        self.away = ConnectionRefusedError()
        self.call("-x", "why", "vm", "list")
        self.away = None
        with patch.object(self.q, "agents_there", side_effect=HTTPException(400, "Choose a machine")):
            self.call("vm", "list")
        self.assertEqual(self.ran, [["/usr/local/bin/allmachine-vm", "list"]] * 2)


class Computer(unittest.TestCase):
    """allmachine on a registered computer."""

    setUp = test_agent.AgentTests.setUp
    post = Server.post

    def call(self, *argv, code=0):
        def machine_post(url, action, token, body, certificate=None):
            reply = self.c.post("/api/" + action, json=body, headers=dict(authorization="Bearer " + token))
            if reply.status_code != 200:
                raise ValueError(reply.text)
            return reply.json()

        out, err = io.StringIO(), io.StringIO()
        record = dict(server=URL, token=KEY, machine="client")
        with patch.object(worker, "machine_post", machine_post), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(client.agent_command(list(argv), record), code)
        return out.getvalue(), err.getvalue()

    def test_notes_and_agents_show_the_message(self):
        self.q.sites.general["notes_enabled"] = True
        self.post(dict(op="message", text="Save everything"))
        self.assertIn("Save everything", self.call("-x", "looking for a trap", "notes")[1])
        out, err = self.call("agents")
        self.assertIn("Save everything", err)
        self.assertIn('last: allmachine notes, just now · "looking for a trap"', out)
        # Without the notes, who is there is still known.
        self.q.sites.general["notes_enabled"] = False
        self.assertIn("Save everything", self.call("-x", "drawing")[1])
        self.assertIn('"drawing"', self.call("agents")[0])
        for wrong in (["-x"], ["-x", "why", "status"]):
            with self.assertRaises(ValueError):
                self.call(*wrong)
        with self.assertRaisesRegex(ValueError, "Register"):
            client.agent_command(["agents"], None)


class Levels(test_desktops.DesktopIntegration):
    def test_only_the_development_level_writes_the_message(self):
        create = dict(op="create", name="Dev", access="admin", options=test_desktops.OPTIONS)
        key = self.post("desktops", create).json()["id"]
        asked = dict(method="POST", action="agents", body=dict(op="message", text="Save everything"))
        self.give(key, "admin", "Dev")
        self.assertEqual(self.control(key, **asked)["status"], 403)
        self.give(key, "development", "Dev")
        self.assertEqual(self.control(key, **asked)["data"]["message"]["author"], "Dev (cloud desktop)")


for name in dir(test_desktops.DesktopIntegration):
    # Only the set-up is wanted from there.
    if name.startswith("test_"):
        setattr(Levels, name, None)
