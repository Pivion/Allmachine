import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from starlette.testclient import TestClient

from allmachine.server import create_app

URL = "https://work.example.com"
KEY = "A" * 42
OWNER = {"name": "owner", "password": "test password for owner"}
USER = {"name": "guest", "password": "test password for guest"}
LOCAL = {"kind": "local", "folder": "Development"}
NAS = {"kind": "nas", "folder": ""}


class SetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root, self.nas = base / "local", base / "share"
        self.root.mkdir()
        (self.root / "Development/Game").mkdir(parents=True)
        (self.root / "Linked").symlink_to(base)
        (self.nas / "Web").mkdir(parents=True)
        self.link = base / "projects"
        self.cfg = dict(
            url=URL,
            storage={"local": str(self.root), "nas": str(self.nas)},
            desktop_key="internal-only",
            link=self.link,
        )
        self.db = base / "jobs.sqlite"
        self.client = self.open()
        self.source = "nas.example.com:/pool/projects"
        mounts = patch("allmachine.storage.mount", side_effect=self.mount)
        mounts.start()
        self.addCleanup(mounts.stop)

    def open(self):
        client = TestClient(
            create_app(self.cfg, self.db, setup_token=KEY), base_url=URL
        )
        self.addCleanup(client.close)
        return client

    def mount(self, path):
        if path.is_relative_to(self.nas) and self.source:
            return dict(fstype="nfs4", target=str(self.nas), source=self.source)
        return dict(fstype="ext4", target="/", source="/dev/example")

    def send(self, action, body, code=200, client=None):
        response = (client or self.client).post(
            "/api/" + action, json=body, headers={"origin": URL}
        )
        self.assertEqual(response.status_code, code, response.text)
        return response

    def setup(self, storage=LOCAL):
        return self.send("setup", {**OWNER, "storage": storage, "token": KEY})

    def test_setup_once_and_persist(self):
        self.assertTrue(self.client.get("/api/bootstrap").json()["setup"])
        self.send("storage-check", {"token": "wrong", "storage": NAS}, 401)
        self.send("setup", {**OWNER, "storage": LOCAL, "token": "wrong"}, 403)
        self.send(
            "setup",
            {**OWNER, "token": KEY, "storage": {"kind": "local", "folder": "missing"}},
            400,
        )
        self.assertTrue(self.client.get("/api/bootstrap").json()["setup"])
        response = self.setup()
        attributes = response.headers["set-cookie"].lower()
        for flag in ("httponly", "secure", "samesite=strict"):
            self.assertIn(flag, attributes)
        self.send("setup", {**OWNER, "storage": NAS, "token": KEY}, 403)
        self.assertEqual(self.link.resolve(), self.root / "Development")
        client = self.open()
        self.assertFalse(client.get("/api/bootstrap").json()["setup"])
        self.send("login", OWNER, client=client)
        self.assertEqual(
            client.get("/api/settings").json()["selected"]["folder"], "Development"
        )
        self.assertEqual(
            client.get("/api/state").json()["machines"][0]["projects"],
            {"Game": ["Check storage"]},
        )

    def test_validate_storage_and_fail_closed(self):
        self.source = None
        self.send("storage-check", {"token": KEY, "storage": NAS}, 400)
        self.setup()
        for name in (
            "..",
            "/etc",
            "Development/..",
            "Linked",
            "./Development",
            "Development//Game",
        ):
            self.send("storage", {"storage": {"kind": "local", "folder": name}}, 400)
        self.assertEqual(self.link.resolve(), self.root / "Development")
        self.source = "nas:/export/projects"
        self.send("storage", {"storage": NAS})
        self.assertEqual(self.link.resolve(), self.nas)
        self.send("jobs", dict(machine="vm", project="Web", task="Check storage"), 201)
        self.source = "nas:/different"
        self.send("jobs", dict(machine="vm", project="Web", task="Check storage"), 409)
        fresh = self.open()
        self.assertFalse(self.link.is_symlink())
        self.send("login", OWNER, client=fresh)
        self.assertFalse(fresh.get("/api/state").json()["machines"][0]["mounted"])

    def test_users_and_session_revocation(self):
        self.setup()
        self.send("manage", dict(op="role", name="owner", role="viewer"), 409)
        self.send("manage", dict(**USER, op="create", role="viewer"))
        other = self.open()
        self.send("login", USER, client=other)
        self.assertIsNone(other.get("/api/state").json()["desktop"])
        self.assertEqual(other.get("/desktop/asset").status_code, 403)
        for action in ("storage", "storage-check", "manage", "jobs"):
            self.send(action, {}, 403, other)
        self.send("manage", dict(name="guest", op="role", role="operator"))
        self.assertEqual(other.get("/api/state").status_code, 401)
        self.send("login", USER, client=other)
        self.assertEqual(other.get("/api/state").json()["desktop"], "/desktop/")
        self.send(
            "manage", dict(name="guest", op="reset", password="new random password")
        )
        self.assertEqual(other.get("/api/state").status_code, 401)
        self.send("login", USER, 403, other)
        self.send(
            "login", dict(name="guest", password="new random password"), client=other
        )
        self.send("manage", dict(name="guest", op="delete"))
        self.assertEqual(other.get("/api/state").status_code, 401)

    def test_password_change_closes_other_sessions(self):
        self.setup()
        other = self.open()
        self.send("login", OWNER, client=other)
        body = dict(current=OWNER["password"], password="new owner password")
        self.assertEqual(self.client.post("/api/password", json=body).status_code, 403)
        self.send("password", body)
        self.assertEqual(self.client.get("/api/state").status_code, 200)
        self.assertEqual(other.get("/api/state").status_code, 401)
        self.send("login", OWNER, 403, other)

    def test_download(self):
        self.assertEqual(self.client.get("/api/client").status_code, 401)
        self.setup()
        response = self.client.get("/api/client")
        with ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("Allmachine/run.py", archive.namelist())
            site = json.loads(archive.read("Allmachine/site.json"))
            self.assertEqual(site, dict(url=URL, desktop=URL + "/desktop/"))
            data = b"".join(archive.read(n) for n in archive.namelist())
            for secret in (
                KEY,
                OWNER["password"],
                self.cfg["desktop_key"],
                str(self.root),
            ):
                self.assertNotIn(secret.encode(), data)
