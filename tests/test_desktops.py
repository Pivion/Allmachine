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
    apps=[],
    packages=[],
    software=False,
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
            dict(apps=["not valid"]),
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

    def test_purge_rejects_attached_and_foreign_volumes(self):
        controller = Controller.__new__(Controller)
        controller.project = "test"
        request = dict(op="purge", id=KEY)
        with (
            patch.object(controller, "owned", return_value={KEY: {}}),
            patch("deploy.container.manager.engine") as engine,
        ):
            with self.assertRaises(ValueError):
                controller.perform(request)
            engine.assert_not_called()
        with (
            patch.object(controller, "owned", return_value={}),
            patch(
                "deploy.container.manager.engine",
                return_value=dict(Driver="local", Labels={}),
            ) as engine,
        ):
            with self.assertRaises(ValueError):
                controller.perform(request)
            engine.assert_called_once_with(
                "GET", "/volumes/test_home-" + KEY, missing=True
            )
            with self.assertRaises(ValueError):
                controller.perform(dict(request, volume="other"))
            with self.assertRaises(ValueError):
                controller.perform(dict(request, id="../dashboard-data"))

    def test_packages_have_no_apt_or_shell_syntax(self):
        for bad in [
            "--fix-broken",
            "../foo",
            "path/to/app",
            "git-",
            "curl+",
            "sed;echo",
            "a*",
            "git:amd64",
            "code=5",
            "$(id)",
            "https://example.com/",
            "foo bar",
            None,
        ]:
            with self.assertRaises(ValueError):
                self.spec(apps=[bad])
        with self.assertRaises(ValueError):
            self.spec(apps=["code", "code"])

    def test_refresh_updates_selected_once_and_runs_hermes_as_user(self):
        import json
        import os

        from deploy.container import app_setup

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            program = home / ".local/bin/hermes"
            program.parent.mkdir(parents=True)
            program.touch()
            desk = dict(user=1000, group=1000, env={}, cwd=home)
            env = dict(
                DESKTOP_UPDATE_APPS="1",
                DESKTOP_APPS=json.dumps(["chatgpt", "hermes", "firefox"]),
            )
            installed = {
                "chatgpt",
                "firefox",
                "build-essential",
                "git",
                "pkg-config",
                "libsecret-1-0",
            }
            with (
                patch.dict(os.environ, env),
                patch.object(app_setup, "MARKER", home / "marker"),
                patch.object(app_setup, "STATE", home / "state.json"),
                patch.object(app_setup, "BRIDGE", home),
                patch.object(app_setup, "report"),
                patch.object(app_setup, "installed_packages", return_value=installed),
                patch.object(app_setup, "install") as install,
                patch("subprocess.run") as run,
            ):
                app_setup.configure(desk)
                app_setup.configure(desk)
                install.assert_called_once_with({"chatgpt", "firefox"})
                self.assertEqual(len(run.call_args_list), 2)
                for call in run.call_args_list:
                    self.assertEqual(call.kwargs["user"], 1000)
                    self.assertEqual(call.args[0][0], str(program))

    def test_running_desktops_are_not_mistaken_for_the_dashboard(self):
        from deploy.container.manager import DESK, OWNER, PROJECT, SERVICE, dashboards

        compose = {PROJECT: "sample", SERVICE: "allmachine"}
        server = dict(Id="server", State="running", Labels=compose)
        found = dashboards(
            [
                server,
                # Desktops inherit the image's Compose labels.
                dict(
                    Id="desk",
                    State="running",
                    Labels={**compose, OWNER: "sample", DESK: "main"},
                ),
                dict(Id="old", State="exited", Labels=compose),
            ]
        )
        self.assertEqual(found, [server])
        self.assertEqual(dashboards([dict(Id="x", State="running", Labels=None)])[0]["Id"], "x")

    def test_container_gets_package_list_and_switch(self):
        env = self.spec(packages=["micro", "tree"], software=True)["Env"]
        self.assertIn('DESKTOP_PACKAGES=["micro", "tree"]', env)
        self.assertIn("DESKTOP_SOFTWARE=1", env)
        self.assertIn("DESKTOP_SOFTWARE=0", self.spec()["Env"])
        for bad in (["tree", "tree"], ["Tree"], ["a b"], "tree", ["x"] * 201):
            with self.assertRaises(ValueError):
                self.spec(packages=bad)
        with self.assertRaises(ValueError):
            self.spec(software=1)

    def test_added_packages_return_after_recreation(self):
        import json
        import os

        from deploy.container import app_setup

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "marker").write_text("[]")
            env = dict(
                DESKTOP_APPS="[]", DESKTOP_PACKAGES=json.dumps(["micro", "tree"])
            )
            with (
                patch.dict(os.environ, env),
                patch.object(app_setup, "MARKER", home / "marker"),
                patch.object(app_setup, "STATE", home / "state.json"),
                patch.object(app_setup, "BRIDGE", home),
                patch.object(app_setup, "report"),
                patch.object(app_setup, "installed_packages", return_value={"tree"}),
                patch.object(app_setup, "install") as install,
            ):
                os.environ.pop("DESKTOP_UPDATE_APPS", None)
                app_setup.configure({})
                install.assert_called_once_with({"micro"})
                # The dashboard reads this copy for the next recreation.
                self.assertEqual(
                    json.loads((home / "packages.json").read_text()),
                    dict(apps=[], packages=["micro", "tree"]),
                )
                # After a plain restart the lists kept in the container win
                # over the environment the container was created with.
                (home / "state.json").write_text(
                    json.dumps(dict(apps=[], packages=["tree"]))
                )
                install.reset_mock()
                app_setup.configure({})
                install.assert_not_called()
                self.assertEqual(
                    json.loads((home / "packages.json").read_text()),
                    dict(apps=[], packages=["tree"]),
                )

    def test_one_unavailable_package_does_not_stop_the_desktop(self):
        from deploy.container import app_setup

        calls = []

        def install(names):
            calls.append(set(names))
            if "gone" in names:
                raise ValueError("Package unavailable")

        with (
            patch.object(app_setup, "install", side_effect=install),
            patch.object(app_setup, "report"),
        ):
            app_setup.install_user_packages({"gone", "micro", "tree"})
        self.assertEqual(
            calls, [{"gone", "micro", "tree"}, {"gone"}, {"micro"}, {"tree"}]
        )

    def test_helper_only_changes_named_apps_and_packages(self):
        import json
        import os
        import subprocess

        from deploy.container import app_setup
        from deploy.container import software_helper as helper

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "state.json").write_text(
                json.dumps(dict(apps=["firefox", "hermes"], packages=["tree"]))
            )
            present = {"tree", "git", "firefox"}
            log = []
            with (
                patch.dict(os.environ, dict(DESKTOP_APPS="[]")),
                patch.object(app_setup, "STATE", home / "state.json"),
                patch.object(app_setup, "MARKER", home / "marker"),
                patch.object(app_setup, "BRIDGE", home),
                patch.object(app_setup, "install") as install,
                patch.object(app_setup, "run") as run,
                patch.object(helper, "installed_packages", side_effect=lambda: present),
                patch.object(
                    helper, "ubuntu_package", side_effect=lambda n: n != "missing"
                ),
                patch.object(helper, "needs_snap", side_effect=lambda n: n == "snappy"),
            ):

                def ask(**request):
                    return helper.handle(request, log.append)

                def saved():
                    return json.loads((home / "packages.json").read_text())

                for bad in (
                    dict(op="shell", packages=["tree"]),
                    dict(op="install"),
                    dict(op="install", packages=[]),
                    dict(op="install", packages=["micro; rm -rf /"]),
                    dict(op="install", packages=["micro=1.0"]),
                    dict(op="install", packages=["micro-"]),
                    dict(op="install", packages=["-o", "micro"]),
                    dict(op="install", packages=["micro"] * 2),
                    dict(op="install", packages=["p%02d" % i for i in range(21)]),
                    dict(op="install", packages=["hermes2", "git"]),
                    dict(op="install", packages=["missing"]),
                    dict(op="install", packages=["snappy"]),
                    dict(op="remove", packages=["git"]),
                    dict(op="remove", packages=["hermes"]),
                ):
                    self.assertIn("error", ask(**bad), bad)
                self.assertIn("error", helper.handle("install", log.append))
                install.assert_not_called()
                run.assert_not_called()

                # A catalog app and an Ubuntu package in one request. Each
                # lands in its own list, and both reach the dashboard.
                answer = ask(op="install", packages=["blender", "micro", "tree"])
                install.assert_called_once_with({"blender", "micro"})
                self.assertEqual(
                    answer,
                    dict(
                        ok=True,
                        apps=["blender", "firefox", "hermes"],
                        packages=["micro", "tree"],
                    ),
                )
                self.assertEqual(saved()["apps"], ["blender", "firefox", "hermes"])
                self.assertEqual(
                    json.loads((home / "marker").read_text()),
                    ["blender", "firefox", "hermes"],
                )
                present.update({"micro", "blender"})

                install.reset_mock()
                install.side_effect = subprocess.CalledProcessError(100, "apt-get")
                self.assertIn("error", ask(op="install", packages=["htop2"]))
                self.assertEqual(saved()["packages"], ["micro", "tree"])
                self.assertIsNone(app_setup.OUTPUT)
                install.side_effect = None

                install.reset_mock()
                ask(op="update")
                install.assert_called_once_with({"blender", "firefox", "micro", "tree"})

                self.assertEqual(
                    ask(op="remove", packages=["firefox", "tree"]),
                    dict(ok=True, apps=["blender", "hermes"], packages=["micro"]),
                )
                run.assert_called_once_with("dpkg", "--remove", "firefox", "tree")
                listed = ask(op="list")
                self.assertEqual(listed["apps"], ["blender", "hermes"])
                self.assertEqual(listed["catalog"]["blender"], "Blender")

    def test_app_plan_only_removes_desktop_apps(self):
        from deploy.container.app_setup import plan

        installed = {
            "google-chrome-stable",
            "git",
            "firefox",
            "chatgpt",
            "bash",
            "python3",
            "libc6",
        }
        remove, missing = plan(["firefox", "code", "micro"], installed)
        self.assertEqual(remove, {"google-chrome-stable", "chatgpt"})
        self.assertEqual(missing, {"code", "micro"})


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
            if request["op"] in ("delete", "purge"):
                self.running.pop(request["id"], None)
                return {}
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

    def test_dashboard_mirrors_what_the_desktop_installed(self):
        import json

        from allmachine import desktops

        create = dict(op="create", name="QA", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]

        def options():
            return self.d.items[key]["options"]

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            desktops, "BUS", Path(tmp)
        ):
            report = Path(tmp) / key / "packages.json"
            report.parent.mkdir()
            report.write_text(
                json.dumps(dict(apps=["blender"], packages=["micro", "tree"]))
            )
            # Ignored until an administrator allows installs in this desktop.
            self.d.collect_packages()
            self.assertEqual((options()["apps"], options()["packages"]), ([], []))
            allowed = dict(OPTIONS, software=True)
            edit = dict(create, op="edit", id=key, options=allowed)
            self.post("desktops", edit)
            calls = len(self.running)
            self.d.collect_packages()
            self.assertEqual(options()["apps"], ["blender"])
            self.assertEqual(options()["packages"], ["micro", "tree"])
            self.assertEqual(len(self.running), calls)
            stored = Desktops(self.path, self.gpu).items[key]["options"]
            self.assertEqual(stored["apps"], ["blender"])
            self.assertEqual(stored["packages"], ["micro", "tree"])
            for bad in (
                dict(apps=["blender"], packages=["micro; id"]),
                dict(apps=["not-in-the-catalog"], packages=[]),
                dict(apps=["blender"]),
                ["micro"],
                "text",
            ):
                report.write_text(json.dumps(bad))
                self.d.collect_packages()
                self.assertEqual(options()["apps"], ["blender"])
                self.assertEqual(options()["packages"], ["micro", "tree"])
            # Removing an app inside the desktop removes it here too.
            report.write_text(json.dumps(dict(apps=[], packages=["tree"])))
            self.d.collect_packages()
            self.assertEqual((options()["apps"], options()["packages"]), ([], ["tree"]))
            report.unlink()
            # The dashboard can drop added packages but never add one of its own.
            self.post(
                "desktops",
                dict(edit, options=dict(allowed, packages=["tree", "netcat-openbsd"])),
            )
            self.assertEqual(options()["packages"], ["tree"])
            self.post("desktops", dict(edit, options=dict(allowed, packages=[])))
            self.assertEqual(options()["packages"], [])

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

    def test_only_admin_can_update_current_choices(self):
        body = dict(op="update-apps", id="main")
        self.post("desktops", body, 403, self.op)
        with patch.object(self.d, "call", wraps=self.d.call) as manager:
            self.post("desktops", body)
            manager.assert_any_call(
                dict(**body, options=self.d.items["main"]["options"])
            )
        self.assertTrue(self.d.items["main"]["apps_checked"])
        with patch.object(self.d, "check_jobs", side_effect=ValueError("Busy")):
            self.post("desktops", body, 400)
        with patch.object(self.d, "call", side_effect=ValueError("Failed")):
            self.post("desktops", body, 400)

    def test_catalog_persistence_permissions_and_recreate(self):
        app = dict(op="add-app", name="Micro editor", package="micro")
        self.post("desktops", app, 403, self.op)
        with patch("allmachine.applications.ubuntu_package", return_value=False):
            self.post("desktops", app, 400)
        with patch("allmachine.applications.ubuntu_package", return_value=True):
            self.post("desktops", app)
            self.post("desktops", app, 400)
        prefs = self.c.get("/api/settings").json()["desktops"]
        self.assertIn("micro", [x["id"] for x in prefs["catalog"]["entries"]])
        self.assertIn("google-chrome-stable", prefs["catalog"]["defaults"])
        create = dict(
            op="create",
            access="admin",
            name="Dev",
            options=dict(OPTIONS, apps=["micro", "code", "firefox"]),
        )
        key = self.post("desktops", create).json()["id"]
        self.assertIn(
            "micro", Desktops(self.path, self.gpu).items[key]["options"]["apps"]
        )
        recreate = dict(
            create,
            id=key,
            op="recreate",
            options=dict(OPTIONS, apps=["google-chrome-stable", "chatgpt"]),
        )
        with patch.object(self.d, "call", wraps=self.d.call) as manager:
            self.post("desktops", recreate)
            self.assertTrue(
                any(c.args[0]["op"] == "apply" for c in manager.call_args_list)
            )
        self.assertNotIn("micro", self.d.items[key]["options"]["apps"])
        self.assertIn("chatgpt", self.d.items[key]["options"]["apps"])
        self.post(
            "desktops",
            dict(recreate, options=dict(OPTIONS, apps=["unknown-package"])),
            400,
        )

    def test_base_packages_do_not_exhaust_selection_limit(self):
        from allmachine.applications import MAX_APPS

        catalog = self.d.catalog
        required = {f"base{i}" for i in range(MAX_APPS + 1)}
        catalog.pinned.update(required)
        opts = catalog.options(dict(OPTIONS, apps=[*required, "chatgpt"]))
        self.assertEqual(opts["apps"], ["chatgpt"])
        visible = self.d.visible({"role": "admin"}, admin=True)
        self.assertTrue(required.issubset(visible[0]["options"]["apps"]))
        self.assertFalse(required.intersection(self.d.items["main"]["options"]["apps"]))

    def test_failed_first_install_can_be_fixed(self):
        from starlette.exceptions import HTTPException

        create = dict(op="create", access="admin", name="Retry", options=OPTIONS)

        def fail_start(request):
            if request["op"] == "list":
                return {}
            raise HTTPException(409, "Installation failed.")

        with patch.object(self.d, "call", side_effect=fail_start):
            self.post("desktops", create, 409)
        saved = Desktops(self.path, self.gpu).items
        key = next(k for k in saved if k != "main")
        self.assertTrue(saved[key]["stopped"])
        self.assertEqual(saved[key]["name"], "Retry")
        self.post("desktops", dict(create, op="recreate", id=key))
        self.assertIn(key, self.running)
        self.assertFalse(self.d.items[key]["stopped"])

    def test_delete_while_busy_and_permanent_confirmation(self):
        delete = dict(op="delete", id="main", confirm="Agent desktop")
        self.post("desktops", delete, 403, self.op)
        self.post("desktops", dict(delete, permanent="true"), 400)
        self.post("desktops", dict(delete, permanent=True, confirm="different"), 400)
        with transaction(self.path) as db:
            db.execute("INSERT INTO jobs(machine,status) VALUES('pc','running')")
        self.post("desktops", delete, 409)
        self.assertFalse(self.d.items["main"].get("deleted"))

    def test_delete_restore_and_permanently_remove(self):
        other = self.post(
            "desktops", dict(op="create", name="Lab", access="admin", options=OPTIONS)
        ).json()["id"]
        delete = dict(op="delete", id="main", confirm="Agent desktop")
        self.post("desktops", delete)
        self.assertTrue(Desktops(self.path, self.gpu).items["main"]["deleted"])
        self.assertFalse(self.d.allowed("main", self.creds))
        self.assertIsNone(self.c.get("/api/settings").json()["graphics"])
        self.assertEqual(
            self.c.get("/api/state").json()["desktop"], "/desktop-" + other + "/"
        )
        self.assertIsNone(self.op.get("/api/state").json()["desktop"])
        self.assertEqual(self.c.get("/desktop/asset").status_code, 403)
        self.post("desktops", dict(op="start", id="main"), 400)
        self.post("desktops", dict(op="restore", id="main"))
        self.assertEqual(self.c.get("/api/state").json()["desktop"], "/desktop/")
        self.post("desktops", delete)
        self.post("desktops", dict(delete, op="purge"), 400)
        self.post("desktops", dict(delete, op="purge", permanent=True))
        self.assertNotIn("main", self.d.items)
        self.post(
            "desktops", dict(op="delete", id=other, confirm="Lab", permanent=True)
        )
        self.assertFalse(self.c.get("/api/settings").json()["desktops"]["homes"])
        self.assertEqual(Desktops(self.path, self.gpu).items, {})
        self.assertIsNone(self.c.get("/api/state").json()["desktop"])

    def test_old_hermes_option_migrates_with_existing_apps(self):
        import json

        with transaction(self.path) as db:
            old = dict(self.d.items["main"])
            old["options"] = dict(OPTIONS, hermes=False)
            old["options"].pop("apps")
            db.execute(
                "UPDATE preferences SET value=? WHERE name='desktops'",
                (json.dumps({"main": old}),),
            )
        apps = Desktops(self.path, self.gpu, bundled=True).items["main"]["options"][
            "apps"
        ]
        self.assertIn("chatgpt", apps)
        self.assertIn("claude-desktop", apps)
        self.assertNotIn("hermes", apps)
