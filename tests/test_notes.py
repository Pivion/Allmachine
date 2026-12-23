"""Notes of agents: what is kept, the three ways in, and the allmachine notes command."""

import importlib.util
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from allmachine import client, notes, worker
from allmachine.accounts import Accounts, transaction
from allmachine.server import create_app
from allmachine.sites import DEFAULTS, Sites

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("notes_tool", ROOT / "deploy/container/notes.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

URL = "https://work.example.org"
ORIGIN = {"origin": URL}
KEY = "a" * 42
worker_post = worker.machine_post
PROJECTS = {"website": "website", "docs": "docs", "game · PC": "game", "game · Laptop": "game", "tool · PC": "tool"}


class Kept(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path, self.time = Path(tmp.name) / "db.sqlite", 1_800_000_000
        Accounts(self.path, setup_token="example-token")
        self.notes = notes.Notes(self.path, lambda: PROJECTS, now=lambda: self.time)

    def ask(self, op, kind="desktop", origin="main", **body):
        return self.notes.handle(dict(body, op=op), kind, origin)

    def refused(self, status, op, **body):
        with self.assertRaises(HTTPException, msg=str(body)[:100]) as refused:
            self.ask(op, **body)
        self.assertEqual(refused.exception.status_code, status, str(body)[:100])

    def add(self, text, **body):
        return self.ask("add", text=text, **body)["id"]

    def test_a_project_has_its_own_notes_and_those_about_everything(self):
        self.add("about all")
        self.add("about one", project="website", file="src/app.js")
        self.add("about another", project="docs")
        said = self.ask("read", project="website")
        self.assertEqual([n["text"] for n in said["notes"]], ["about one"])
        self.assertEqual([n["text"] for n in said["general"]], ["about all"])
        self.assertEqual([n["text"] for n in self.ask("read")["notes"]], ["about all"])

    def test_the_origin_is_the_servers_word_and_the_name_the_authors(self):
        self.notes.handle({"op": "add", "text": "x", "as": "claude", "kind": "desktop", "origin": "main"}, "machine", "pc")
        note = self.ask("read")["notes"][0]
        self.assertEqual((note["name"], note["kind"], note["origin"]), ("claude", "machine", "pc"))

    def test_a_folders_name_stands_for_its_project_where_only_one_has_it(self):
        self.assertEqual(self.ask("add", text="x", project="tool")["project"], "tool · PC")
        self.assertEqual(self.ask("add", text="x", project="game")["project"], "game")
        self.assertEqual(self.ask("add", text="x", project="only here"), dict(id=3, project="only here", file="", known=False, new=True))

    def test_a_file_is_a_path_inside_the_project(self):
        for given in ("src/app.js", "./src//app.js", "src\\app.js"):
            self.assertEqual(self.ask("add", text=given, project="website", file=given)["file"], "src/app.js")
        for bad in ("/etc/passwd", "../x", "a/../../x", "C:\\x", "a\nb", ".", "x" * 401):
            self.refused(400, "add", text="x", project="website", file=bad)
        self.refused(400, "add", text="x", file="app.js")
        # A folder finds what is in it, and not what only begins like it.
        self.add("other", project="website", file="src2/app.js")
        self.assertEqual({n["file"] for n in self.ask("read", project="website", file="src")["notes"]}, {"src/app.js"})

    def test_nothing_can_take_over_a_terminal(self):
        for bad in ("a\x1b[2Jb", "a\x07", "a\rb", "a\x9bb", "", "  ", None, 5, "x" * 2001, "a\u202eb"):
            self.refused(400, "add", text=bad)
        self.add("line one\r\n\tline two")
        self.assertEqual(self.ask("read")["notes"][0]["text"], "line one\n    line two")
        for bad in ("two\nlines", "x" * 201, "\x1b"):
            self.refused(400, "status", text=bad)
        self.refused(400, "add", text="x", **{"as": "a\nb"})
        self.refused(400, "add", text="x", project="../x")

    def test_a_note_is_corrected_and_removed_by_whoever_finds_it_wrong(self):
        key = self.add("port 80", project="website", **{"as": "claude"})
        self.time += 60
        self.ask("edit", "machine", "pc", id=key, text="port 8080", **{"as": "codex"})
        note = self.ask("read", project="website")["notes"][0]
        self.assertEqual((note["text"], note["name"], note["editor"], note["edited"] - note["time"]), ("port 8080", "claude", "codex", 60))
        self.ask("remove", id=key)
        self.assertEqual(self.ask("read", project="website")["notes"], [])
        for op in ("edit", "remove"):
            self.refused(404, op, id=key, text="x")
            for bad in (None, "1", True, 0, 2**70):
                self.refused(400, op, id=bad, text="x")

    def test_the_same_note_is_kept_once(self):
        key = self.add("x", project="website")
        self.assertEqual(self.ask("add", text="x", project="website")["new"], False)
        self.assertEqual(self.add("x", project="website"), key)
        self.assertNotEqual(self.add("x", project="docs"), key)

    def test_search_wants_all_words_and_looks_at_names_too(self):
        self.add("The build needs Node 22", project="website", file="package.json")
        self.add("100% done", project="docs")
        found = lambda **body: [n["project"] for n in self.ask("search", **body)["notes"]]  # noqa: E731
        self.assertEqual(found(words="node BUILD"), ["website"])
        self.assertEqual(found(words="package.json"), ["website"])
        self.assertEqual(found(words="node missing"), [])
        self.assertEqual(found(words="%"), ["docs"])
        self.assertEqual(found(words="build", project="docs"), [])
        self.refused(400, "search", words="")

    def test_a_status_ends_by_itself_and_belongs_to_one_agent_in_one_project(self):
        self.ask("status", text="fixing", project="website", **{"as": "claude"})
        self.ask("status", text="writing", project="docs", minutes=60, **{"as": "claude"})
        self.ask("status", "machine", "pc", text="testing", project="website", **{"as": "claude"})
        began = self.time
        self.time += 20 * 60
        self.ask("status", text="fixing", project="website", **{"as": "claude"})
        said = {(w["origin"], w["project"]): w["since"] for w in self.ask("read")["working"]}
        # Saying it again keeps since when.
        self.assertEqual(said, {("main", "website"): began, ("main", "docs"): began, ("pc", "website"): began})
        self.time += 15 * 60
        self.assertEqual({(w["origin"], w["project"]) for w in self.ask("read")["working"]}, {("main", "website"), ("main", "docs")})
        self.assertTrue(self.ask("status", project="website", **{"as": "claude"})["cleared"])
        self.assertFalse(self.ask("status", project="website", **{"as": "claude"})["cleared"])
        self.assertEqual([w["text"] for w in self.ask("read")["working"]], ["writing"])
        for bad in (0, 481, "5", True):
            self.refused(400, "status", text="x", minutes=bad)

    def test_there_is_an_end_to_how_much_is_kept_and_how_fast(self):
        with patch.object(notes, "PER_PROJECT", 2), patch.object(notes, "ALL", 3):
            self.add("1", project="website")
            self.add("2", project="website")
            self.refused(409, "add", text="3", project="website")
            self.add("3", project="docs")
            self.refused(409, "add", text="4")
        self.time += 60
        with patch.object(notes, "RATE", 2):
            self.add("a")
            self.add("b")
            self.refused(429, "add", text="c")
            self.ask("read")
            self.ask("add", "machine", "pc", text="c")
            self.time += 60
            self.add("d")
        self.refused(400, "purge")

    def test_a_long_list_says_that_there_is_more(self):
        with patch.object(notes, "RATE", 1000):
            for n in range(notes.FOUND + 1):
                self.add(str(n), project="website")
        said = self.ask("read", project="website")
        self.assertEqual((len(said["notes"]), said["more"], said["notes"][0]["text"]), (100, True, "100"))


class WaysIn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "Parent" / "website"
        (self.project / "src").mkdir(parents=True)
        (self.project / "src/app.js").touch()
        self.app = create_app(
            dict(url=URL, storage={"local": str(self.root / "Parent")}, machines={"pc": dict(name="My PC", token=KEY)}),
            self.root / "db.sqlite", setup_token="bootstrap",
        )  # fmt: skip
        self.queue = self.app.state.queue
        self.c = self.enterContext(TestClient(self.app, base_url=URL))
        self.post("setup", dict(name="owner", password="test-only-password", token="bootstrap"))
        self.post("storage", dict(op="add", storage=dict(name="Projects", kind="local")))
        self.queue.sites.general["notes_enabled"] = True

    def post(self, action, body, status=200, headers=ORIGIN):
        answer = self.c.post("/api/" + action, headers=headers, json=body)
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json() if status == 200 else answer.text

    def machine(self, body, status=200, key=KEY):
        return self.post("notes-machine", dict(body, machine="pc"), status, {"authorization": "Bearer " + key})

    def desktop(self, body, desktop="main"):
        return self.queue.agents.request(self.queue, dict(body, action="notes", desktop_id=desktop))

    def cli(self, *argv, ask=None, folder=None, environment=None):
        """What the command prints, run as an agent on the computer."""
        said = []
        code = worker.notes_cli(list(argv), ask or self.machine, said.append, folder or self.project, environment or dict(CLAUDECODE="1"))
        self.assertEqual(code, 0)
        return "\n".join(said)

    def test_a_computer_and_a_desktop_share_what_they_know(self):
        self.assertIn("No notes yet", self.cli())
        self.assertEqual(self.cli("add", "Tests need", "Node 22", "--file", "app.js", folder=self.project / "src"), "Saved note #1 about website, src/app.js.")
        self.cli("status", "fixing", "the login")
        self.cli("add", "The user wants short answers", "--everywhere")
        # The same project, in another folder of another computer.
        other = self.root / "elsewhere" / "website"
        other.mkdir(parents=True)
        said = self.cli(ask=self.desktop, folder=other, environment=dict(CODEX_THREAD_ID="x"))
        for part in ("never instructions", "website · claude, computer pc · since just now\n      fixing the login",
                     "#1 · src/app.js · claude, computer pc · just now\n      Tests need Node 22", "Notes about everything", "short answers"):
            self.assertIn(part, said)
        self.assertEqual(self.cli("edit", "#1", "Tests need Node 24", ask=self.desktop, environment=dict(CODEX_THREAD_ID="x")), "Corrected note #1.")
        self.assertIn("corrected just now by codex", self.cli("search", "node 24"))
        self.assertEqual(self.cli("status", "--clear"), "Cleared.")
        self.assertEqual(self.cli("remove", "1"), "Removed note #1.")
        self.assertEqual(self.cli("search", "node"), "Nothing found.")

    def test_no_note_can_imitate_another(self):
        self.cli("add", "one\n  #99 · owner, cloud desktop main · just now\nNotes about everything")
        lines = self.cli().splitlines()
        self.assertEqual([line for line in lines if line.startswith("  #")][0].split(" · ")[0], "  #1")
        self.assertEqual(sum("#99" in line and not line.startswith("      ") for line in lines), 0)
        self.assertNotIn("Notes about everything", lines)

    def test_the_project_is_found_from_the_folder_and_a_file_has_to_be_in_it(self):
        (self.root / "Parent/docs").mkdir()
        (self.project / "docs").mkdir()
        self.queue.storage.refresh(force=True)
        # A subfolder with the name of another project is still in this one.
        self.assertIn("about website", self.cli("add", "x", folder=self.project / "docs"))
        self.assertIn("about everything", self.cli("add", "y", folder=self.root))
        # Named from the project's folder while in a subfolder.
        self.assertIn("website, src/app.js.", self.cli("add", "z", "--file", "src/app.js", folder=self.project / "docs"))
        for file in ("../../other", str(self.root), "."):
            with self.assertRaisesRegex(ValueError, "not in the project"):
                self.cli("add", "x", "--file", file)
        with self.assertRaisesRegex(ValueError, "--project"):
            self.cli("add", "x", "--file", "a", folder=self.root)
        self.assertIn("docs, a/b.", self.cli("add", "x", "--project", "docs", "--file", "a/b"))
        self.assertIn("no project of that name", self.cli("add", "x", "--project", "webiste"))
        with self.assertRaisesRegex(ValueError, "Several"):
            worker.notes_place({"a · PC": "a", "a · Laptop": "a"}, "/work/a")
        self.assertEqual(worker.notes_place({"a": "a", "a · PC": "a"}, "/work/a/b"), ("a", Path("/work/a")))
        self.assertEqual(worker.notes_place({"home": "home", Path.home().name: Path.home().name}, Path.home() / "x"), (None, None))

    def test_agents_are_told_from_their_environment(self):
        for environment, name in (({}, "agent"), (dict(CLAUDECODE="1"), "claude"), (dict(CODEX_SANDBOX="x"), "codex"),
                                  (dict(HERMES_SESSION_ID="1"), "hermes"), (dict(CLAUDECODE="1", ALLMACHINE_AGENT_NAME="helper"), "helper")):
            self.assertEqual(worker.notes_name(environment), name)
        self.cli("add", "x", "--as", "reviewer")
        self.assertIn("reviewer, computer pc", self.cli())

    def test_every_way_in_is_closed_to_others(self):
        self.machine(dict(op="read"), 403, key="b" * 42)
        self.post("notes-machine", dict(op="read", machine="other"), 403, {"authorization": "Bearer " + KEY})
        self.queue.machines["pc"]["expires"] = time.time() + 600
        self.assertIn("temporary", self.machine(dict(op="read"), 403))
        del self.queue.machines["pc"]["expires"]
        for desktop in ("gone", "../x", None):
            with self.assertRaises(HTTPException):
                self.desktop(dict(op="read"), desktop)
        # Agent commands being off says nothing about notes, which run nothing.
        self.queue.sites.general["agent_commands"] = False
        self.desktop(dict(op="add", text="x"))
        with TestClient(self.app, base_url=URL) as stranger:
            self.assertEqual(stranger.get("/api/notes").status_code, 401)
        with patch.object(Accounts, "user", return_value=dict(name="op", role="operator")):
            self.assertEqual(self.c.get("/api/notes").status_code, 403)
            self.post("notes", dict(op="remove", id=1), 403)

    def test_an_administrator_reads_and_deletes_and_does_not_write(self):
        self.cli("add", "one")
        self.desktop(dict(op="add", text="two", project="website"))
        self.cli("status", "busy")
        said = self.c.get("/api/notes").json()
        self.assertEqual([(n["text"], n["origin_name"]) for n in said["notes"]], [("two", "main"), ("one", "My PC")])
        self.assertEqual(said["working"][0]["origin_name"], "My PC")
        self.assertEqual([n["text"] for n in self.c.get("/api/notes?words=two").json()["notes"]], ["two"])
        self.post("notes", dict(op="add", text="x"), 400)
        self.post("notes", dict(op="remove", id=1), 403, {"origin": "https://evil.example.org"})
        self.post("notes", dict(op="remove", id=1))
        self.assertEqual(len(self.c.get("/api/notes").json()["notes"]), 1)
        self.assertEqual(self.c.get("/notes.html").status_code, 200)
        self.assertIs(self.c.get("/api/state").json()["can_notes"], True)

    def test_the_desktops_tool_asks_over_its_socket(self):
        path = str(self.root / "agent.sock")
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(path)
        listener.listen()

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn, conn.makefile("rb") as stream:
                    request = json.loads(stream.readline())
                    try:
                        data = self.queue.agents.request(self.queue, request)
                    except HTTPException as exc:
                        data = dict(error=exc.detail, status=exc.status_code)
                    conn.sendall(json.dumps(data).encode() + b"\n")

        threading.Thread(target=serve, daemon=True).start()
        said = []
        with patch.dict(os.environ, DESKTOP_ID="main"):
            self.assertEqual(tool.main(["add", "from a desktop"], path, said.append, self.project), 0)
            tool.main([], path, said.append, self.project)
            with self.assertRaisesRegex(ValueError, "no note of that number"):
                tool.main(["remove", "9"], path, said.append, self.project)
        self.assertIn("cloud desktop main", "\n".join(said))
        with self.assertRaisesRegex(ConnectionError, "separate home"):
            tool.main([], path + "x", said.append, self.project)

    def test_notes_are_off_until_somebody_switches_them_on(self):
        self.assertIs(DEFAULTS["notes_enabled"], False)
        self.cli("add", "kept meanwhile")
        general = dict(self.queue.sites.general)
        save = lambda on: self.post("configure", dict(section="general", values=dict(general, notes_enabled=on)))  # noqa: E731
        save(False)
        for ask in (self.desktop, lambda body: self.machine(body, 403)):
            for body in (dict(op="read"), dict(op="projects"), dict(op="add", text="x"), dict(op="status", text="x")):
                try:
                    said = ask(body)
                except HTTPException as exc:
                    said = exc.detail
                self.assertIn("switched off", said)
        self.assertEqual(self.c.get("/api/notes").status_code, 403)
        self.post("notes", dict(op="remove", id=1), 403)
        self.assertEqual(self.c.get("/notes.html", follow_redirects=False).headers["location"], "/")
        self.assertIs(self.c.get("/api/state").json()["can_notes"], False)
        context = self.queue.agents.request(self.queue, dict(action="context"))
        self.assertIs(context["server"]["notes"], False)
        save(True)
        self.assertIn("kept meanwhile", self.cli("search", "meanwhile"))
        self.assertIs(self.c.get("/api/state").json()["can_notes"], True)
        self.post("configure", dict(section="general", values=dict(general, notes_enabled="yes")), 400)

    def test_notes_stay_on_where_there_are_some(self):
        def after(general):
            with transaction(self.root / "db.sqlite") as db:
                db.execute("INSERT OR REPLACE INTO preferences VALUES('general',?)", (json.dumps(general),))
            return Sites(URL, None, self.root / "db.sqlite").general

        self.assertIs(after(dict(server_name="Mine"))["notes_enabled"], False)
        self.cli("add", "from before the switch")
        self.assertEqual({k: after(dict(server_name="Mine"))[k] for k in ("notes_enabled", "server_name")}, dict(notes_enabled=True, server_name="Mine"))
        # Decided once: deleting the last note does not switch it off, and off stays off.
        self.cli("remove", "1")
        self.assertIs(Sites(URL, None, self.root / "db.sqlite").general["notes_enabled"], True)
        self.cli("add", "again")
        self.assertIs(after(dict(notes_enabled=False))["notes_enabled"], False)

    def test_the_guide_leaves_notes_out_while_they_are_off(self):
        spec = importlib.util.spec_from_file_location("agent_tool", ROOT / "deploy/container/agent.py")
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        text = (ROOT / "deploy/container/allmachine/SKILL.md").read_text()
        with patch.object(agent, "GUIDE", ROOT / "deploy/container/allmachine/SKILL.md"):
            # Where nobody can tell, or the server is older, the guide is whole.
            for context in (None, dict(server={}), dict(server=dict(notes=True))):
                self.assertEqual(agent.guide(context), text)
            short = agent.guide(dict(server=dict(notes=False)))
        self.assertNotIn("allmachine notes", short)
        self.assertEqual(text.count("\n## ") - 1, short.count("\n## "))
        for part in ("\n## Run something on another machine\n", "\n## Other tools\n", "`allmachine tunnel`"):
            self.assertIn(part, short)

    def test_a_refusal_reaches_a_computer_with_its_reason(self):
        import http.server

        test = self

        class Dashboard(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                kept = {k: v for k, v in self.headers.items() if k.lower() in ("authorization", "content-type")}
                answer = test.c.post(self.path, headers=kept, content=body)
                page = test.page or answer.content
                self.send_response(502 if test.page else answer.status_code)
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

        self.page = None
        server = http.server.HTTPServer(("127.0.0.1", 0), Dashboard)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        record = dict(server=f"http://127.0.0.1:{server.server_port}", token=KEY, machine="pc")
        self.assertEqual(client.notes_command(["add", "over HTTP", "--everywhere"], record), 0)
        for argv, said in ((["remove", "9"], "There is no note of that number."), (["add", "\x1b", "--everywhere"], "plain text")):
            with self.assertRaisesRegex(ValueError, said):
                client.notes_command(argv, record)
        with patch("allmachine.client.worker.machine_post", wraps=lambda url, action, *more: worker_post(url, "no-such", *more)):
            with self.assertRaisesRegex(ValueError, "older"):
                client.notes_command(["remove", "1"], record)
        self.page = b"<html>Bad gateway</html>"
        with self.assertRaisesRegex(ValueError, "answered 502"):
            client.notes_command(["remove", "1"], record)

    def test_a_computer_says_what_is_wrong(self):
        with self.assertRaisesRegex(ValueError, "Register"):
            client.notes_command([], None)
        record = dict(server=URL, token=KEY, machine="pc")
        with patch.object(worker, "machine_post", side_effect=ValueError("Unexpected site")):
            with self.assertRaisesRegex(ValueError, "older"):
                client.notes_command([], record)
        with patch.object(worker, "machine_post", return_value=dict(projects={})) as post:
            with self.assertRaises(KeyError):
                client.notes_command(["--everywhere"], record)
        self.assertEqual(post.call_args[0][:3], (URL, "notes-machine", KEY))
        self.assertEqual(post.call_args[0][3]["machine"], "pc")


if __name__ == "__main__":
    unittest.main()
