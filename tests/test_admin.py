import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from starlette.testclient import TestClient

from allmachine import updates
from allmachine.download import client_zip, launcher_update
from allmachine.local_tls import certificate
from allmachine.server import create_app

URL = "https://work.example.com"
ADMIN = {"name": "owner", "password": "testing password 123"}
TOKEN = "test-setup"


class AdminTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.local = self.base / "disk"
        self.nas = self.base / "share"
        (self.local / "Code" / "First").mkdir(parents=True)
        (self.local / "Escape").symlink_to(self.base)
        (self.nas / "Media" / "Movie").mkdir(parents=True)
        self.cfg = dict(
            url=URL,
            storage={"local": str(self.local), "nas": str(self.nas)},
            link=self.base / "projects",
            lan_ip="192.168.10.5",
            desktop_key="internal-only",
            lan_cert=dict(pem="public", fingerprint="abcd"),
        )
        self.app = self.open()
        self.c = self.client(URL)
        self.assertNotIn("storage", self.c.get("/api/bootstrap").json())
        self.post("setup", {**ADMIN, "token": TOKEN})
        self.assertEqual(self.settings()["locations"], [])

    def open(self):
        return create_app(self.cfg, self.base / "jobs.sqlite", setup_token=TOKEN)

    def client(self, url):
        client = TestClient(self.app, base_url=url, client=("192.168.10.4", 50000))
        self.addCleanup(client.close)
        return client

    def post(self, action, body, code=200, client=None):
        client = client or self.c
        reply = client.post(
            "/api/" + action,
            json=body,
            headers={"origin": str(client.base_url).rstrip("/")},
        )
        self.assertEqual(reply.status_code, code, reply.text[:100])
        return reply

    def settings(self):
        return self.c.get("/api/settings").json()

    def test_new_hostname_persists_without_lockout(self):
        new = "https://next.example.com"
        settings = dict(primary=new, aliases=[], lan_enabled=True, lan_http=True)
        save = dict(section="network", values=settings)
        self.post("configure", save)
        self.assertEqual(self.settings()["configuration"]["network"]["aliases"], [URL])
        self.post("configure", save, 409)
        self.app = self.open()
        newclient = self.client(new)
        self.post("login", ADMIN, client=newclient)
        self.post("configure", save, client=newclient)
        self.assertEqual(self.client(URL).get("/").status_code, 400)
        for value in (
            "*",
            "http://public.example.com",
            "https://example.com/page",
            "https://user@host",
            "*.example.com",
        ):
            self.post(
                "configure",
                dict(section="network", values={**settings, "primary": value}),
                400,
                newclient,
            )

    def test_direct_lan_and_access(self):
        lan = self.client("http://192.168.10.5:8790")
        direct = self.client("https://192.168.10.5:8791")
        self.assertEqual(
            lan.get("/desktop/", follow_redirects=False).headers["location"],
            "https://192.168.10.5:8791/desktop/",
        )
        self.assertEqual(
            direct.get("/desktop/", follow_redirects=False).headers["location"],
            "/?desktop=1",
        )
        self.assertEqual(
            self.client("http://192.168.10.5:8791").get("/").status_code, 400
        )
        self.post("login", ADMIN, client=direct)
        self.assertEqual(direct.get("/api/certificate").text, "public")
        values = dict(primary=URL, aliases=[], lan_enabled=True, lan_http=False)
        self.post("configure", dict(section="network", values=values))
        self.assertEqual(lan.get("/").status_code, 400)
        self.assertEqual(direct.get("/api/state").status_code, 200)
        values["lan_enabled"] = False
        self.post("configure", dict(section="network", values=values), 409, direct)
        self.post("configure", dict(section="network", values=values))
        self.assertEqual(direct.get("/").status_code, 400)

    def test_browse_and_keep_multiple_locations(self):
        def mount(path):
            if path.is_relative_to(self.nas):
                return dict(fstype="nfs4", target=str(self.nas), source="nas:/tank")
            return dict(fstype="ext4", target="/", source="/dev/disk")

        with patch("allmachine.storage.mount", side_effect=mount):
            self.assertEqual(
                self.post("browse", dict(storage=dict(kind="local"))).json()["folders"],
                ["Code"],
            )
            for folder in ("Escape", "/etc", "..", "Code/../Escape"):
                self.post(
                    "browse", dict(storage=dict(kind="local", folder=folder)), 400
                )
            for key, folder in (("local", "Code"), ("nas", "Media")):
                self.post(
                    "storage",
                    dict(op="add", storage=dict(name=folder, folder=folder, kind=key)),
                )
            self.assertEqual(
                set(self.c.get("/api/state").json()["machines"][0]["projects"]),
                {"First", "Movie"},
            )
            self.post("storage", dict(op="default", original="Media"))
            self.assertEqual((self.base / "projects").resolve(), self.nas / "Media")
            self.app = self.open()
            self.c = self.client(URL)
            self.post("login", ADMIN)
            self.assertEqual(self.settings()["locations"][0]["name"], "Media")
            self.post("storage", dict(op="remove", original="Code"))
            self.assertTrue((self.local / "Code" / "First").is_dir())
            self.assertFalse((self.base / "locations" / "Code").is_symlink())

    def test_viewer_and_policies(self):
        self.post(
            "manage",
            dict(op="create", name="reader", password=ADMIN["password"], role="viewer"),
        )
        other = self.client(URL)
        self.post("login", {**ADMIN, "name": "reader"}, client=other)
        self.assertIsNone(other.get("/api/settings").json()["configuration"])
        for action in ("machine", "configure", "browse"):
            self.post(action, {}, 403, other)
        general = self.settings()["configuration"]["general"]
        general.update(
            client_access="admin",
            desktop_access="off",
            session_hours=3,
            task_access="off",
            updates=False,
        )
        self.post("configure", dict(section="general", values=general))
        self.assertEqual(other.get("/api/client").status_code, 403)
        self.assertIsNone(self.c.get("/api/state").json()["desktop"])
        self.assertEqual(self.c.get("/desktop/asset").status_code, 403)
        self.post("jobs", {}, 403)
        self.assertIn("Max-Age=10800", self.post("login", ADMIN).headers["set-cookie"])
        self.assertNotEqual(other.get("/api/launcher-version").status_code, 200)

    def test_manage_worker(self):
        def tick(key):
            return self.c.post(
                "/api/worker",
                headers={"authorization": "Bearer " + key},
                json=dict(machine="tower", mounted=True, projects={}),
            ).status_code

        self.post("machine", dict(op="create", name="Server", id="vm"), 400)
        key = self.post("machine", dict(op="create", name="Tower", id="tower")).json()[
            "key"
        ]
        self.assertEqual(tick(key), 200)
        self.assertNotIn(key, str(self.settings()))
        self.post(
            "machine",
            dict(
                op="update",
                name="Workstation",
                id="tower",
                screen="https://tower.example.com",
            ),
        )
        self.app = self.open()
        self.c = self.client(URL)
        self.post("login", ADMIN)
        self.assertEqual(tick(key), 200)
        new = self.post("machine", dict(op="rotate", id="tower")).json()["key"]
        self.assertEqual(tick(key), 401)
        self.assertEqual(tick(new), 200)
        self.post("machine", dict(op="delete", id="tower"))
        self.assertEqual(tick(new), 401)


class LauncherTest(unittest.TestCase):
    def test_certificate_persists(self):
        with tempfile.TemporaryDirectory() as root:
            data = certificate(root, "192.168.1.7")
            self.assertEqual(data, certificate(root, "192.168.1.7"))
            self.assertNotIn("PRIVATE", str(data[1]))
            self.assertEqual(len(data[1]["fingerprint"]), 95)

    def test_update_preserves_site_and_refuses_tampering(self):
        info, data = launcher_update()
        with tempfile.TemporaryDirectory() as root:
            with ZipFile(io.BytesIO(client_zip(URL, "/desktop/"))) as z:
                z.extractall(root)
            base = Path(root) / "Allmachine"
            config = (base / "site.json").read_bytes()
            target = base / "allmachine" / "client.py"
            target.write_text("# Old launcher")
            with (
                patch.object(updates, "VERSION", "0.1.0"),
                patch.object(
                    updates,
                    "read",
                    side_effect=[json.dumps(info).encode(), data + b"bad", data],
                ),
            ):
                self.assertEqual(updates.check(URL), info)
                with self.assertRaises(ValueError):
                    updates.install(URL, info, base)
                self.assertEqual(target.read_text(), "# Old launcher")
                updates.install(URL, info, base)
                self.assertIn("def launch", target.read_text())
                self.assertEqual((base / "site.json").read_bytes(), config)
            with self.assertRaises(ValueError):
                updates.install(URL, info, base)
            with self.assertRaises(ValueError):
                updates.check("http://192.168.10.5:8790")
