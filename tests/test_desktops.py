"""Desktop provisioning crosses an explicit dashboard / Docker trust boundary."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import graphics
from allmachine.accounts import Accounts, transaction
from allmachine.desktops import Desktops
from allmachine.server import create_app
from deploy.container.manager import MOUNTS, WORKSPACE, Controller, specification

URL = "https://desk.example.com"
NODE = "/dev/dri/renderD128"
OPTIONS = dict(
    cores=2,
    memory=4,
    workspace=False,
    hermes=False,
    node="",
    render=False,
    encode=False,
)
KEY = "d" + "7" * 16


class EngineBoundary(unittest.TestCase):
    def setUp(self):
        self.server = {
            "Config": {
                "Env": ["PUBLIC_URL=" + URL, "PROJECT_GID=3000", "PRIVATE=do-not-pass"]
            },
            "HostConfig": {"Devices": [dict(PathOnHost=NODE, PathInContainer=NODE)]},
            "Mounts": [
                dict(
                    Destination=target,
                    Type="volume",
                    Name=target.split("/")[-1],
                    RW=True,
                )
                for target in (
                    WORKSPACE,
                    "/storage/local",
                    "/home/ubuntu",
                    "/run/allmachine-control",
                    "/var/lib/allmachine",
                    "/var/run/docker.sock",
                )
            ]
            + [
                dict(
                    Type="bind",
                    Source="/test",
                    Destination=MOUNTS,
                    Propagation="rshared",
                )
            ],
        }

    def spec(self, key=KEY, **opts):
        return specification(
            "sample",
            "sha256:example",
            self.server,
            key,
            {**OPTIONS, **opts},
            "home",
            "bus",
            "{}",
        )

    def test_isolated(self):
        d = self.spec()
        self.assertNotIn("do-not-pass", str(d))
        h = d["HostConfig"]
        self.assertFalse(h.get("Privileged"))
        self.assertFalse(h.get("CapAdd"))
        self.assertEqual(h["Devices"], [])
        self.assertEqual(h["NanoCpus"], 2000000000)
        self.assertEqual(h["Memory"], 4 * 1024**3)
        self.assertEqual(
            [m["Target"] for m in h["Mounts"]],
            ["/home/ubuntu", "/run/allmachine-desktop"],
        )
        self.assertEqual(h["Mounts"][-1]["VolumeOptions"]["Subpath"], KEY)
        self.assertFalse(h.get("PortBindings"))
        self.assertNotIn("unconfined", str(h))

    def test_workspace_is_scoped(self):
        h = self.spec(workspace=True, node=NODE, render=True)["HostConfig"]
        mounts = {m["Target"]: m for m in h["Mounts"]}
        self.assertTrue(mounts[WORKSPACE]["ReadOnly"])
        self.assertEqual(mounts[MOUNTS]["BindOptions"]["Propagation"], "rslave")
        self.assertIn("/storage/local", mounts)
        for bad in (
            "/var/run/docker.sock",
            "/run/allmachine-control",
            "/var/lib/allmachine",
        ):
            self.assertNotIn(bad, mounts)
        self.assertEqual(h["Devices"][0]["PathOnHost"], NODE)

    def test_no_arbitrary_docker_arguments(self):
        for overrides in (
            dict(cores=-1),
            dict(memory=True),
            dict(node="/dev/dri/renderD129"),
            dict(node="/dev/fuse"),
            dict(Privileged=True),
            dict(Image="other"),
            dict(Mounts=["/:/host"]),
            dict(workspace=1),
            dict(hermes=0),
        ):
            with self.assertRaises(ValueError):
                self.spec(**overrides)
        with self.assertRaises(ValueError):
            self.spec("../manager")
        with self.assertRaises(ValueError):
            Controller.__new__(Controller).perform(
                dict(op="exec", id=KEY, options=OPTIONS)
            )

    def test_refuse_colliding_home(self):
        c = Controller.__new__(Controller)
        c.project = "test"
        with patch(
            "deploy.container.manager.engine",
            return_value=dict(Driver="local", Labels={}),
        ):
            with self.assertRaises(ValueError):
                c.home("main")


class DesktopIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.path = base / "state.sqlite"
        self.gpu = graphics.Graphics(
            base / "gpu",
            dict(node=NODE, render=True, encode=True),
            [NODE],
            lambda: None,
        )
        self.running = {}

        def fake(request):
            if request["op"] == "list":
                return dict(self.running)
            self.running[request["id"]] = dict(
                state="exited" if request["op"] == "stop" else "running",
                health="healthy",
                outdated=False,
            )
            return {}

        Accounts(self.path, setup_token="example-token")
        self.d = Desktops(self.path, self.gpu, fake)
        with (
            patch("allmachine.server.ManagedDesktops", return_value=self.d),
            patch.object(self.d, "start"),
        ):
            self.app = create_app(
                dict(
                    url=URL,
                    managed_desktops=True,
                    graphics=self.gpu,
                    storage={"local": str(base)},
                ),
                self.path,
                setup_token="example-token",
            )
        self.c = TestClient(self.app, base_url=URL)
        self.addCleanup(self.c.close)
        self.creds = dict(name="owner", password="test-only-temp-password")
        self.post("setup", dict(**self.creds, token="example-token"))
        self.post(
            "manage",
            dict(
                op="create",
                name="operator",
                password=self.creds["password"],
                role="operator",
            ),
        )
        self.op = TestClient(self.app, base_url=URL)
        self.addCleanup(self.op.close)
        self.post(
            "login",
            dict(name="operator", password=self.creds["password"]),
            client=self.op,
        )

    def post(self, action, body, code=200, client=None):
        r = (client or self.c).post(
            "/api/" + action, json=body, headers={"origin": URL}
        )
        self.assertEqual(r.status_code, code, r.text[:130])
        return r

    def test_grants_and_lifecycle(self):
        create = dict(op="create", name="QA", access="admin", options=OPTIONS)
        self.post("desktops", create, 403, self.op)
        key = self.post("desktops", create).json()["id"]
        url = "/desktop-" + key + "/"
        self.post("desktops", create, 400)
        self.assertEqual(self.c.get("/api/state").json()["desktops"][-1]["url"], url)
        self.assertNotIn(key, self.op.get("/api/state").text)
        self.assertIsNone(self.op.get("/api/settings").json()["desktops"])
        self.assertEqual(self.op.get(url + "assets/app.js").status_code, 403)
        with (
            self.assertRaises(WebSocketDisconnect),
            self.op.websocket_connect(url + "ws", headers={"origin": URL}),
        ):
            pass
        self.assertEqual(self.c.get(url).status_code, 503)
        self.post("desktops", dict(create, op="edit", id=key, access="shared"))
        self.assertEqual(self.op.get(url).status_code, 503)
        self.assertEqual(Desktops(self.path, self.gpu).items[key]["access"], "shared")
        self.post("desktops", dict(id=key, op="stop"))
        self.assertEqual(
            self.c.get("/api/state").json()["desktops"][-1]["status"], "exited"
        )
        self.post("desktops", dict(id=key, op="start"))
        self.assertEqual(
            self.c.get("/api/state").json()["desktops"][-1]["status"], "healthy"
        )
        self.post("desktops", dict(op="stop", id="unrelated"), 400)
        self.post("desktops", dict(create, op="edit", id="main", name="main"), 400)

    def test_graphics_and_job_guard(self):
        self.post(
            "graphics",
            dict(restart=True, values=dict(node=NODE, render=True, encode=False)),
        )
        self.assertFalse(self.d.graphics()["active"]["encode"])
        with transaction(self.path) as db:
            db.execute("INSERT INTO jobs(machine,status) VALUES('pc','running')")
        self.post("desktops", dict(op="restart", id="main"), 409)
        self.post(
            "desktops",
            dict(
                op="create",
                name="bad",
                access="shared",
                options=dict(OPTIONS, image="bad"),
            ),
            400,
        )
