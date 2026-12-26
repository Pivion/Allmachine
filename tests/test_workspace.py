import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from allmachine.accounts import transaction
from allmachine.common import projects, web_url
from allmachine.server import create_app
from allmachine.worker import run_job

URL = "https://work.example.com"
KEY = "D" * 40
TOKEN = "W" * 40
OTHER = "S" * 40
JOB = dict(machine="pc", project="Example", task="Build")
SESSION = "s" * 32
OFFER = dict(
    machine="pc", projects={"Example": ["Build"]}, mounted=True, work_session=SESSION
)


class PortalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "jobs.sqlite"
        self.cfg = dict(
            url=URL,
            machines={
                "pc": dict(name="Desktop", token=TOKEN),
                "vm": dict(name="Server", token=OTHER),
            },
        )
        self.client = TestClient(
            create_app(self.cfg, self.db, setup_token=KEY), base_url=URL
        )
        self.addCleanup(self.client.close)

    def send(self, route, data):
        return self.client.post("/api/" + route, json=data, headers={"origin": URL})

    def tick(self, token=TOKEN, **updates):
        return self.client.post(
            "/api/worker",
            json={**OFFER, **updates},
            headers={"Authorization": "Bearer " + token},
        )

    def state(self):
        return self.client.get("/api/state").json()

    def login(self):
        self.assertEqual(
            self.send(
                "setup", {"token": KEY, "name": "owner", "password": KEY}
            ).status_code,
            200,
        )

    def test_deployment_notice_is_only_for_authenticated_workers(self):
        with patch("allmachine.server.BUS", self.db.parent):
            self.assertNotIn("deploying", self.tick().json())
            marker = self.db.parent / "deploying"
            marker.mkdir()
            self.assertTrue(self.tick(parallel=True).json()["deploying"])
            self.assertNotIn("deploying", self.tick(token=OTHER).text)
            marker.rmdir()
            self.assertNotIn("deploying", self.tick().json())

    def test_auth(self):
        self.assertEqual(self.client.get("/api/state").status_code, 401)
        self.assertEqual(self.send("jobs", JOB).status_code, 401)
        self.assertEqual(
            self.send("login", {"name": "owner", "password": TOKEN}).status_code, 403
        )
        self.assertEqual(self.tick(KEY).status_code, 401)
        self.assertEqual(self.tick(OTHER).status_code, 401)
        self.login()
        self.assertEqual(self.client.post("/api/jobs", json=JOB).status_code, 403)
        self.assertNotIn(TOKEN, str(self.state()))
        self.send("logout", {})
        self.assertEqual(self.client.get("/api/state").status_code, 401)

    def enqueue(self, machine="pc", project="Example"):
        queue = self.client.app.state.queue
        return queue.agents.request(
            queue, dict(action="run", machine=machine, project=project, argv=["true"])
        )

    def test_legacy_offers_do_not_expose_or_run_commands(self):
        self.login()
        self.tick(work_session=None)
        self.assertEqual(self.send("jobs", JOB).status_code, 404)
        self.assertEqual(self.state()["jobs"], [])
        self.assertEqual(self.state()["machines"][0]["projects"], {"Example": []})
        with self.assertRaises(HTTPException):
            self.enqueue()
        with transaction(self.db) as db:
            for status in ("queued", "running", "success"):
                db.execute(
                    "INSERT INTO jobs(machine,project,task,status) VALUES ('pc','Example','Build',?)",
                    (status,),
                )
        queue = create_app(self.cfg, self.db).state.queue
        self.assertEqual(queue.tick(OFFER, "Bearer " + TOKEN), {})
        self.assertEqual(
            [j["status"] for j in queue.snapshot()["jobs"]],
            ["success", "interrupted", "interrupted"],
        )

    def test_offline_missing_mount_and_path(self):
        self.login()
        for mounted in (None, False, True):
            if mounted is not None:
                self.tick(mounted=mounted)
            with self.assertRaises(HTTPException) as error:
                self.enqueue(project="../dir" if mounted else "Example")
            self.assertEqual(error.exception.status_code, 400 if mounted else 409)

    def test_job_lifecycle(self):
        self.login()
        self.tick()
        job_id = self.enqueue()["id"]
        self.assertEqual(self.tick().json()["job"]["id"], job_id)
        report = dict(id=job_id, log="done", status="success")
        self.tick(OTHER, machine="vm", report=report)
        self.assertEqual(self.state()["jobs"][0]["status"], "running")
        self.tick(report=report)
        self.tick(report=report)
        self.assertEqual(self.tick().json(), {})
        self.assertEqual(self.state()["jobs"][0]["log"], "done")
        with TestClient(create_app(self.cfg, self.db), base_url=URL) as new:
            new.post(
                "/api/login",
                json={"name": "owner", "password": KEY},
                headers={"origin": URL},
            )
            data = new.get("/api/state").json()
            self.assertEqual(data["jobs"][0]["status"], "success")
            self.assertFalse(data["machines"][0]["online"])

    def test_queue_keeps_older_clients_to_one_job_and_handles_interruption(self):
        self.login()
        self.tick()
        self.tick(OTHER, machine="vm")

        def submit(machine):
            try:
                self.enqueue(machine)
                return "queued"
            except HTTPException as error:
                return error.status_code

        # Two computers may work in one project. One whose client cannot run
        # two jobs gets one, also when both are asked for at the same moment.
        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(submit, ["vm", "pc", "vm", "pc"]))
        self.assertCountEqual(codes, ["queued", "queued", 409, 409])
        for m, t in (("vm", OTHER), ("pc", TOKEN)):
            self.tick(t, machine=m)
            self.assertEqual(self.tick(t, machine=m).json(), {})
        self.assertEqual({job["status"] for job in self.state()["jobs"]}, {"interrupted"})

    def test_mount_loss_after_queueing(self):
        self.login()
        self.tick()
        self.enqueue()
        self.assertEqual(self.tick(mounted=False).json(), {})
        self.assertEqual(self.state()["jobs"][0]["status"], "unavailable")


class LinuxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Example").mkdir()
        (self.root / "Other").symlink_to(self.root / "Example")
        self.cfg = dict(
            root=tmp.name,
            source="nas:/mnt/pool/projects",
            tasks={
                "Example": {"Build": [sys.executable, "-I", "-c", "print('hello')"]}
            },
        )

    def test_mount_source_and_symlinks(self):
        with self.assertRaises(ValueError):
            projects(self.cfg)
        mount = dict(fstype="nfs4", target=str(self.root), source=self.cfg["source"])
        with patch("allmachine.common.subprocess.run") as findmnt:
            findmnt.return_value = subprocess.CompletedProcess(
                [], 0, json.dumps({"filesystems": [mount]})
            )
            self.assertEqual(list(projects(self.cfg)), ["Example"])
            with self.assertRaises(ValueError):
                projects({**self.cfg, "source": "wrong"})

    def test_saved_commands_are_inert(self):
        out = []
        self.assertFalse(run_job(self.cfg, JOB, out, demo=True))
        self.cfg["work_session"] = SESSION
        self.assertFalse(
            run_job(self.cfg, dict(JOB, work_session=SESSION), out, demo=True)
        )
        self.assertIn(b"did not enable", out[-1])

    def test_zero_disables_command_timer(self):
        self.cfg.update(timeout=0, work_session=SESSION)
        job = dict(
            project="Example",
            argv=[sys.executable, "-c", "print('finished')"],
            work_session=SESSION,
        )
        out = []
        with patch("allmachine.worker.threading.Timer") as timer:
            self.assertTrue(run_job(self.cfg, job, out, demo=True))
            timer.assert_not_called()
        self.assertIn(b"finished", b"".join(out))

    def test_timeout(self):
        self.cfg.update(timeout=0.2, work_session=SESSION)
        out = []
        job = dict(
            project="Example",
            argv=[sys.executable, "-c", "import time; time.sleep(8)"],
            work_session=SESSION,
        )
        self.assertFalse(run_job(self.cfg, job, out, demo=True))
        self.assertIn(b"Time limit", out[-1])

    def test_https(self):
        self.assertEqual(web_url(URL), URL)
        with self.assertRaises(ValueError):
            web_url("http://work.example.com")
