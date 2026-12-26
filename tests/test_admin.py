import hashlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from starlette.testclient import TestClient

from allmachine import graphics, updates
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
        node = "/dev/dri/renderD128"
        self.cfg["graphics"] = graphics.Graphics(
            self.base / "graphics.json",
            dict(node=node, render=True, encode=True),
            [node],
            lambda: None,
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

    def test_everybody_arranges_the_home_page_for_themselves(self):
        from allmachine.accounts import HOME

        page = (Path(__file__).parents[1] / "allmachine/web/index.html").read_text()
        self.assertEqual(tuple(re.findall(r'data-home="([a-z]+)"', page)), HOME)
        script = (Path(__file__).parents[1] / "allmachine/web/app.js").read_text()
        self.assertIn("const HOME=" + json.dumps(HOME, separators=(",", ":")), script)
        home = lambda client: client.get("/api/state").json()["home"]  # noqa: E731
        self.assertEqual(home(self.c), [])
        mine = list(reversed(HOME))
        self.assertEqual(self.post("home-order", dict(order=mine)).json()["home"], mine)
        for bad in (None, "jobs", ["jobs", "jobs"], ["jobs", "x"], [["jobs"]], [1], ["jobs,apps"]):
            self.post("home-order", dict(order=bad), 400)
        self.assertEqual(home(self.c), mine)
        # A viewer has an order of their own, which goes with the account.
        reader = dict(name="reader", password="only for reading here")
        self.post("manage", dict(reader, op="create", role="viewer"))
        other = self.client(URL)
        self.post("home-order", dict(order=["jobs"]), 401, other)
        self.post("login", reader, client=other)
        self.assertEqual(home(other), [])
        self.post("home-order", dict(order=["jobs"]), client=other)
        self.assertEqual((home(other), home(self.c)), (["jobs"], mine))
        self.post("manage", dict(op="delete", name="reader"))
        self.post("manage", dict(reader, op="create", role="viewer"))
        self.post("login", reader, client=other)
        self.assertEqual(home(other), [])
        self.post("home-order", dict(order=[]))
        self.assertEqual(home(self.c), [])

    def test_active_launcher_renewal_and_revocation(self):
        import time

        from starlette.exceptions import HTTPException

        from allmachine.accounts import Accounts, digest, transaction

        self.post("renew-launcher", {}, 403)
        general = self.settings()["configuration"]["general"]
        self.assertTrue(general["renew_launchers"])
        launcher = self.client(URL)
        self.post("login", dict(**ADMIN, launcher=True), client=launcher)
        self.assertTrue(launcher.get("/api/client-info").json()["renew_launcher"])
        sid = launcher.cookies.get("__Host-allmachine")
        path = self.base / "jobs.sqlite"

        def expire(remaining):
            with transaction(path) as db:
                db.execute(
                    "UPDATE sessions SET expires=? WHERE token=?",
                    (time.time() + remaining, digest(sid)),
                )

        def expiry():
            with transaction(path) as db:
                return db.execute(
                    "SELECT expires FROM sessions WHERE token=?", (digest(sid),)
                ).fetchone()[0]

        expire(90)
        response = self.post("renew-launcher", {}, client=launcher)
        self.assertIn("Max-Age=43200", response.headers["set-cookie"])
        self.assertEqual(launcher.cookies.get("__Host-allmachine"), sid)
        self.assertGreater(expiry(), time.time() + 43100)
        self.assertEqual(
            launcher.post(
                "/api/renew-launcher",
                json={},
                headers={"origin": "https://other.example.com"},
            ).status_code,
            403,
        )
        self.post(
            "configure",
            dict(section="general", values=dict(general, renew_launchers="false")),
            400,
        )
        self.post(
            "configure",
            dict(section="general", values=dict(general, renew_launchers=False)),
        )
        expire(110)
        before = expiry()
        self.assertFalse(launcher.get("/api/client-info").json()["renew_launcher"])
        self.assertNotIn(
            "set-cookie", self.post("renew-launcher", {}, client=launcher).headers
        )
        self.assertEqual(before, expiry())
        self.post("configure", dict(section="general", values=general))
        expire(-1)
        self.post("renew-launcher", {}, 401, launcher)
        with self.assertRaises(HTTPException):
            Accounts(path).renew_launcher(sid, 3600)
        self.post("login", dict(**ADMIN, launcher=True), client=launcher)
        sid = launcher.cookies.get("__Host-allmachine")
        self.post("logout", {}, client=launcher)
        with self.assertRaises(HTTPException):
            Accounts(path).renew_launcher(sid, 3600)

    def test_graphics_persistence_validation_and_job_guard(self):
        gpu = self.cfg["graphics"]
        initial = self.settings()["graphics"]
        self.assertEqual(initial["active"], gpu.active)
        self.assertEqual(initial["nodes"], gpu.nodes)
        self.assertFalse(
            self.post("graphics", dict(values=gpu.active, restart=True)).json()[
                "restarting"
            ]
        )
        values = dict(gpu.active, render=False)
        self.post("graphics", dict(values=values), 400)
        for changes in (
            dict(node="/tmp/not-a-gpu"),
            dict(render=1),
            dict(encode="yes"),
            dict(extra=1),
        ):
            self.post(
                "graphics", dict(values=dict(values, **changes), restart=True), 400
            )
        from allmachine.accounts import transaction

        with transaction(self.base / "jobs.sqlite") as db:
            db.execute("INSERT INTO jobs (status) VALUES ('running')")
        body = dict(values=values, restart=True)
        self.post("graphics", body, 409)
        self.assertFalse(gpu.path.exists())
        with transaction(self.base / "jobs.sqlite") as db:
            db.execute("UPDATE jobs SET status='success'")
        self.assertTrue(self.post("graphics", body).json()["restarting"])
        self.assertEqual(graphics.read_settings(gpu.path, gpu.nodes), values)
        self.assertEqual(gpu.path.stat().st_mode & 0o777, 0o600)
        self.post("graphics", body, 409)

    def test_graphics_modes(self):
        gpu = self.cfg["graphics"]
        cpu = graphics.read_settings(gpu.path, [])
        self.assertFalse(cpu["render"] or cpu["encode"])
        self.assertEqual(graphics.read_settings(gpu.path, gpu.nodes), gpu.active)
        for render in (True, False):
            for encode in (True, False):
                env = graphics.environment(
                    dict(gpu.active, render=render, encode=encode)
                )
                self.assertEqual("SELKIES_RENDER_DRI" in env, render)
                self.assertEqual("SELKIES_ENCODE_DRI" in env, encode)
                self.assertEqual(env.get("SELKIES_GPU_ID") == "-1", not encode)
                # One value alone would hide the choice in the stream's sidebar
                # and take away Selkies' way out when a browser cannot decode.
                encoders = env["SELKIES_ENCODER"].split(",")
                self.assertEqual(encoders[0], "h264enc")
                self.assertLess({"vp9enc", "jpeg"}, set(encoders))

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

    def test_a_remapped_http_port_is_the_lan_address(self):
        from allmachine.sites import Sites

        sites = Sites(URL, "192.168.10.5", self.base / "jobs.sqlite", 8791, http_port=9000)
        self.assertEqual(sites.lan.origin, "http://192.168.10.5:9000")
        with self.assertRaises(ValueError):
            Sites(URL, "192.168.10.5", self.base / "jobs.sqlite", 9000, http_port=9000)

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

    def test_whats_new_lists_server_and_client_changes(self):
        from allmachine import release

        news = self.c.get("/api/changes").json()
        self.assertEqual(news["server_version"], release.SERVER_VERSION)
        self.assertEqual(news["client_version"], updates.VERSION)
        # The licence asks that network users are offered the source.
        self.assertTrue(news["source"].startswith("https://"))
        self.assertEqual(news["server"][0]["version"], release.SERVER_VERSION)
        self.assertEqual(news["client"][0]["version"], updates.VERSION)
        self.assertTrue(news["server"][0]["notes"])
        self.assertEqual(self.c.get("/api/state").json()["server_version"], release.SERVER_VERSION)
        self.assertEqual(self.client(URL).get("/api/changes").status_code, 401)

    def test_a_deployed_build_is_shown_and_offered_to_clients(self):
        from allmachine import release

        def cached():
            launcher_update.cache_clear()

        with (
            patch.object(release, "_recorded", return_value=["0.52.0 build 1260", "client 1255", ""]),
            patch("allmachine.server.SERVER_NEXT", ("Server news.",)),
            patch.object(updates, "NEXT", ("Client news.",)),
        ):
            cached()
            self.addCleanup(cached)
            self.app = self.open()
            self.c = self.client(URL)
            self.post("login", ADMIN)
            number = updates.VERSION + ".1255"
            news = self.c.get("/api/changes").json()
            self.assertEqual((news["server_version"], news["running"]), ("0.52.0 build 1260",) * 2)
            self.assertEqual(news["server"][0], dict(version="0.52.0 build 1260", notes=["Server news."]))
            self.assertEqual(news["client"][0], dict(version=number, notes=["Client news."]))
            self.assertEqual(self.c.get("/api/state").json()["client_version"], number)
            for name, package in (("launcher", "launcher-update"), ("cli", "cli-update")):
                info = self.c.get(f"/api/{name}-version").json()
                # A client from before builds reads the version alone, and has it already.
                self.assertEqual((info["version"], info["build"]), (updates.VERSION, 1255))
                data = self.c.get("/api/" + package).content
                self.assertEqual(hashlib.sha256(data).hexdigest(), info["sha256"])
                with ZipFile(io.BytesIO(data)) as pack:
                    name = next(n for n in pack.namelist() if n.endswith("updates.py"))
                    self.assertIn(b"\nBUILD = 1255\n", pack.read(name))

    def test_optional_wayland_download_uses_update_policy(self):
        meta = dict(
            version=updates.COSMIC_HELPER, architecture="x86_64", sha256="0" * 64
        )
        other = self.client(URL)
        with patch("allmachine.server.wayland_helper", return_value=(None, None)):
            self.assertNotIn(
                "wayland_helper", other.get("/api/launcher-version").json()
            )
            self.assertEqual(other.get("/api/wayland-helper").status_code, 404)
            changes = other.get("/api/launcher-changes").json()
            self.assertEqual(changes[0]["version"], updates.VERSION)
            self.assertTrue(all(item["notes"] for item in changes))
        with patch(
            "allmachine.server.wayland_helper", return_value=(meta, b"helper archive")
        ):
            self.assertEqual(
                other.get("/api/launcher-version").json()["wayland_helper"], meta
            )
            self.assertEqual(
                other.get("/api/wayland-helper").content, b"helper archive"
            )
            self.assertEqual(
                other.get("/api/launcher-update").content, launcher_update()[1]
            )
            general = self.settings()["configuration"]["general"]
            general["updates"] = False
            self.post("configure", dict(section="general", values=general))
            self.assertNotEqual(other.get("/api/wayland-helper").status_code, 200)

    def test_viewer_and_policies(self):
        self.post(
            "manage",
            dict(op="create", name="reader", password=ADMIN["password"], role="viewer"),
        )
        other = self.client(URL)
        self.post("login", {**ADMIN, "name": "reader"}, client=other)
        self.assertIsNone(other.get("/api/settings").json()["configuration"])
        self.assertIsNone(other.get("/api/settings").json()["graphics"])
        for action in ("machine", "configure", "browse", "graphics"):
            self.post(action, {}, 403, other)
        # A viewer learns that machines exist, not what they run.
        seen = other.get("/api/state").json()["machines"]
        self.assertTrue(seen)
        self.assertTrue(all("system" not in m for m in seen))
        self.assertTrue(all("system" in m for m in self.c.get("/api/state").json()["machines"]))
        general = self.settings()["configuration"]["general"]
        general.update(
            client_access="admin",
            desktop_access="off",
            session_hours=3,
            command_access="off",
            updates=False,
        )
        self.post("configure", dict(section="general", values=general))
        self.assertEqual(other.get("/api/client").status_code, 403)
        self.assertIsNone(self.c.get("/api/state").json()["desktop"])
        self.assertEqual(self.c.get("/desktop/asset").status_code, 403)
        self.post("work-target", {}, 403)
        self.assertIn("Max-Age=10800", self.post("login", ADMIN).headers["set-cookie"])
        self.assertNotEqual(other.get("/api/launcher-version").status_code, 200)

    def test_upgrade_preserves_command_restrictions(self):
        from allmachine.accounts import transaction
        from allmachine.agent import permitted

        for role in ("off", "admin"):
            with transaction(self.base / "jobs.sqlite") as db:
                db.execute(
                    "INSERT OR REPLACE INTO preferences(name, value) VALUES ('general', ?)",
                    (json.dumps({"task_access": role}),),
                )
            sites = self.open().state.queue.sites
            self.assertNotIn("task_access", sites.general)
            self.assertEqual(sites.general["command_access"], role)
            self.assertFalse(permitted(sites))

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

    def test_a_machine_is_described_by_administrators_only(self):
        def shown(client=None):
            state = (client or self.c).get("/api/state").json()
            return next(m for m in state["machines"] if m["id"] == "tower")["description"]

        text = "Gaming PC.\nNot in the evening."
        self.post("machine", dict(op="create", name="Tower", id="tower"))
        self.assertEqual(shown(), "")
        self.post("machine", dict(op="update", name="Tower", id="tower", description="  Gaming PC. \r\n Not in the evening.\n"))
        self.assertEqual(shown(), text)
        # A tool that knows nothing of it, and a new key, leave it as it is.
        self.post("machine", dict(op="update", name="Big tower", id="tower"))
        self.post("machine", dict(op="rotate", id="tower"))
        self.assertEqual(shown(), text)
        self.app = self.open()
        self.c = self.client(URL)
        self.post("login", ADMIN)
        self.assertEqual(shown(), text)
        self.post("machine", dict(op="update", name="Tower", id="tower", description="x" * 500))
        for bad in ("x" * 501, "bell \x07", "turned \u202e round", 7, None):
            self.post("machine", dict(op="update", name="Tower", id="tower", description=bad), 400)
        self.assertEqual(shown(), "x" * 500)
        # A viewer sees that the machine is there, and not what it is for.
        viewer = dict(name="watcher", password="only for watching here")
        self.post("manage", dict(viewer, op="create", role="viewer"))
        watcher = self.client(URL)
        self.assertEqual(watcher.post("/api/login", json=viewer, headers={"origin": URL}).status_code, 200)
        self.assertEqual(shown(watcher), "")
        told = watcher.post("/api/machine", json=dict(op="update", name="Tower", id="tower", description="mine"), headers={"origin": URL})
        self.assertEqual(told.status_code, 403)
        self.post("machine", dict(op="update", name="Tower", id="tower", description=""))
        self.assertEqual(shown(), "")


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
            target.write_text("# Old client")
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
                self.assertEqual(target.read_text(), "# Old client")
                updates.install(URL, info, base)
                self.assertIn("def launch", target.read_text())
                self.assertEqual((base / "site.json").read_bytes(), config)
            with self.assertRaises(ValueError):
                updates.install(URL, info, base)
            with self.assertRaises(ValueError):
                updates.check("http://192.168.10.5:8790")

    def test_server_has_its_own_version(self):
        import re

        from allmachine import release

        self.assertRegex(release.SERVER_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(release.SERVER_CHANGES[0][0], release.SERVER_VERSION)
        self.assertTrue(all(re.fullmatch(r"\d+\.\d+\.\d+", v) for v, _ in release.SERVER_CHANGES))

    def test_dev_account_replaces_setup_only_on_an_empty_installation(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path

        from allmachine.accounts import Accounts

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "jobs.sqlite"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                made = Accounts(path, dev_account="Dev:a-long-test-password")
            self.assertIsNone(made.token)
            self.assertIn("testing only", out.getvalue())
            self.assertNotIn("a-long-test-password", out.getvalue())
            self.assertEqual(made.users(), [dict(name="dev", role="admin")])
            made.change("login", dict(name="dev", password="a-long-test-password"))
            # An existing account is never replaced or joined by another.
            with contextlib.redirect_stdout(io.StringIO()):
                again = Accounts(path, dev_account="other:another-test-password")
            self.assertEqual(again.users(), [dict(name="dev", role="admin")])
            with self.assertRaises(ValueError), contextlib.redirect_stdout(io.StringIO()):
                Accounts(Path(folder) / "bad.sqlite", dev_account="dev:short")

    def test_readme_compose_example_matches_the_shipped_file(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text()
        start = readme.index("```yaml\n") + 8
        example = readme[start : readme.index("```", start)]
        # Shown whole, comments included, so it can be copied as it is.
        self.assertEqual(example, (root / "compose.yaml").read_text())

    def test_readme_explains_every_setting_the_manager_reads(self):
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text()
        example = (root / "compose.yaml").read_text()
        code = (root / "deploy/container/single.py").read_text()
        code += (root / "deploy/container/manager.py").read_text()
        for name in re.findall(r"- ([A-Z_]+)=", example):
            self.assertIn("`" + name + "`", readme, name)
            self.assertIn('"' + name + '"', code, name)

    def test_guides_have_no_broken_links_or_stray_pictures(self):
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "deploy/release/check_docs.py"
        spec = importlib.util.spec_from_file_location("check_docs", path)
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        self.assertEqual(check.inspect()[0], [])
        # A stale review is reported, never silently accepted.
        record = check.RECORD.read_text() if check.RECORD.exists() else None
        if record is None:
            self.assertTrue(check.reviewed())

    def test_a_client_compares_builds_after_versions(self):
        def found(version, build=None):
            info = dict(version=version, sha256="0" * 64, **({} if build is None else dict(build=build)))
            with patch.object(updates, "read", return_value=json.dumps(info).encode()):
                return bool(updates.check(URL))

        with patch.object(updates, "VERSION", "0.31.0"):
            self.assertTrue(found("0.31.0", 1255))
            self.assertFalse(found("0.31.0"))
            self.assertEqual(updates.label(), "0.31.0")
            with patch.object(updates, "BUILD", 1255), patch.object(updates, "NEXT", ("New.",)):
                self.assertEqual((updates.installed(), updates.label()), ("0.31.0.1255", "0.31.0 build 1255"))
                self.assertFalse(found("0.31.0", 1255))
                self.assertFalse(found("0.31.0"))
                self.assertTrue(found("0.31.0", 1256))
                self.assertTrue(found("0.31.1"))
                self.assertTrue(updates.describe(updates.news()).startswith("Version 0.31.0 build 1255 · installed\n  • New."))
            for bad in (-1, True, "7", 10**8):
                with self.assertRaises(ValueError):
                    found("0.31.0", bad)
        # An older server takes what a client reports.
        self.assertRegex("0.31.0.1255", r"^[0-9.]{1,32}$")

    def test_change_log_marks_newer_and_installed_versions(self):
        from allmachine import release

        listed = [
            dict(version="9.0.0", notes=["Future feature."]),
            dict(version=updates.VERSION, notes=["Current feature."]),
        ]
        with patch.object(updates, "read", return_value=json.dumps(listed).encode()):
            entries = updates.news(URL)
        text = updates.describe(entries)
        self.assertIn("Version 9.0.0 · available\n  • Future feature.", text)
        self.assertIn(f"Version {updates.VERSION} · installed", text)
        # A server without a change log falls back to the bundled one.
        with patch.object(updates, "read", side_effect=OSError("HTTP 404")):
            self.assertEqual(updates.news(URL), updates.CHANGES)
        self.assertEqual(updates.CHANGES[0][0], updates.VERSION)
        self.assertEqual(updates.news(), updates.CHANGES)
        # Read on the dashboard and on other computers too, where "this PC" is another one.
        for number, notes in (("next", (*updates.NEXT, *release.SERVER_NEXT)), *updates.CHANGES, *release.SERVER_CHANGES):
            for note in notes:
                self.assertNotRegex(note, r"(?i)\b(this (pc|computer|machine)|here)\b", number)
