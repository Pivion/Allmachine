"""What the removed agent chat left behind is deleted, and nothing else is."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from allmachine import client
from allmachine.accounts import Accounts, transaction
from allmachine.agent import AgentJobs
from allmachine.retired import remove_chat
from allmachine.server import create_app
from allmachine.sites import DEFAULTS, Sites

READ, POST = (json.dumps([use, "general"]) for use in ("chat.read", "chat.post"))
MACHINES = json.dumps(["machines.read"])
SECRET = "words that nobody may find again"


class Server(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "jobs.sqlite"
        self.images = self.path.with_name("chat-images")
        Accounts(self.path, setup_token="example-token")

    def used(self):
        """An installation of 0.36.1 where the chat was in use."""
        asks = [dict(use="chat.read", group="general", reason="x"), dict(use="machines.read", reason="x")]
        app = dict(name="Board", permissions=asks, grants={READ: dict(to=""), MACHINES: dict(to="")}, refused=[POST],
                   waiting=dict(version=2, permissions=asks))
        with transaction(self.path) as db:
            for table in ("chat_groups(name TEXT)", "chat_messages(text TEXT)", "chat_images(id TEXT)"):
                db.execute("CREATE TABLE " + table)
            db.executemany("INSERT INTO chat_messages VALUES(?)", [(SECRET,)] * 500)
            db.execute("CREATE TABLE app_log(app TEXT, action TEXT)")
            db.executemany("INSERT INTO app_log VALUES('a',?)", [("chat.post in general",), ("files.read list in chat",)])
            for name, value in dict(
                general=dict(server_name="Mine", chat_enabled=True, chat_access="admin"),
                desktops=dict(main=dict(name="Desk", options=dict(cores=2), responders=[dict(name="claude")])),
                apps=dict(enabled=True, publishers=["main"], items=dict(a=app, b=dict(name="New", waiting=None))),
                network=dict(primary="https://work.example.org"),
            ).items():
                db.execute("INSERT INTO preferences VALUES(?,?)", (name, json.dumps(value)))
        self.images.mkdir()
        (self.images / "one").write_bytes(b"x")

    def stored(self):
        with transaction(self.path) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return tables, {row[0]: json.loads(row[1]) for row in db.execute("SELECT name,value FROM preferences")}

    def test_messages_images_and_settings_are_deleted_and_the_rest_stays(self):
        self.used()
        self.assertIn(SECRET.encode(), self.path.read_bytes())
        remove_chat(self.path)
        tables, kept = self.stored()
        self.assertFalse([name for name in tables if name.startswith("chat")])
        self.assertFalse(self.images.exists())
        # Not even in the parts of the file that are free now.
        self.assertNotIn(SECRET.encode(), self.path.read_bytes())
        self.assertEqual(kept["general"], dict(server_name="Mine"))
        self.assertEqual(kept["desktops"], dict(main=dict(name="Desk", options=dict(cores=2))))
        self.assertEqual(kept["network"], dict(primary="https://work.example.org"))
        machines = [dict(use="machines.read", reason="x")]
        self.assertEqual(kept["apps"], dict(enabled=True, publishers=["main"], items=dict(
            a=dict(name="Board", permissions=machines, grants={MACHINES: dict(to="")}, refused=[],
                   waiting=dict(version=2, permissions=machines)),
            b=dict(name="New", waiting=None),
        )))
        with transaction(self.path) as db:
            self.assertEqual([row["action"] for row in db.execute("SELECT action FROM app_log")], ["files.read list in chat"])
        # The settings can be saved again: they are complete, with nothing unknown.
        self.assertEqual(set(Sites("https://work.example.org", None, self.path).general), set(DEFAULTS))
        remove_chat(self.path)
        self.assertEqual(self.stored(), (tables, kept))

    def test_a_new_installation_has_nothing_to_delete(self):
        before = self.stored()
        remove_chat(self.path)
        self.assertEqual(self.stored(), before)

    def test_the_dashboard_deletes_it_as_it_starts_and_tells_older_clients(self):
        self.used()
        config = dict(url="https://work.example.org", machines={})
        with TestClient(create_app(config, self.path), base_url="https://work.example.org") as c:
            self.assertFalse([name for name in self.stored()[0] if name.startswith("chat")])
            # An older client gives up at a refusal, and shows the reason.
            answer = c.post("/api/chat-machine", json=dict(machine="pc", op="groups"))
            self.assertEqual(answer.status_code, 410)
            self.assertIn("chat was removed", answer.json()["detail"])
            self.assertEqual(c.get("/chat.html").status_code, 404)

    def test_older_desktops_stop_their_responders_and_are_told_why(self):
        agents = AgentJobs.__new__(AgentJobs)
        queue = SimpleNamespace()
        self.assertEqual(agents.request(queue, dict(action="chat", op="responders")), dict(responders=[]))
        with self.assertRaises(HTTPException) as refused:
            agents.request(queue, dict(action="chat", op="post", group="general", text="x"))
        self.assertEqual(refused.exception.status_code, 410)


class Client(unittest.TestCase):
    def test_only_the_chats_own_files_are_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "chat-images").mkdir()
            (folder / "chat-images/a.png").touch()
            for name in ("chat-claude.json", "sessions-claude.json", "sessions-claude.json.new"):
                (folder / name).touch()
            kept = {"machine.json", "preferences.json", "tunnels.json", "control.json"}
            for name in kept:
                (folder / name).touch()
            client.forget_chat(folder)
            self.assertEqual({path.name for path in folder.iterdir()}, kept)
            client.forget_chat(folder / "missing")


if __name__ == "__main__":
    unittest.main()
