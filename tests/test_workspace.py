import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from allmachine.common import projects, web_url
from allmachine.server import create_app
from allmachine.worker import command, run_job

URL = "https://work.example.com"
KEY = "D" * 40
TOKEN = "W" * 40
OTHER = "S" * 40
JOB = dict(machine="pc", project="Example", task="Build")
OFFER = dict(machine="pc", projects={"Example": ["Build"]}, mounted=True)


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

    def test_offline_missing_mount_unapproved_and_path(self):
        self.login()
        self.assertEqual(self.send("jobs", JOB).status_code, 409)
        self.tick(mounted=False)
        self.assertEqual(self.send("jobs", JOB).status_code, 409)
        self.tick()
        self.assertEqual(self.send("jobs", {**JOB, "task": "Unknown"}).status_code, 409)
        self.assertEqual(
            self.send("jobs", {**JOB, "project": "../dir"}).status_code, 400
        )
        self.assertEqual(self.send("jobs", {**JOB, "argv": []}).status_code, 400)

    def test_job_lifecycle(self):
        self.login()
        self.tick()
        job_id = self.send("jobs", JOB).json()["id"]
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

    def test_queue_serializes_project_and_handles_interruption(self):
        self.login()
        self.tick()
        self.tick(OTHER, machine="vm")
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(
                pool.map(
                    lambda m: self.send("jobs", {**JOB, "machine": m}).status_code,
                    ["vm", "pc"],
                )
            )
        self.assertEqual(sorted(codes), [201, 409])
        for m, t in (("vm", OTHER), ("pc", TOKEN)):
            self.tick(t, machine=m)
            self.assertEqual(self.tick(t, machine=m).json(), {})
        self.assertEqual(self.state()["jobs"][0]["status"], "interrupted")

    def test_mount_loss_after_queueing(self):
        self.login()
        self.tick()
        self.send("jobs", JOB)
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

    def test_only_local_task_can_run(self):
        out = []
        self.assertFalse(run_job(self.cfg, JOB, out))
        self.assertFalse(run_job(self.cfg, {**JOB, "task": "No"}, out, demo=True))
        self.assertTrue(run_job(self.cfg, JOB, out, demo=True))
        self.assertEqual(out[-1], b"hello\n")
        self.cfg["tasks"]["Example"]["Build"] = ["relative"]
        with self.assertRaises(ValueError):
            command(self.cfg, "Example", "Build")

    def test_timeout(self):
        self.cfg["tasks"]["Example"]["Build"][-1] = "import time; time.sleep(8)"
        self.cfg["timeout"] = 0.2
        out = []
        self.assertFalse(run_job(self.cfg, JOB, out, demo=True))
        self.assertIn(b"Time limit", out[-1])

    def test_https(self):
        self.assertEqual(web_url(URL), URL)
        with self.assertRaises(ValueError):
            web_url("http://work.example.com")
