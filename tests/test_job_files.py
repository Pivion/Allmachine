"""Files that go with a command and come back from it, over the server's real routes."""

import asyncio
import base64
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from allmachine import agent, job_files, worker
from allmachine.common import PIECE, job_file_name
from allmachine.server import create_app

URL = "https://work.example.org"
ORIGIN = {"origin": URL}
KEY, OTHER = "a" * 42, "b" * 42
SESSION = "s" * 34
ROOT = Path(__file__).parents[1]
COPY = "import sys,pathlib as p; d=p.Path(sys.argv[1]); (d/'out.bin').write_bytes((d/'in.bin').read_bytes()[::-1]); print(d)"


class Reply(io.BytesIO):
    def __init__(self, reply):
        super().__init__(reply.content)


class JobFilesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "Parent").mkdir()
        self.app = create_app(
            dict(
                url=URL, storage={"local": str(self.root / "Parent")},
                machines={"pc": dict(name="PC", token=KEY), "other": dict(name="Other", token=OTHER)},
            ),
            self.root / "db.sqlite",
            setup_token="bootstrap",
        )  # fmt: skip
        self.q = self.app.state.queue
        self.files = self.q.agents.files
        self.c = self.enterContext(TestClient(self.app, base_url=URL))
        self.c.post(
            "/api/setup", headers=ORIGIN, json=dict(name="owner", password="test-only-password", token="bootstrap")
        ).raise_for_status()
        self.fail_next = 0
        self.asked = []
        test = self

        class Opener:
            def open(self, request, timeout):
                test.asked.append(request.full_url)
                if test.fail_next:
                    test.fail_next -= 1
                    raise OSError("away")
                reply = test.c.post(
                    request.full_url.removeprefix(URL), content=request.data, headers=dict(request.header_items())
                )
                if reply.status_code >= 400:
                    raise HTTPError(request.full_url, reply.status_code, "", {}, io.BytesIO(reply.content))
                return Reply(reply)

        self.enterContext(patch.object(worker, "build_opener", lambda *handlers: Opener()))
        self.enterContext(patch.object(worker.time, "sleep", lambda seconds: None))
        self.config = dict(machine="pc", token=KEY, url=URL, work_session=SESSION, scratch=str(self.root))
        self.offer()

    def offer(self, machine="pc", key=KEY, carries=True, **more):
        return self.q.tick(
            dict(machine=machine, projects={}, mounted=False, work_session=SESSION, carries=carries, **more), "Bearer " + key
        )

    def ask(self, owner="desktops", **body):
        return self.q.agents.request(self.q, body, owner=owner)

    def refused(self, code, **body):
        with self.assertRaises(HTTPException) as caught:
            self.ask(**body)
        self.assertEqual(caught.exception.status_code, code, caught.exception.detail)
        return caught.exception.detail

    def put(self, data, owner="desktops"):
        known = {}
        for at in range(0, len(data) or 1, PIECE):
            piece = base64.b64encode(data[at : at + PIECE]).decode()
            known = dict(file=self.ask(owner, action="put", data=piece, offset=at, **known)["file"])
        return known["file"]

    def get(self, job, name, owner="desktops"):
        data, at = b"", 0
        while at is not None:
            piece = self.ask(owner, action="get", id=job, name=name, offset=at)
            data, at = data + base64.b64decode(piece["data"]), piece["next"]
        return data

    def begin(self, files=None, returns=None, argv=None, owner="desktops"):
        given = self.ask(
            owner, action="run", machine="pc", files=files, returns=returns, argv=argv or [sys.executable, "-c", COPY, "{files}"]
        )
        return self.offer()["job"] if given else None

    def finish(self, job, **more):
        output = deque(maxlen=32)
        done = worker.run_job(self.config, job, output, **more)
        log = b"".join(output).decode()
        self.offer(report=dict(id=job["id"], status="success" if done else "failed", log=log))
        return done, log

    def on_disk(self):
        return sorted(p.name for p in self.files.folder.glob("*"))

    def test_a_file_goes_along_and_another_comes_back(self):
        data = os.urandom(PIECE * 2 + 77)
        job = self.begin({"in.bin": self.put(data)}, ["out.bin"])
        self.assertEqual(job["files"], [dict(name="in.bin", size=len(data))])
        done, log = self.finish(job)
        self.assertTrue(done, log)
        self.assertFalse(Path(log.strip()).exists())
        self.assertEqual(Path(log.strip()).parent, self.root)
        state = self.ask(action="status", id=job["id"])
        self.assertEqual((state["status"], state["files"]), ("success", {"out.bin": len(data)}))
        self.assertEqual(self.get(job["id"], "out.bin"), data[::-1])
        self.assertEqual(len(self.on_disk()), 1)  # What was sent is gone, what came back is not.
        self.assertFalse(any("in.bin" in url or "out.bin" in url for url in self.asked))

    def test_empty_files_and_a_lost_connection(self):
        job = self.begin({"in.bin": self.put(b"")}, ["out.bin"])
        self.assertTrue(self.finish(job)[0])
        self.assertEqual(self.get(job["id"], "out.bin"), b"")
        job = self.begin({"in.bin": self.put(b"abc")}, ["out.bin"])
        self.fail_next = 2
        self.assertTrue(self.finish(job)[0])
        self.assertEqual(self.get(job["id"], "out.bin"), b"cba")
        job = self.begin({"in.bin": self.put(b"abc")}, ["out.bin"])
        self.fail_next = 9
        self.assertFalse(self.finish(job)[0])

    def test_a_command_that_writes_nothing_or_fails(self):
        job = self.begin(None, ["out.bin"], [sys.executable, "-c", "print('hi')"])
        done, log = self.finish(job)
        self.assertTrue(done)
        self.assertIn("wrote no file out.bin", log)
        self.assertNotIn("files", self.ask(action="status", id=job["id"]))
        self.refused(400, action="get", id=job["id"], name="out.bin")
        # A result is worth having although the command failed, such as a report.
        job = self.begin(
            None, ["out.bin"],
            [sys.executable, "-c", "import sys; open(sys.argv[1],'w').write('why'); sys.exit(3)", "{files}/out.bin"],
        )  # fmt: skip
        self.assertFalse(self.finish(job)[0])
        self.assertEqual(self.get(job["id"], "out.bin"), b"why")

    @unittest.skipIf(os.name == "nt", "Links need rights on Windows")
    def test_a_link_is_not_followed(self):
        (self.root / "secret").write_text("private")
        code = "import os,sys; os.symlink(sys.argv[2], sys.argv[1])"
        job = self.begin(None, ["out.bin"], [sys.executable, "-c", code, "{files}/out.bin", str(self.root / "secret")])
        self.assertIn("wrote no file", self.finish(job)[1])

    def test_only_the_computer_that_runs_the_job_reaches_its_files(self):
        job = self.begin({"in.bin": self.put(b"abc")}, ["out.bin"])["id"]
        path = "/api/job-file?machine={}&job={}&file={}&offset=0"
        good = {"authorization": "Bearer " + KEY}
        self.assertEqual(self.c.post(path.format("pc", job, 0), headers=good).content, b"abc")
        self.offer("other", OTHER)
        for url, headers, code in (
            (path.format("pc", job, 0), {}, 403),
            (path.format("pc", job, 0), {"authorization": "Bearer " + OTHER}, 403),
            (path.format("other", job, 0), {"authorization": "Bearer " + OTHER}, 403),
            (path.format("pc", job + 1, 0), good, 403),
            (path.format("pc", job, 1), good, 400),
            (path.format("pc", job, "x"), good, 400),
            (path.format("pc", "9" * 40, 0), good, 400),
            (path.format("pc", job, 1) + "&to=server", good, 400),
        ):
            self.assertEqual(self.c.post(url, headers=headers, content=b"x").status_code, code, url)
        upload = path.format("pc", job, 0) + "&to=server&last=1"
        self.assertEqual(self.c.post(upload, headers=good, content=b"x" * (PIECE + 1)).status_code, 413)
        self.assertEqual(self.c.post(upload, headers=good, content=b"new").status_code, 200)
        self.assertEqual(self.c.post(upload, headers=good, content=b"late").status_code, 200)
        self.assertEqual(self.get(job, "out.bin"), b"new")  # A finished file stays as it is.
        self.q.sites.general["agent_commands"] = False
        self.assertEqual(self.c.post(path.format("pc", job, 0), headers=good).status_code, 403)
        self.q.sites.general["agent_commands"] = True
        self.offer(report=dict(id=job, status="success", log=""))
        self.assertEqual(self.c.post(path.format("pc", job, 0), headers=good).status_code, 403)

    def test_one_owner_does_not_reach_the_files_of_another(self):
        key = self.put(b"mine", "app one")
        run = dict(action="run", machine="pc", argv=["true"])
        self.refused(400, **run, files={"a": key})
        self.refused(400, action="put", file=key, data="")
        job = self.begin({"in.bin": key}, ["out.bin"], owner="app one")
        self.assertTrue(self.finish(job)[0])
        self.refused(400, action="get", id=job["id"], name="out.bin")
        self.assertNotIn("files", self.ask(action="status", id=job["id"]))
        self.assertEqual(self.get(job["id"], "out.bin", "app one"), b"enim")
        self.files.forget("app one")
        self.assertEqual(self.on_disk(), [])

    def test_an_older_client_is_not_given_files(self):
        self.offer(carries=False)
        said = self.refused(409, action="run", machine="pc", argv=["true"], returns=["a"])
        self.assertIn("Update it first", said)
        self.assertIn("id", self.ask(action="run", machine="pc", argv=["true"]))

    def test_names_and_requests_that_are_refused(self):
        for name in ("a.pdf", "Žiema (1).pdf", "x" * 120, "a b", "con1"):
            self.assertTrue(job_file_name(name), name)
        for name in ("", ".", "..", "a/b", "a\\b", "c:x", "a\nb", ".hidden", "a.", "a ", " a", "x" * 121, "NUL", "com1.txt", 5, None, "a*", "ž" * 110):
            self.assertFalse(job_file_name(name), name)
        run = dict(action="run", machine="pc", argv=["true"])
        for bad in (
            dict(files=[1]), dict(files={"../a": self.put(b"x")}), dict(files={"a": "f" * 33}), dict(files={"a": None}),
            dict(returns="a"), dict(returns=["a", "A"]), dict(returns=[f"a{i}" for i in range(17)]), dict(returns=[["a"]]),
        ):  # fmt: skip
            self.refused(400, **run, **bad)
        for bad in (dict(data=5), dict(data="%"), dict(data="", file="x"), dict(data="", file=["x"]), dict(data="YQ==", offset=7), {}):
            self.refused(400, action="put", **bad)
        for bad in (dict(id="x", name="a"), dict(id=None, name=["a"]), dict(id=[1], name="a"), dict(id=1, name="a", offset="0")):
            self.refused(400, action="get", **bad)
        job = self.begin({"in.bin": self.put(b"abc")}, ["out.bin"])
        self.finish(job)
        for at in (-1, 4, "0", True, None):
            self.refused(400, action="get", id=job["id"], name="out.bin", offset=at)

    def test_room_is_limited(self):
        with patch.object(job_files, "EACH", 10):
            key = self.put(b"12345")
            more = base64.b64encode(b"123456").decode()
            self.refused(400, action="put", file=key, data=more)
        with patch.object(job_files, "OWN", 8):
            self.refused(507, action="put", data=more)
            self.assertIn("file", self.ask("app one", action="put", data=more))
        with patch.object(job_files, "SPARE", 1 << 60):
            self.refused(507, action="put", data=more)

    def test_a_piece_sent_twice_is_there_once(self):
        key = self.put(b"abc")
        more = dict(action="put", file=key, data=base64.b64encode(b"def").decode(), offset=3)
        self.assertEqual(self.ask(**more)["size"], 6)
        self.assertEqual(self.ask(**more)["size"], 6)
        self.assertEqual(self.files.path(key).read_bytes(), b"abcdef")
        self.assertEqual(self.files.path(key).stat().st_mode & 0o77, 0)

    def test_files_go_when_nobody_needs_them(self):
        job = self.begin({"in.bin": self.put(b"abc")}, ["out.bin"])
        self.finish(job)
        self.put(b"never used")
        with patch.object(job_files, "KEEP", -1):
            self.offer()
        self.assertEqual((self.on_disk(), self.files.jobs), ([], {}))
        # Stopped before it began, never fetched, lost by the computer.
        for end in ("stop", "expire", "lost"):
            given = self.ask(action="run", machine="pc", argv=["true"], files={"a": self.put(b"x")})
            if end == "stop":
                self.ask(action="stop", id=given["id"])
            elif end == "expire":
                later = time.monotonic() + 31
                with patch.object(agent.time, "monotonic", return_value=later):
                    self.ask(action="list")
            else:
                self.assertIn("job", self.offer())
                self.offer()
            self.assertEqual(self.on_disk(), [], end)
        self.put(b"left behind")
        self.assertEqual(len(self.on_disk()), 1)
        job_files.JobFiles(self.files.folder)
        self.assertEqual(self.on_disk(), [])

    def test_stopping_while_a_file_is_on_its_way(self):
        job = self.begin({"in.bin": self.put(b"abc")}, ["out.bin"])
        stop = threading.Event()
        stop.set()
        done, log = self.finish(job, cancel=stop)
        self.assertFalse(done)
        self.assertIn("Stopped", log)

    def test_a_client_that_did_not_allow_commands_fetches_nothing(self):
        job = self.begin({"in.bin": self.put(b"abc")})
        self.asked.clear()
        self.assertFalse(worker.run_job(dict(self.config, work_session=None), job, deque()))
        self.assertEqual(self.asked, [])

    def test_what_a_computer_brings_back_leaves_room_for_the_desktops(self):
        with patch.object(job_files, "OWN", 1000):
            job = self.begin({}, ["a", "b"])
            files = self.q.agents.files
            files.taken(job["id"], "pc", 0, 0, b"x" * 900, True)
            with self.assertRaises(job_files.Full):
                files.taken(job["id"], "pc", 1, 0, b"x" * 200, True)
            self.assertTrue(self.put(b"y" * 900))
            # Only who asked for it can read it.
            self.assertEqual(files.results(job["id"], "desktops"), {"a": 900})
            self.assertEqual(files.results(job["id"], "app x"), {})

    def test_many_small_results_in_an_hour_are_no_trouble(self):
        for _ in range(80):
            job = self.begin({}, ["out.bin"])
            self.files.taken(job["id"], "pc", 0, 0, b"x", True)
            self.offer(report=dict(id=job["id"], status="success", log=""))

    def test_all_computers_together_leave_room_for_the_desktops(self):
        with patch.object(job_files, "OWN", 1000), patch.object(job_files, "ALL", 2500):
            for number in range(3):
                try:
                    self.files.add("desktops", b"x" * 900, quota=f"computer {number}")
                except job_files.Full:
                    break
            self.assertTrue(self.put(b"y" * 1000))

    def test_empty_files_are_counted_too(self):
        with patch.object(job_files, "FILES", 3):
            for _ in range(3):
                self.ask(action="put", data="")
            self.refused(507, action="put", data="")

    @unittest.skipIf(os.name == "nt", "The desktop tool runs on Linux")
    def test_the_command_in_a_desktop(self):
        """allmachine run --send --bring, over the broker's own socket."""
        path = self.root / "agent.sock"
        with patch.object(sys, "path", [*sys.path]):
            spec = importlib.util.spec_from_file_location("agent_tool", ROOT / "deploy/container/agent.py")
            tool = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(tool)
        tool.refresh_guide = lambda: None  # It would be this computer's own home.
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (loop.call_soon_threadsafe(loop.stop), thread.join(5), loop.close()))
        listener = asyncio.run_coroutine_threadsafe(
            agent.listen(self.q, path, uid=os.getuid(), gid=os.getgid()), loop
        ).result(5)
        self.addCleanup(lambda: loop.call_soon_threadsafe(listener.close))
        connect = tool.socket.socket.connect
        here = self.root / "here"
        here.mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(here)
        data = os.urandom(PIECE + 5)
        (here / "in.bin").write_bytes(data)
        stop = threading.Event()

        def machine():
            while not stop.wait(0.05):
                reply = self.offer()
                if "job" in reply:
                    self.finish(reply["job"])

        def call(*args):
            out = io.StringIO()
            with (
                patch.object(tool.socket.socket, "connect", lambda sock, address: connect(sock, str(path))),
                patch.object(sys, "argv", ["allmachine", *args]), patch("sys.stdout", out), patch("sys.stderr", io.StringIO()),
            ):  # fmt: skip
                tool.main()
            return out.getvalue()

        computer = threading.Thread(target=machine)
        computer.start()
        try:
            with patch.object(tool.time, "sleep", lambda seconds: stop.wait(0.05)):
                command = ["--", sys.executable, "-c", COPY, "{files}"]
                said = json.loads(call("run", "pc", "--send", "in.bin", "--bring", "out.bin=back.bin", *command))
                self.assertEqual(said["status"], "success")
                self.assertEqual((here / "back.bin").read_bytes(), data[::-1])
                call("fetch", str(said["id"]), "out.bin")
                self.assertEqual((here / "out.bin").read_bytes(), data[::-1])
                with self.assertRaises(SystemExit):
                    call("run", "pc", "--bring", "out.bin", *command)  # It exists already.
                with self.assertRaises(SystemExit):
                    call("run", "pc", "--send", "none.bin", *command)
        finally:
            stop.set()
            computer.join(5)
        self.assertEqual([p.name for p in here.glob("*.part")], [])


if __name__ == "__main__":
    unittest.main()
