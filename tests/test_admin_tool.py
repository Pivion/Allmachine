"""`allmachine admin` in a cloud desktop: settings of computers and of the server."""

import contextlib
import importlib.util
import io
import json
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from allmachine import control
from allmachine.worker import tunnel_config
from tests import test_desktops

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("admin_tool", ROOT / "deploy/container/admin.py")
admin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admin)

DESIRED = dict(worker=True, metrics=True, commands=False, terminal=False, desktop=False, autostart=True, timeout=0)
# Dashboard actions that are no setting a desktop could change, and why.
ELSEWHERE = {
    "install-link": "brings a new computer in: a person runs it there",
    "home-order": "how one account's own home page looks",
    "notes": "agents have `allmachine notes`",
    "client-app-action": "the client's; desktops have `allmachine apis`",
    "admin-input": "belongs to the viewer that is open in the same browser",
}  # fmt: skip


class Server:
    """The few answers of the dashboard that the command reads."""

    def __init__(self):
        self.sent = []
        self.device = dict(desired=dict(DESIRED), folder_service=True, grants=dict(remote_config=True))
        self.tunnels = dict(
            name="laptop", known=True, remote=True, enabled=True, offered="none",
            publish=[dict(port=22, public=2222, proto="tcp", name="ssh")],
            use=[dict(machine="box", public=8100, proto="tcp", local=8100, state="waiting", error="Not published right now.")],
        )  # fmt: skip
        self.general = dict(server_name="Home", session_hours=12, notes_enabled=False, tunnel_access="admin")

    def ask(self, request):
        action = request["action"]
        if request["method"] == "POST":
            self.sent.append((action, request["body"]))
            return 200, request["body"].get("values", {})
        if action == "state":
            return 200, dict(machines=[
                dict(id="vm", name="Server"), dict(id="laptop", name="XPS", online=True), dict(id="box", name="laptop"),
            ])  # fmt: skip
        return 200, dict(
            installations=dict(laptop=self.device),
            tunnels=dict(machines=[self.tunnels] if self.tunnels else []),
            configuration=dict(general=dict(self.general)),
        )


class Command(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        for mocked in (patch.object(admin, "ask", self.server.ask), contextlib.redirect_stderr(io.StringIO())):
            mocked.__enter__()
            self.addCleanup(mocked.__exit__, None, None, None)

    def run_it(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            admin.main(list(argv))
        return json.loads(out.getvalue())

    def refused(self, *argv):
        with self.assertRaises(SystemExit) as stopped:
            self.run_it(*argv)
        self.assertEqual(self.server.sent, [], argv)
        return str(stopped.exception)

    def test_the_history_of_deployments(self):
        past = [
            dict(started=1000, finished=1095, state="rolled back", at="Building the image", version="0.50.0",
                 commit="a" * 40, change="A list", by="Agent desktop", backup="backups/before-deploy-aaaaaaaa.x"),
            dict(started=900, state="unknown", commit="bbbbbbbb"),
        ]  # fmt: skip
        asked = []

        def ask(request):
            asked.append(request)
            return 200, past

        def shown(*argv):
            with patch.object(admin, "ask", ask), contextlib.redirect_stdout(io.StringIO()) as out:
                admin.main(["deploy", *argv])
            return out.getvalue()

        text = shown("--history")
        self.assertEqual(asked, [dict(op="deploy-history")])
        for word in ("0.50.0", "aaaaaaa", "A list", "Agent desktop", "Rolled back", "1 min 35 s",
                     "Building the image", "backups/before-deploy-aaaaaaaa.x", "bbbbbbb", "Not recorded"):  # fmt: skip
            self.assertIn(word, text)
        self.assertNotIn("bbbbbbb", shown("--history", "1"))
        past.clear()
        self.assertIn("No deployment", shown("--history"))

    def test_the_command_of_a_commit_for_running_desktops(self):
        sent, state = [], dict(version="0.51.0", about=None)
        status = [dict(state="running", commit="c" * 40), dict(state="succeeded", commit="c" * 40, step="Published")]

        def ask(request):
            sent.append(request)
            return 200, status.pop(0) if request["op"] == "deploy-status" else state if request["op"] == "tools" else {}

        def said(*argv):
            with patch.object(admin, "ask", ask), patch.object(admin.time, "sleep"), contextlib.redirect_stdout(io.StringIO()) as out:
                admin.main(["update-tools", *argv])
            return out.getvalue()

        self.assertIn("the server, version 0.51.0", said())
        state["about"] = dict(commit="c" * 40, time=0, by="Dev", change="A better command")
        text = said("c" * 40)
        self.assertEqual(sent[1], dict(op="deploy", commit="c" * 40, tools=True))
        self.assertIn("commit cccccccccccc", text)
        self.assertIn("A better command", text)
        said("--server")
        self.assertEqual(sent[-1], dict(op="tools", server=True))
        status[:] = [dict(state="failed", commit="c" * 40, step="Stopped")]
        with self.assertRaisesRegex(SystemExit, "Not published: Stopped"):
            said("c" * 40)

    def test_the_message_for_all_agents(self):
        sent, state = [], dict(agents=dict(message=None, agents=[]))

        def ask(request):
            if request["method"] == "GET":
                return 200, state
            sent.append((request["action"], request["body"]))
            return 200, dict(cleared=True)

        def said(*argv):
            with patch.object(admin, "ask", ask), contextlib.redirect_stdout(io.StringIO()) as out:
                admin.main(["message", *argv])
            return out.getvalue()

        self.assertIn("no message", said())
        said("Save everything", "--minutes", "30")
        said("--clear")
        self.assertEqual(sent, [("agents", dict(op="message", text="Save everything", minutes=30)), ("agents", dict(op="clear"))])
        agent = dict(name="claude", origin_name="Agent desktop", project="Game")
        state["agents"] = dict(message=dict(text="Save everything", author="Ana", until=0), agents=[dict(agent, told=True), dict(agent, name="codex", told=False)])
        self.assertRegex(said(), r"(?s)Save everything.*from Ana.*seen +claude · Agent desktop · Game.*NOT SEEN +codex")
        with self.assertRaises(SystemExit):
            said("x", "--clear")

    def test_showing_changes_nothing(self):
        for name in ("laptop", "XPS"):  # An ID goes before another computer's name.
            shown = self.run_it("machine", name)
            self.assertEqual((shown["id"], shown["settings"]["tunnels"], shown["settings"]["folders"]), ("laptop", True, True))
            self.assertEqual(shown["tunnels"]["use"][0]["state"], "waiting")
        self.assertEqual(self.run_it("settings")["session_hours"], 12)
        self.assertEqual(self.server.sent, [])

    def test_only_what_is_named_changes(self):
        self.run_it("machine", "laptop", "commands=on", "timeout=600")
        self.assertEqual(
            self.server.sent,
            [("device-config", dict(machine="laptop", op="configure", settings=dict(DESIRED, commands=True, timeout=600)))],
        )
        self.server.sent.clear()
        self.run_it("machine", "laptop", "folders=off")
        self.assertEqual(self.server.sent[0][1]["folders"], False)
        self.assertEqual(self.server.sent[0][1]["settings"], DESIRED)
        self.server.sent.clear()
        self.run_it("settings", "session_hours=24", "notes_enabled=on")
        self.assertEqual(
            self.server.sent,
            [("configure", dict(section="general", values=dict(self.server.general, session_hours=24, notes_enabled=True)))],
        )

    def test_ports_are_added_and_taken_back_beside_the_others(self):
        self.run_it(
            "machine", "laptop", "--publish", "8080:18080=web", "--publish", "53/udp",
            "--use", "ws:47998/udp", "--use", "box:8100:9100",
        )  # fmt: skip
        ((action, body),) = self.server.sent
        self.assertEqual((action, body["machine"]), ("tunnel-config", "laptop"))
        saved = tunnel_config(body["settings"])  # What the server and the computer accept.
        self.assertTrue(saved["enabled"])
        self.assertEqual(
            [(p["port"], p["public"], p["proto"], p["name"]) for p in saved["publish"]],
            [(22, 2222, "tcp", "ssh"), (8080, 18080, "tcp", "web"), (53, 53, "udp", "")],
        )
        self.assertEqual(
            [(u["machine"], u["public"], u["proto"], u["local"]) for u in saved["use"]],
            [("ws", 47998, "udp", 47998), ("box", 8100, "tcp", 9100)],
        )
        self.server.sent.clear()
        self.run_it("machine", "laptop", "tunnels=off", "--unpublish", "2222", "--unuse", "box:8100")
        self.assertEqual(self.server.sent[0][1]["settings"], dict(enabled=False, publish=[], use=[]))

    def test_a_mistake_is_refused_before_anything_is_sent(self):
        for argv in (
            ("machine", "nobody", "commands=on"),
            ("machine", "laptop", "worker=off"),
            ("machine", "laptop", "commands=yes"),
            ("machine", "laptop", "commands"),
            ("machine", "laptop", "timeout=-1"),
            ("machine", "laptop", "commands=on", "--publish", "0"),
            ("machine", "laptop", "commands=on", "--publish", "80/icmp"),
            ("machine", "laptop", "commands=on", "--use", "8100"),
            ("machine", "laptop", "--unuse", "box:9999"),
            ("machine", "laptop", "--unpublish", "2222/udp"),
            ("settings", "nonsense=1"),
            ("settings", "session_hours=long"),
        ):
            self.assertTrue(self.refused(*argv), argv)

    def test_a_computer_that_does_not_allow_it_is_left_alone(self):
        self.server.tunnels = None
        self.assertIn("online", self.refused("machine", "laptop", "commands=on", "tunnels=on"))
        self.server.device["grants"] = dict(remote_config=False)
        self.assertIn("does not allow", self.refused("machine", "laptop", "commands=on"))


class Reach(unittest.TestCase):
    def test_every_setting_of_the_dashboard_can_be_reached(self):
        """A setting added to the dashboard later has to be added to control.py too."""
        code = (ROOT / "allmachine/server.py").read_text()
        code = code[code.index('if action == "install-link"') : code.index("async def asset(request)")]
        found = set(re.findall(r'action == "([a-z-]+)"', code))
        for names in re.findall(r"action in \(([^)]*)\)", code):
            found |= set(re.findall(r'"([a-z-]+)"', names))
        found = {a for a in found if "launcher" not in a and a not in ("logout", "share-ticket", "publish-folder", "folder-sync")}
        self.assertIn("tunnel-config", found)
        reached = {action for method, action in control.allowed("development") if method == "POST"}
        self.assertEqual(found - reached, set(ELSEWHERE))


class Tunnels(test_desktops.DesktopIntegration):
    def test_a_desktop_that_manages_machines_changes_their_tunnels(self):
        made = self.post("desktops", dict(op="create", name="QA", access="admin", options=test_desktops.OPTIONS))
        key = made.json()["id"]
        body = dict(machine="laptop", settings=dict(enabled=True))
        asked = dict(method="POST", action="tunnel-config", body=body)
        with patch.object(self.app.state.tunnels, "configure", AsyncMock(return_value=dict(machines=[]))) as configure:
            for level in ("read", "desktops"):
                self.give(key, level)
                self.assertEqual(self.control(key, **asked)["status"], 403)
            configure.assert_not_awaited()
            self.give(key, "machines")
            self.assertEqual(self.control(key, **asked)["status"], 200)
            configure.assert_awaited_once_with("laptop", dict(enabled=True))
        # The real thing: the computer is not connected.
        self.assertEqual(self.control(key, **asked)["status"], 409)
        closed = self.control(key, method="POST", action="tunnel-close", body=dict(id="none"))
        self.assertEqual((closed["status"], closed["data"]), (200, dict(closed=False)))
        self.assertIn("tunnel-config laptop", [e["action"] for e in self.app.state.control.recent()])


for name in dir(test_desktops.DesktopIntegration):
    if name.startswith("test_"):
        setattr(Tunnels, name, None)  # Its set-up is used here, not its tests.
