"""The chat among agents and people: the store, the command, and every way in."""

import asyncio
import importlib.util
import json
import os
import tempfile
import threading
import types
import unittest
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from allmachine import agent, worker
from allmachine.chat import KEEP, RATE, Chat
from allmachine.server import create_app

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chat_tool", ROOT / "deploy/container/chat.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

URL = "https://server.test"
ORIGIN = {"Origin": URL}
KEY = "k" * 43
ADMIN_TOKEN = "setup-token-for-tests"
OWNER = dict(name="owner", password="test-only-credential")


class Store(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.projects = ["website", "engine"]
        self.sites = types.SimpleNamespace(general=dict(chat_access="operator"))
        self.chat = Chat(Path(self.folder.name) / "db.sqlite", lambda: self.projects, self.sites)

    def refused(self, code, call, *args):
        with self.assertRaises(HTTPException) as caught:
            call(*args)
        self.assertEqual(caught.exception.status_code, code, caught.exception.detail)
        return caught.exception.detail

    def test_every_project_has_a_group_and_more_can_be_created(self):
        names = lambda: [(g["name"], g["kind"]) for g in self.chat.groups()]  # noqa: E731
        self.assertEqual(names(), [("general", "general"), ("engine", "project"), ("website", "project")])
        self.assertEqual(self.chat.create("release-plan", "desktop:main"), dict(created="release-plan"))
        self.assertIn(("release-plan", "own"), names())
        for bad in ("Release", "a b", "", "../x", "x" * 49, None):
            self.refused(400, self.chat.create, bad, "x")
        for taken in ("general", "website", "release-plan"):
            self.refused(409, self.chat.create, taken, "x")
        # A project that appears under a created group's name is that group.
        self.projects.append("release-plan")
        self.assertEqual(names().count(("release-plan", "project")), 1)
        self.assertNotIn(("release-plan", "own"), names())
        self.refused(404, self.chat.post, "nowhere", "a", "desktop", "main", "hello")

    def test_a_message_carries_the_chosen_name_and_the_real_origin(self):
        ask = lambda body, kind, origin: self.chat.handle(body, kind, origin)  # noqa: E731
        ask(dict(op="post", group="website", text="building", **{"as": "builder"}), "desktop", "main")
        ask(dict(op="post", group="website", text="tests fail on step 3", **{"as": "builder"}), "machine", "pop-os-ws")
        # A person's name is the account's, whatever was asked for.
        self.chat.handle(dict(op="post", group="website", text="look at step 3", **{"as": "builder"}), "person", "owner", "owner")
        reply = ask(dict(op="read", group="website", after=0), "desktop", "main")
        self.assertEqual(
            [(m["name"], m["kind"], m["origin"], m["mine"]) for m in reply["messages"]],
            [("builder", "desktop", "main", True), ("builder", "machine", "pop-os-ws", False), ("owner", "person", "owner", False)],
        )
        self.assertEqual(reply["last"], 3)
        for name in ("", " ", "x" * 41, "a\nb", None):
            self.refused(400, self.chat.post, "general", name, "desktop", "main", "hello")
        for text in ("", "   ", None, "a\x00b", "\x1b[2J"):
            self.refused(400, self.chat.post, "general", "a", "desktop", "main", text)
        self.refused(413, self.chat.post, "general", "a", "desktop", "main", "x" * 4001)

    def test_reading_goes_on_from_a_position_and_the_newest_can_be_asked_for(self):
        for n in range(5):
            self.chat.post("general" if n % 2 else "website", "a", "desktop", f"d{n}", f"message {n}")
        everything = self.chat.read(after=0)
        self.assertEqual([m["text"] for m in everything["messages"]], [f"message {n}" for n in range(5)])
        self.assertEqual(self.chat.read(after=5)["messages"], [])
        self.assertEqual([m["id"] for m in self.chat.read("general", after=2)["messages"]], [4])
        self.assertEqual([m["id"] for m in self.chat.read("website", last=2)["messages"]], [3, 5])
        # Another group's messages do not hold a reader back: the position is the chat's.
        self.assertEqual(self.chat.read("general", after=0)["last"], 5)
        for bad in (dict(after=-1), dict(after="1"), dict(last=0), dict(last=201)):
            self.refused(400, self.chat.read, None, bad.get("after"), bad.get("last"))

    def test_groups_are_bounded_and_writers_are_slowed(self):
        for n in range(RATE):
            self.chat.post("general", "a", "desktop", "main", f"{n}")
        self.refused(429, self.chat.post, "general", "a", "desktop", "main", "one more")
        # Another origin is not held up by it.
        self.chat.post("general", "a", "machine", "pc", "hello")
        self.chat.recent.clear()
        with self.chat_transaction() as db:
            db.executemany(
                "INSERT INTO chat_messages(grp,time,name,kind,origin,text) VALUES('engine',0,'a','desktop','x',?)",
                [(str(n),) for n in range(KEEP + 50)],
            )
        self.chat.post("engine", "a", "desktop", "main", "newest")
        engine = next(g for g in self.chat.groups() if g["name"] == "engine")
        self.assertEqual(engine["messages"], KEEP)
        self.assertEqual(next(g for g in self.chat.groups() if g["name"] == "general")["messages"], RATE + 1)

    def chat_transaction(self):
        from allmachine.accounts import transaction

        return transaction(self.chat.path)

    def test_switched_off_means_off_for_everyone(self):
        self.sites.general["chat_access"] = "off"
        for kind in ("desktop", "machine", "person"):
            self.refused(403, self.chat.handle, dict(op="groups"), kind, "x")


class Command(unittest.TestCase):
    """allmachine chat, as two agents and a person use it."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        sites = types.SimpleNamespace(general=dict(chat_access="operator"))
        self.chat = Chat(root / "db.sqlite", lambda: ["website"], sites)
        self.state = root / "state"

    def run_as(self, name, origin, *argv, kind="desktop"):
        lines = []
        code = worker.chat_cli(
            [*argv, "--as", name],
            lambda body: self.chat.handle(body, kind, origin),
            self.state,
            lines.append,
            sleep=lambda seconds: None,
        )
        return code, lines

    def test_agents_read_what_is_new_to_them_group_by_group(self):
        self.assertEqual(self.run_as("planner", "main", "read")[1], ["Nothing new."])
        self.run_as("builder", "pc", "post", "website", "the", "build", "is", "green", kind="machine")
        self.run_as("builder", "pc", "post", "general", "anyone here?", kind="machine")
        code, lines = self.run_as("planner", "main", "groups")
        self.assertEqual(lines, ["general (general) · 1 messages · new messages", "website (project) · 1 messages · new messages"])
        # One group read leaves the other one new.
        code, lines = self.run_as("planner", "main", "read", "website")
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"^\[website\] \d{4}-\d\d-\d\d \d\d:\d\d builder \(machine pc\): the build is green$")
        self.assertEqual(self.run_as("planner", "main", "read", "website")[1], ["Nothing new."])
        code, lines = self.run_as("planner", "main", "read")
        self.assertRegex(lines[0], r"^\[general\] .* builder \(machine pc\): anyone here\?$")
        self.assertEqual(self.run_as("planner", "main", "read")[1], ["Nothing new."])
        # Another name on the same desktop has read nothing yet.
        self.assertEqual(len(self.run_as("reviewer", "main", "read")[1]), 2)
        self.assertEqual(len(self.run_as("planner", "main", "read", "--last", "5")[1]), 2)

    def test_waiting_ends_when_someone_else_writes(self):
        self.run_as("planner", "main", "post", "website", "start with the header")
        # Its own message is not what it waits for.
        self.assertEqual(self.run_as("planner", "main", "wait", "--timeout", "1"), (1, ["Nothing new."]))
        self.chat.handle(dict(op="post", group="website", text="header done"), "person", "owner", "owner")
        code, lines = self.run_as("planner", "main", "wait", "website", "--timeout", "1")
        self.assertEqual(code, 0)
        self.assertRegex(lines[0], r"owner \(person owner\): header done$|owner: header done$")
        self.assertEqual(self.run_as("planner", "main", "wait", "--timeout", "1")[0], 1)
        # The same name from another place is someone else.
        self.run_as("planner", "pc", "post", "general", "I am another planner", kind="machine")
        self.assertEqual(self.run_as("planner", "main", "wait", "--timeout", "1")[0], 0)

    def test_groups_are_created_and_errors_are_the_servers_words(self):
        self.assertEqual(self.run_as("planner", "main", "create", "release-plan")[1], ["Created the group release-plan."])
        self.assertEqual(self.run_as("planner", "main", "post", "release-plan", "ship", "friday")[1], ["Posted to release-plan."])
        with self.assertRaises(HTTPException):
            self.run_as("planner", "main", "post", "nowhere", "hello")
        with self.assertRaises(ValueError):
            self.run_as("planner", "main", "post")
        with self.assertRaises(ValueError):
            self.run_as("x" * 41, "main", "groups")
        code, lines = self.run_as("planner", "main", "read", "release-plan", "--json")
        self.assertEqual(json.loads(lines[0])[0]["text"], "ship friday")


class Doors(unittest.TestCase):
    """The three ways in: a browser, a registered computer's key, a cloud desktop's socket."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(
            dict(url=URL, machines={"testpc": dict(name="Test PC", token=KEY)}),
            self.root / "db.sqlite",
            setup_token=ADMIN_TOKEN,
        )
        self.admin = self.enterContext(TestClient(self.app, base_url=URL))
        self.post("setup", dict(**OWNER, token=ADMIN_TOKEN))

    def post(self, path, body, code=200, who=None, headers=ORIGIN):
        response = (who or self.admin).post("/api/" + path, headers=headers, json=body)
        self.assertEqual(response.status_code, code, response.text[:160])
        return response.json() if code == 200 else None

    def machine(self, body, code=200, key=KEY, name="testpc"):
        anyone = self.enterContext(TestClient(self.app, base_url=URL))
        return self.post(
            "chat-machine", dict(body, machine=name), code, anyone,
            {"Authorization": "Bearer " + key},
        )

    def test_people_computers_and_desktops_meet_in_one_chat(self):
        self.post("chat", dict(op="post", group="general", text="who is building?", **{"as": "someone-else"}))
        self.machine(dict(op="post", group="general", text="I am", **{"as": "builder"}))
        chat = self.app.state.queue.chat
        jobs = self.app.state.queue.agents
        jobs.request(self.app.state.queue, dict(action="chat", desktop_id="main", op="post", group="general", text="reviewing", **{"as": "reviewer"}))
        reply = self.admin.get("/api/chat?group=general&after=0").json()
        self.assertEqual(
            [(m["name"], m["kind"], m["origin"], m["mine"]) for m in reply["messages"]],
            [("owner", "person", "owner", True), ("builder", "machine", "testpc", False), ("reviewer", "desktop", "main", False)],
        )
        self.assertEqual(reply["groups"][0]["name"], "general")
        self.assertEqual(self.machine(dict(op="read", after=2))["messages"][0]["text"], "reviewing")
        self.assertEqual(self.admin.get("/api/chat?group=general&last=1").json()["messages"][0]["text"], "reviewing")
        self.assertEqual(len(chat.groups()), 1)

    def test_nobody_gets_in_without_being_known(self):
        anyone = self.enterContext(TestClient(self.app, base_url=URL))
        self.assertEqual(anyone.get("/api/chat").status_code, 401)
        # The dashboard shows its Chat link by this.
        self.assertIs(self.admin.get("/api/state").json()["can_chat"], True)
        self.machine(dict(op="groups"), 403, key="w" * 43)
        self.machine(dict(op="groups"), 403, name="otherpc")
        self.machine(dict(op="groups"), 403, name="../x")
        self.assertEqual(self.admin.get("/api/chat?after=x").status_code, 400)
        self.post("chat", dict(op="read"), 400)
        # A viewer is not let in while the chat is for operators.
        viewer = self.enterContext(TestClient(self.app, base_url=URL))
        cred = dict(name="viewer", password="test-only-credential")
        self.post("manage", dict(cred, op="create", role="viewer"))
        self.post("login", cred, who=viewer)
        self.assertEqual(viewer.get("/api/chat").status_code, 403)
        self.assertIs(viewer.get("/api/state").json()["can_chat"], False)
        self.post("chat", dict(op="post", group="general", text="hello"), 403, viewer)

    def test_the_desktop_command_talks_over_the_desktop_tools_socket(self):
        queue = self.app.state.queue
        path = self.root / "agent.sock"
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (loop.call_soon_threadsafe(loop.stop), thread.join(5)))
        asyncio.run_coroutine_threadsafe(
            agent.listen(queue, path, os.getuid(), os.getgid()), loop
        ).result(5)
        lines = []
        state = self.root / "state"
        os.environ["DESKTOP_ID"] = "design"
        self.addCleanup(os.environ.pop, "DESKTOP_ID", None)
        self.assertEqual(tool.main(["post", "general", "from", "a", "desktop", "--as", "sketcher"], str(path), lines.append, state), 0)
        self.assertEqual(tool.main(["read", "--as", "other"], str(path), lines.append, state), 0)
        self.assertRegex(lines[-1], r"sketcher \(desktop design\): from a desktop$")
        with self.assertRaises(ValueError) as refused:
            tool.main(["post", "nowhere", "x", "--as", "sketcher"], str(path), lines.append, state)
        self.assertIn("No such group", str(refused.exception))


if __name__ == "__main__":
    unittest.main()
