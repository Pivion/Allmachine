"""Desktop provisioning crosses an explicit dashboard / Docker trust boundary."""

import subprocess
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
    control="off",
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
                # Not those of the desktop the tests run in.
                DESKTOP_PACKAGES="[]",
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

    def test_a_desktop_has_the_clock_of_the_server(self):
        import os

        from deploy.container import app_setup

        self.assertFalse([e for e in self.spec()["Env"] if e.startswith("TZ=")])
        for zone, passed in (("Europe/Vilnius", True), ("../../etc/passwd", False), ("", False), ("a b", False)):
            server = dict(self.server, Config=dict(self.server["Config"], Env=[*self.server["Config"]["Env"], "TZ=" + zone]))
            with patch.object(self, "server", server):
                self.assertEqual("TZ=" + zone in self.spec()["Env"], passed, zone)
        with tempfile.TemporaryDirectory() as tmp:
            etc, zones = Path(tmp) / "etc", Path(tmp) / "zones"
            (zones / "Europe").mkdir(parents=True)
            etc.mkdir()
            (zones / "Europe/Vilnius").write_text("zone")
            (Path(tmp) / "secret").write_text("no zone")
            (etc / "localtime").symlink_to(zones / "UTC")
            with patch.object(app_setup, "ZONES", zones), patch.object(app_setup, "CLOCK", etc / "localtime"):
                for zone in ("", "Mars/Base", "../secret", "/etc/passwd", "Europe"):
                    with patch.dict(os.environ, TZ=zone):
                        app_setup.set_clock()
                    self.assertEqual(os.readlink(etc / "localtime"), str(zones / "UTC"), zone)
                for _ in range(2):
                    with patch.dict(os.environ, TZ="Europe/Vilnius"):
                        app_setup.set_clock()
                self.assertEqual((etc / "localtime").read_text(), "zone")
                self.assertEqual((etc / "timezone").read_text(), "Europe/Vilnius\n")
                self.assertEqual(sorted(p.name for p in etc.iterdir()), ["localtime", "timezone"])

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
        # A desktop that has Chrome keeps it: it is fetched where the image has none.
        self.assertEqual(plan(["google-chrome-stable"], {"bash"}), (set(), {"google-chrome-stable"}))

    def test_a_fresh_chrome_is_fitted_to_the_desktop_once(self):
        from deploy.container import app_setup

        with tempfile.TemporaryDirectory() as tmp:
            launcher, flags = Path(tmp) / "google-chrome", Path(tmp) / "flags.sh"
            flags.write_text("SELKIES_CHROME_FLAGS=(--one --two)\n")
            (Path(tmp) / "chrome").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            (Path(tmp) / "chrome").chmod(0o755)
            launcher.write_text('#!/bin/bash\nHERE="`dirname "$0"`"\nexec -a "$0" "$HERE/chrome" "$@"\n')
            launcher.chmod(0o755)
            with patch.object(app_setup, "CHROME", launcher), patch.object(app_setup, "CHROME_FLAGS", flags):
                app_setup.fit_chrome()
                fitted = launcher.read_text()
                app_setup.fit_chrome()
                self.assertEqual(launcher.read_text(), fitted)
                said = subprocess.run([launcher, "a page"], capture_output=True, text=True, check=True).stdout
                self.assertEqual(said.split("\n"), ["--one", "--two", "a page", ""])
                # One that Google changed is left as it is.
                launcher.write_text("exec something else\n")
                app_setup.fit_chrome()
                self.assertEqual(launcher.read_text(), "exec something else\n")
                launcher.unlink()
                app_setup.fit_chrome()


def asyncio_status(channel, key, request):
    import asyncio

    return asyncio.run(channel.handle(key, request))["status"]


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
            if request["op"] == "abilities":
                return dict(update=False, deploy=False)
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

    def control(self, key, **request):
        import asyncio

        return asyncio.run(self.app.state.control.handle(key, request))

    def give(self, key, level, name="QA"):
        self.post(
            "desktops",
            dict(
                op="edit",
                id=key,
                name=name,
                access="admin",
                options=dict(self.d.items[key]["options"], control=level),
                authorize=self.creds["password"],
            ),
        )

    def test_raising_privileges_needs_the_administrators_password(self):
        secret = self.creds["password"]
        create = dict(op="create", name="QA", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        raised = dict(
            op="edit",
            id=key,
            name="QA",
            access="admin",
            options=dict(OPTIONS, control="admin"),
        )
        # Without the password the dashboard is told to ask for it.
        self.assertIn("password", self.post("desktops", raised, 428).text)
        self.post("desktops", dict(raised, authorize="not-the-password"), 403)
        self.assertEqual(self.d.items[key]["options"]["control"], "off")
        self.post("desktops", dict(raised, authorize=secret))
        self.assertEqual(self.d.items[key]["options"]["control"], "admin")
        # Keeping or lowering a level asks for nothing, and neither does a
        # new desktop without control.
        self.post("desktops", raised)
        self.post("desktops", dict(raised, options=dict(OPTIONS, control="read")))
        with_control = dict(create, name="More", options=dict(OPTIONS, control="read"))
        self.post("desktops", with_control, 428)
        # Making an administrator, promoting to one and resetting one.
        person = dict(name="second", password="another-test-password")
        self.post("manage", dict(person, op="create", role="admin"), 428)
        self.post(
            "manage", dict(person, op="create", role="admin", authorize="wrong"), 403
        )
        self.post("manage", dict(person, op="create", role="viewer"))
        promote = dict(op="role", name="second", role="admin")
        self.post("manage", promote, 428)
        self.post("manage", dict(promote, authorize=secret))
        self.post("manage", dict(person, op="reset"), 428)
        self.post("manage", dict(person, op="reset", authorize=secret))
        self.post("manage", dict(op="role", name="second", role="viewer"))
        self.post("manage", dict(person, op="reset"))
        # A cloud desktop's service account has no password to give.
        self.give(key, "admin")
        made = self.control(
            key,
            method="POST",
            action="manage",
            body=dict(person, name="third", op="create", role="admin", authorize=secret),
        )
        self.assertEqual(made["status"], 403, made)
        from allmachine.accounts import Accounts

        names = [u["name"] for u in Accounts(self.path).users()]
        self.assertNotIn("third", names)

    def test_proxmox_is_connected_by_an_administrator_and_used_within_a_desktops_grants(self):
        from tests.test_proxmox import SECRET, TOKEN, Stand

        stand, pve = Stand(), self.app.state.proxmox
        mark = "AB:" * 31 + "AB"

        class Fake:
            def __init__(self, *args):
                pass

            def trusted(self):
                return False

            def presented(self):
                return mark

            def request(self, *args, **kwargs):
                return stand.request(*args, **kwargs)

        pve.connect = Fake
        secret = self.creds["password"]
        host = dict(
            op="configure", name="lab", url="https://pve.lan:8006", token=TOKEN, secret=SECRET,
            fingerprint=mark, storage="local-lvm",
        )  # fmt: skip
        self.post("proxmox", host, 403, self.op)
        # Looking at the certificate asks for nothing; storing a token does.
        self.assertEqual(
            self.post("proxmox", dict(op="probe", url=host["url"])).json(),
            dict(trusted=False, fingerprint=mark),
        )
        self.post("proxmox", host, 428)
        self.post("proxmox", dict(host, authorize="not-the-password"), 403)
        saved = self.post("proxmox", dict(host, authorize=secret))
        self.assertEqual([h["name"] for h in saved.json()["hosts"]], ["lab"])
        shown = self.c.get("/api/settings")
        self.assertEqual(shown.json()["proxmox"]["hosts"][0]["token"], TOKEN)
        for reply in (saved, shown):
            self.assertNotIn(SECRET, reply.text)
        create = dict(op="create", name="QA", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        other = self.post("desktops", dict(create, name="Other")).json()["id"]
        # An administrator on the dashboard can do everything the token can.
        self.assertEqual(len(self.post("proxmox", dict(op="list")).json()["guests"]), 3)
        asked = dict(op="proxmox", body=dict(op="list"))
        self.assertEqual(self.control(key, **asked)["status"], 403)
        grant = dict(op="grant", host="lab", desktop=key, permissions=["view", "power"])
        self.post("proxmox", grant, 428)
        self.post("proxmox", dict(grant, authorize=secret))
        # Taking away asks for nothing; adding again does.
        self.post("proxmox", dict(grant, permissions=["view"]))
        self.post("proxmox", dict(grant, permissions=["view", "delete"]), 428)
        self.post("proxmox", dict(grant, permissions=["view", "power"], authorize=secret))
        # The desktop reaches Proxmox with the control level still off.
        self.assertEqual(self.d.items[key]["options"]["control"], "off")
        self.assertIn(key, self.app.state.control.changed())
        listed = self.control(key, **asked)
        self.assertEqual((listed["status"], len(listed["data"]["guests"])), (200, 3))
        self.assertEqual(self.control(other, **asked)["status"], 403)
        for body, status in (
            (dict(op="start", id=100), 403),
            (dict(op="create", kind="vm", name="x-1", template=9000, cores=1, memory=512), 403),
            (dict(op="grant", host="lab", desktop=key, permissions=list(pve.public()["permissions"])), 400),
            (dict(op="configure", url="https://evil.example:8006"), 400),
            ("list", 400),
        ):
            self.assertEqual(self.control(key, op="proxmox", body=body)["status"], status, body)
        self.assertEqual(pve.grants(key), dict(lab=["view", "power"]))
        self.assertEqual(self.control(key, method="GET", action="state")["status"], 403)
        log = [(e["action"], e["status"]) for e in self.app.state.control.recent()]
        self.assertIn(("proxmox start 100", 403), log)
        self.assertNotIn(("proxmox list", 200), log)
        # Registration hands out a command that works once and needs no typing.
        self.post(
            "proxmox",
            dict(grant, permissions=["view", "register", "existing"], authorize=secret),
        )
        made = self.control(
            key, op="proxmox", body=dict(op="register", id=100, deliver="command", user="dev")
        )
        self.assertEqual(made["status"], 200, made)
        ticket = made["data"]["registration"]
        self.assertEqual(ticket["machine"], "web")
        token = ticket["command"].split("Allmachine-Install ")[1].split("'")[0]
        fresh = TestClient(self.app, base_url=URL)
        self.addCleanup(fresh.close)
        headers = {"authorization": "Allmachine-Install " + token}
        script = fresh.get("/api/install", headers=headers)
        self.assertEqual(script.status_code, 200, script.text[:200])
        self.assertIn("client.pyz install --profile setup.json --approved", script.text)
        self.assertEqual(fresh.get("/api/install", headers=headers).status_code, 403)
        refused = self.control(key, op="proxmox", body=dict(op="register", id=100, user="root"))
        self.assertEqual(refused["status"], 400)
        # With the guest agent the dashboard runs it inside the virtual machine.
        done = self.control(key, op="proxmox", body=dict(op="register", id=100))
        self.assertEqual(done["data"]["registration"], dict(machine="web", registered=True))
        ran = stand.execs[7]
        self.assertEqual(ran["command"], ["sh"])
        self.assertIn("u=ubuntu", ran["input-data"])
        self.assertIn("Allmachine-Install ", ran["input-data"])
        # A disconnect takes every desktop's permissions with it.
        self.post("proxmox", dict(op="disconnect", name="lab"), 428)
        self.post("proxmox", dict(op="disconnect", name="lab", authorize=secret))
        self.assertEqual(self.control(key, **asked)["status"], 403)

    def test_control_levels_limit_what_a_desktop_can_do(self):
        from allmachine import control

        self.assertEqual(control.allowed("off"), frozenset())
        levels = [control.allowed(level) for level in control.ORDER]
        for lower, higher in zip(levels, levels[1:], strict=False):
            self.assertLessEqual(lower, higher)
        self.assertNotIn(("POST", "desktops"), control.allowed("read"))
        self.assertNotIn(("POST", "manage"), control.allowed("machines"))
        self.assertIn(("POST", "manage"), control.allowed("admin"))
        for never in ("login", "setup", "password", "logout", "worker", "install-link"):
            self.assertNotIn(("POST", never), control.allowed("development"))

        create = dict(op="create", name="QA", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        # Off by default: nothing is answered.
        self.assertEqual(self.control(key, method="GET", action="state")["status"], 403)
        self.assertEqual(self.control(key, op="level")["status"], 403)

        self.give(key, "read")
        self.assertEqual(self.control(key, op="level")["data"]["level"], "read")
        seen = self.control(key, method="GET", action="settings")
        self.assertEqual(seen["status"], 200)
        self.assertEqual(
            [d["name"] for d in seen["data"]["desktops"]["items"]][-1], "QA"
        )
        refused = self.control(
            key, method="POST", action="desktops", body=dict(op="stop", id=key)
        )
        self.assertEqual(refused["status"], 403)
        self.assertEqual(self.control(key, op="session")["status"], 403)
        for bad in (None, [], dict(method="GET"), dict(method="DELETE", action="state")):
            self.assertIn(
                asyncio_status(self.app.state.control, key, bad), (400, 403)
            )

        self.give(key, "desktops")
        made = self.control(
            key,
            method="POST",
            action="desktops",
            body=dict(
                op="create",
                name="Second",
                access="admin",
                # A desktop can never hand out control, to itself or another.
                options=dict(OPTIONS, control="development"),
            ),
        )
        self.assertEqual(made["status"], 200, made)
        second = made["data"]["id"]
        self.assertEqual(self.d.items[second]["options"]["control"], "off")
        raised = self.control(
            key,
            method="POST",
            action="desktops",
            body=dict(
                op="edit",
                id=key,
                name="QA",
                access="admin",
                options=dict(self.d.items[key]["options"], control="development"),
            ),
        )
        self.assertEqual(raised["status"], 200, raised)
        self.assertEqual(self.d.items[key]["options"]["control"], "desktops")
        for body in (
            dict(op="purge", id=second),
            dict(op="delete", id=second, confirm="Second", permanent=True),
        ):
            gone = self.control(key, method="POST", action="desktops", body=body)
            self.assertEqual(gone["status"], 403)
        self.assertIn(second, self.d.items)
        users = self.control(
            key,
            method="POST",
            action="manage",
            body=dict(op="create", name="intruder", role="admin", password="x" * 14),
        )
        self.assertEqual(users["status"], 403)
        # Changes are recorded for the dashboard; the service account is not
        # listed among the people who can sign in.
        settings = self.c.get("/api/settings").json()
        self.assertEqual(
            [e["action"] for e in settings["control_log"]][:2],
            ["desktops edit", "desktops create"],
        )
        self.assertEqual(
            sorted(u["name"] for u in settings["users"]), ["operator", "owner"]
        )

    def test_lower_level_cannot_reach_a_desktop_trusted_with_more(self):
        make = dict(op="create", name="Low", access="shared", options=OPTIONS)
        low = self.post("desktops", make).json()["id"]
        high = self.post("desktops", dict(make, name="High", access="admin")).json()["id"]
        self.give(low, "desktops", "Low")
        self.give(high, "development", "High")
        target = self.d.items[high]
        for body in (
            # Opening it to everyone with desktop access, with nothing else changed.
            dict(op="edit", id=high, name="High", access="shared", options=target["options"]),
            dict(op="recreate", id=high, name="High", access="shared", options=target["options"]),
            dict(op="stop", id=high),
            dict(op="restart", id=high),
            dict(op="delete", id=high, confirm="High"),
        ):
            reply = self.control(low, method="POST", action="desktops", body=body)
            self.assertEqual(reply["status"], 403, body)
        self.assertEqual(self.d.items[high]["access"], "admin")
        self.assertEqual(self.d.items[high]["options"]["control"], "development")
        # It cannot widen who may open itself either, since it has control.
        own = self.d.items[low]
        self.post("desktops", dict(op="edit", id=low, name="Low", access="admin", options=own["options"]))
        widened = self.control(
            low,
            method="POST",
            action="desktops",
            body=dict(op="edit", id=low, name="Low", access="shared", options=own["options"]),
        )
        self.assertEqual(widened["status"], 200, widened)
        self.assertEqual(self.d.items[low]["access"], "admin")
        # A desktop without control can still be managed, including who opens it.
        plain = self.post("desktops", dict(make, name="Plain", access="admin")).json()["id"]
        opened = self.control(
            low,
            method="POST",
            action="desktops",
            body=dict(op="edit", id=plain, name="Plain", access="shared", options=OPTIONS),
        )
        self.assertEqual(opened["status"], 200, opened)
        self.assertEqual(self.d.items[plain]["access"], "shared")

    def test_lower_level_cannot_reach_one_with_more_by_another_action(self):
        # Graphics recreate the default desktop, and a default machine decides
        # where its agents' commands run.
        make = dict(op="create", name="Low", access="shared", options=dict(OPTIONS, workspace=True))
        low = self.post("desktops", make).json()["id"]
        main = self.d.items["main"]
        self.post("desktops", dict(
            op="edit", id="main", name=main["name"], access=main["access"],
            options=dict(main["options"], control="development"), authorize=self.creds["password"],
        ))  # fmt: skip
        body = dict(restart=True, values=dict(node=NODE, render=True, encode=False))
        before = dict(self.d.items["main"]["options"])
        self.give(low, "admin", "Low")
        reply = self.control(low, method="POST", action="graphics", body=body)
        self.assertEqual((reply["status"], self.d.items["main"]["options"]), (403, before), reply)
        with patch.object(self.app.state.queue.agents, "choose", return_value={}) as choose:
            aim = dict(machine="pc", desktop_id="main")
            self.assertEqual(self.control(low, method="POST", action="work-target", body=aim)["status"], 403)
            choose.assert_not_called()
            own = self.control(low, method="POST", action="work-target", body=dict(aim, desktop_id=low))
            self.assertEqual(own["status"], 200, own)
        # With as much as the other has, it may.
        self.give(low, "development", "Low")
        self.assertEqual(self.control(low, method="POST", action="graphics", body=body)["status"], 200)

    def test_limits_are_judged_on_the_state_the_change_is_made_to(self):
        # A request checked a moment before an administrator lowered the
        # desktop's level must not be applied with the level it had then.
        make = dict(op="create", name="Low", access="admin", options=OPTIONS)
        low = self.post("desktops", make).json()["id"]
        other = self.post("desktops", dict(make, name="Other")).json()["id"]
        self.give(low, "desktops", "Low")
        self.give(other, "admin", "Other")
        seen = {}

        def limit(request, items):
            seen["level"] = items[low]["options"]["control"]
            from allmachine.control import guard

            return guard(request, items, seen["level"])

        with self.assertRaises(PermissionError):
            self.d.change(dict(op="stop", id=other), limit)
        self.assertEqual(seen["level"], "desktops")
        self.assertEqual(self.d.items[other]["options"]["control"], "admin")

    def test_bridge_files_are_not_followed_or_waited_on(self):
        import os

        from allmachine import desktop_spec

        folder = Path(self.path).parent / "bridge"
        folder.mkdir()
        secret = folder / "secret"
        secret.write_text("accounts")
        target = folder / "password"
        target.symlink_to(secret)
        with self.assertRaises(OSError):
            desktop_spec.read_small(target, 64)
        target.unlink()
        os.mkfifo(target)
        with self.assertRaises(OSError):
            desktop_spec.read_small(target, 64)
        target.unlink()
        with target.open("wb") as out:
            out.truncate(1 << 34)
        self.assertEqual(len(desktop_spec.read_small(target, 64)), 64)
        target.unlink()
        target.write_text("hunter")
        self.assertEqual(desktop_spec.read_small(target, 64), "hunter")

    def test_a_deleted_desktop_does_not_keep_its_control_level(self):
        make = dict(op="create", name="Gone", access="admin", options=OPTIONS)
        key = self.post("desktops", make).json()["id"]
        self.give(key, "admin", "Gone")
        self.post("desktops", dict(op="delete", id=key, confirm="Gone"))
        self.assertEqual(self.d.items[key]["options"]["control"], "off")
        self.post("desktops", dict(op="restore", id=key))
        self.assertEqual(self.d.items[key]["options"]["control"], "off")

    def test_the_development_level_takes_every_step_that_asks_for_a_password(self):
        """By design: that level can do anything. No other level gets any of it."""
        make = dict(op="create", name="Dev", access="admin", options=OPTIONS)
        key = self.post("desktops", make).json()["id"]
        other = self.post("desktops", dict(make, name="Other")).json()["id"]
        item = self.d.items[other]
        steps = [
            ("desktops", dict(op="edit", id=other, name="Other", access="admin", options=dict(item["options"], control="admin"))),
            ("manage", dict(op="create", name="second-admin", role="admin", password="a long enough password")),
            ("nfs", dict(op="attach", id="media", server="nas.lan", export="/tank")),
            ("proxmox", dict(op="disconnect", name="none")),
            ("homeassistant", dict(op="configure", url="http://127.0.0.1:9", token="t" * 30)),
            ("gotify", dict(op="disconnect")),
            ("apps", dict(op="configure", enabled=True, publishers=[])),
        ]

        def tried():
            self.app.state.control.changed()
            return {name: self.control(key, method="POST", action=name, body=body) for name, body in steps}

        for level in ("read", "desktops", "machines", "admin"):
            self.give(key, level, "Dev")
            for name, reply in tried().items():
                if name == "desktops" and level != "read":
                    # Changed otherwise, with its control left as it was.
                    self.assertEqual(reply["status"], 200)
                else:
                    self.assertIn(reply["status"], (403, 428), (level, name, reply))
            self.assertEqual(self.d.items[other]["options"]["control"], "off")
        self.assertNotIn("second-admin", str(self.c.get("/api/settings").json()["users"]))
        self.give(key, "development", "Dev")
        for name, reply in tried().items():
            self.assertNotIn(reply["status"], (403, 428), (name, reply))
        self.assertEqual(self.d.items[other]["options"]["control"], "admin")
        self.assertIn("second-admin", str(self.c.get("/api/settings").json()["users"]))
        log = [one["action"] for one in self.app.state.control.recent()]
        for name in ("desktops edit", "manage create", "homeassistant configure", "gotify disconnect"):
            self.assertIn(name, log)
        # It ends with the level, not with the session.
        self.give(key, "admin", "Dev")
        reset = dict(op="reset", name="second-admin", password="another long password")
        self.assertEqual(self.control(key, method="POST", action="manage", body=reset)["status"], 403)

    def test_a_development_web_session_raises_control_but_deletes_no_home(self):
        make = dict(op="create", name="Dev", access="admin", options=OPTIONS)
        key = self.post("desktops", make).json()["id"]
        other = self.post("desktops", dict(make, name="Other")).json()["id"]
        self.give(key, "development", "Dev")
        self.app.state.control.changed()
        url = self.control(key, op="session")["data"]["url"]
        browser = TestClient(self.app, base_url=URL, follow_redirects=False)
        self.addCleanup(browser.close)
        self.assertEqual(browser.get(url).status_code, 303)
        raised = dict(self.d.items[other]["options"], control="development")
        self.post(
            "desktops",
            dict(op="edit", id=other, name="Other", access="admin", options=raised),
            client=browser,
        )
        self.assertEqual(self.d.items[other]["options"]["control"], "development")
        self.post("desktops", dict(op="delete", id=other, confirm="Other"), client=browser)
        for body in (
            dict(op="purge", id=other, confirm="Other", permanent=True),
            dict(op="delete", id=key, confirm="Dev", permanent=True),
        ):
            self.post("desktops", body, 403, browser)
        self.assertIn(other, self.d.items)

    def test_development_level_issues_a_single_use_web_session(self):
        create = dict(op="create", name="Dev", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        channel = self.app.state.control
        self.give(key, "admin", "Dev")
        self.assertEqual(self.control(key, op="session")["status"], 403)
        self.give(key, "development", "Dev")
        channel.changed()
        url = self.control(key, op="session")["data"]["url"]
        self.assertTrue(url.startswith(URL + "/api/control-login?ticket="))
        browser = TestClient(self.app, base_url=URL, follow_redirects=False)
        self.addCleanup(browser.close)
        self.assertEqual(browser.get("/api/state").status_code, 401)
        opened = browser.get(url)
        self.assertEqual(opened.status_code, 303)
        state = browser.get("/api/state").json()
        self.assertEqual(state["me"], dict(name="desktop:" + key, role="admin"))
        # The link works once, and a wrong one never does.
        other = TestClient(self.app, base_url=URL, follow_redirects=False)
        self.addCleanup(other.close)
        self.assertEqual(other.get(url).status_code, 403)
        self.assertEqual(
            other.get(URL + "/api/control-login?ticket=guess").status_code, 403
        )
        # Lowering the level ends the web session with it.
        self.give(key, "read", "Dev")
        for changed in channel.changed():
            channel.forget(changed)
        self.assertEqual(browser.get("/api/state").status_code, 401)
        # A link issued earlier is useless once the level is lower.
        self.give(key, "development", "Dev")
        late = self.control(key, op="session")["data"]["url"]
        self.give(key, "admin", "Dev")
        self.assertEqual(other.get(late).status_code, 403)

    def test_update_button_needs_admin_host_opt_in_and_a_checked_release(self):
        from allmachine import selfupdate
        from tests.test_server_update import PUBLIC, signed

        sent = []

        def manager(request):
            sent.append(request)
            return dict(update=False, deploy=False) if request["op"] == "abilities" else {}

        with (
            patch.object(self.d, "call", side_effect=manager),
            patch.object(selfupdate, "UPDATE_KEYS", (PUBLIC,)),
            patch.object(selfupdate, "fetch", return_value=signed()),
        ):
            self.post("server-update", dict(op="check"), 403, self.op)
            seen = self.post("server-update", dict(op="check")).json()
            self.assertEqual(seen["available"]["version"], "99.0.0")
            self.assertFalse(seen["enabled"])
            refused = self.post(
                "server-update", dict(op="install", version="99.0.0"), 400
            )
            self.assertIn("SELF_UPDATE", refused.text)
            # The host's switches are asked once, and nothing was installed.
            self.assertEqual([r["op"] for r in sent], ["abilities"])
        self.assertEqual(
            self.c.get("/api/settings").json()["server_update"]["channel"], "stable"
        )

    def test_nfs_shares_are_attached_by_administrators_through_the_manager(self):
        sent = []
        host = dict(update=False, deploy=False, single=True, warnings=[], nfs=True, shares=[])

        def manager(request):
            sent.append(request)
            return dict(host) if request["op"] == "abilities" else {}

        share = dict(op="attach", id="media", server="nas.lan", export="/tank/projects")
        with patch.object(self.d, "call", side_effect=manager):
            self.post("nfs", share, 403, self.op)
            self.post("nfs", share, 428)
            share["authorize"] = self.creds["password"]
            self.post("nfs", dict(op="mount", id="media"), 400)
            reply = self.post("nfs", share).json()
            self.assertEqual(
                sent[-2],
                dict(op="nfs-attach", id="media", server="nas.lan", export="/tank/projects"),
            )
            self.assertTrue(reply["nfs"])
            self.assertNotIn("until", reply)
            self.assertEqual(self.c.get("/api/settings").json()["host"]["single"], True)
            # A share that a project location uses cannot be pulled out from under it.
            storage = self.app.state.queue.storage
            with patch.object(
                storage, "locations", [dict(kind="nas/media", folder="", name="Media")]
            ):
                self.post("nfs", dict(op="detach", id="media"), 409)
            self.post("nfs", dict(op="detach", id="media"))
            self.assertEqual(sent[-2], dict(op="nfs-detach", id="media"))

    def test_only_a_development_desktop_can_ask_for_a_deployment(self):
        create = dict(op="create", name="Dev", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        sent = []
        commit = "c" * 40
        with patch.object(self.d, "call", side_effect=lambda r: sent.append(r) or {}):
            self.give(key, "admin", "Dev")
            for op in ("deploy", "deploy-status"):
                self.assertEqual(self.control(key, op=op, commit=commit)["status"], 403)
            self.assertEqual([r for r in sent if r.get("op") == "deploy"], [])
            self.give(key, "development", "Dev")
            self.assertEqual(
                self.control(key, op="deploy-status")["data"]["state"], "none"
            )
            started = self.control(key, op="deploy", commit=commit)
            self.assertEqual(started, dict(status=200, data=dict(started=True)))
            self.assertEqual(sent[-1], dict(op="deploy", commit=commit))
            self.assertEqual(
                self.c.get("/api/settings").json()["control_log"][0]["action"],
                "deploy cccccccccccc",
            )
            # Never while a job is running on a registered machine.
            with transaction(self.path) as db:
                db.execute(
                    "INSERT INTO jobs(machine,project,task,status,created,updated)"
                    " VALUES('m','','t','running',0,0)"
                )
            count = len(sent)
            busy = self.control(key, op="deploy", commit=commit)
            self.assertEqual(busy["status"], 409)
            self.assertEqual(len(sent), count)

    def test_the_history_of_deployments(self):
        from allmachine import control, deploys

        create = dict(op="create", name="Dev", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        sent = []
        commit = "c" * 40

        def call(request):
            sent.append(request)
            return dict(history=True) if request["op"] == "abilities" else {}

        with tempfile.TemporaryDirectory() as tmp, patch.object(control, "BUS", Path(tmp)):
            (Path(tmp) / "backups" / "before-deploy-cccccccc.x").mkdir(parents=True)
            with patch.object(self.d, "call", side_effect=call):
                # Below the Development level nothing is shown.
                self.give(key, "admin", "Dev")
                self.assertEqual(self.control(key, op="deploy-history")["status"], 403)
                self.assertEqual(
                    self.control(key, method="GET", action="deployments")["status"], 403
                )
                self.give(key, "development", "Dev")
                self.assertEqual(self.control(key, op="deploy-history")["data"], [])
                self.control(key, op="deploy", commit=commit)
                # The manager is told who asked, by name.
                self.assertEqual(sent[-1], dict(op="deploy", commit=commit, by="Dev (cloud desktop)"))
            deploys.seed(Path(tmp), Path(tmp) / "backups")
            (entry,) = self.control(key, op="deploy-history")["data"]
            self.assertEqual((entry["state"], entry["by"]), ("unknown", "Dev (cloud desktop)"))
            self.assertEqual(self.c.get("/api/deployments").json(), [entry])
            self.assertEqual(self.op.get("/api/deployments").status_code, 403)

    def test_the_desktops_command_is_published_without_waiting_for_jobs(self):
        from allmachine import control

        create = dict(op="create", name="Dev", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        sent, able, commit = [], dict(history=True, tools=True), "c" * 40

        def call(request):
            sent.append(request)
            return able if request["op"] == "abilities" else {}

        with patch.object(self.d, "call", side_effect=call), patch.object(control.tools, "back") as back, patch.object(control.tools, "read", return_value=dict(version="1")):
            self.give(key, "admin", "Dev")
            self.assertEqual(self.control(key, op="tools")["status"], 403)
            self.give(key, "development", "Dev")
            with transaction(self.path) as db:
                db.execute("INSERT INTO jobs(machine,project,task,status,created,updated) VALUES('m','','t','running',0,0)")
            self.assertEqual(self.control(key, op="deploy", commit=commit)["status"], 409)
            self.assertEqual(self.control(key, op="deploy", commit=commit, tools=True)["status"], 200)
            self.assertEqual(sent[-1], dict(op="deploy", commit=commit, by="Dev (cloud desktop)", tools=True))
            self.assertEqual(self.control(key, op="tools")["data"], dict(version="1"))
            back.assert_not_called()
            self.control(key, op="tools", server=True)
            back.assert_called_once()
            # An older manager would deploy the whole server instead.
            able.pop("tools")
            count = len(sent)
            self.assertEqual(self.control(key, op="deploy", commit=commit, tools=True)["status"], 409)
            self.assertEqual([r["op"] for r in sent[count:]], ["abilities"])

    def test_relay_passes_requests_between_desktop_and_dashboard(self):
        import json
        import os
        import socket
        import threading

        from deploy.container.control_relay import Relay

        with tempfile.TemporaryDirectory() as tmp:
            relay = Relay(
                Path(tmp) / "control.sock",
                Path(tmp) / "local" / "admin.sock",
                uid=os.getuid(),
                gid=os.getgid(),
                dashboard=os.getuid(),
            )
            server = relay.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

            def desktop(request):
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(5)
                    conn.connect(str(relay.local_path))
                    conn.sendall(json.dumps(request).encode() + b"\n")
                    return json.loads(conn.makefile("rb").readline())

            # Before the dashboard connects, the desktop is told to wait.
            unavailable = desktop(dict(op="level"))
            self.assertEqual(unavailable["status"], 503)
            self.assertFalse(unavailable["deploying"])
            (Path(tmp) / "deploying").mkdir()
            waiting = desktop(dict(op="level"))
            self.assertTrue(waiting["deploying"])
            self.assertIn("being deployed", waiting["data"]["error"])
            # An announcement must never stop a working connection.

            def dashboard():
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.connect(str(relay.upstream_path))
                    for line in conn.makefile("rb"):
                        conn.sendall(
                            json.dumps(dict(status=200, data=json.loads(line))).encode()
                            + b"\n"
                        )

            threading.Thread(target=dashboard, daemon=True).start()
            for _ in range(50):
                if relay.upstream:
                    break
                threading.Event().wait(0.05)
            self.assertEqual(
                desktop(dict(op="level")), dict(status=200, data=dict(op="level"))
            )
            self.assertEqual(relay.upstream_path.stat().st_mode & 0o777, 0o600)

    def test_desktop_reaches_the_dashboard_over_its_own_socket(self):
        import asyncio
        import json
        import os
        import socket
        import threading

        from allmachine import control
        from deploy.container.control_relay import Relay

        create = dict(op="create", name="Wire", access="admin", options=OPTIONS)
        key = self.post("desktops", create).json()["id"]
        self.give(key, "read", "Wire")
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            control, "BUS", Path(tmp)
        ):
            (Path(tmp) / key).mkdir()
            relay = Relay(
                Path(tmp) / key / "control.sock",
                Path(tmp) / "admin.sock",
                uid=os.getuid(),
                gid=os.getgid(),
                dashboard=os.getuid(),
            )
            server = relay.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            loop = asyncio.new_event_loop()
            runner = threading.Thread(target=loop.run_forever, daemon=True)
            runner.start()
            task = asyncio.run_coroutine_threadsafe(
                self.app.state.control.serve(key), loop
            )

            def finish():
                task.cancel()
                loop.call_soon_threadsafe(loop.stop)
                runner.join(5)
                loop.close()

            self.addCleanup(finish)

            def desktop(request):
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(10)
                    conn.connect(str(relay.local_path))
                    conn.sendall(json.dumps(request).encode() + b"\n")
                    return json.loads(conn.makefile("rb").readline())

            for _ in range(100):
                if relay.upstream:
                    break
                threading.Event().wait(0.05)
            self.assertEqual(desktop(dict(op="level"))["data"]["level"], "read")
            state = desktop(dict(method="GET", action="state"))
            self.assertEqual(state["status"], 200)
            self.assertEqual(state["data"]["me"]["name"], "desktop:" + key)
            refused = desktop(
                dict(method="POST", action="desktops", body=dict(op="stop", id=key))
            )
            self.assertEqual(refused["status"], 403)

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
        # Offered, but not in the image and so not chosen by itself.
        self.assertIn("firefox", prefs["catalog"]["defaults"])
        self.assertNotIn("google-chrome-stable", prefs["catalog"]["defaults"])
        offered = {x["id"]: x["included"] for x in prefs["catalog"]["entries"]}
        self.assertIs(offered["google-chrome-stable"], False)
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
        apps = Desktops(self.path, self.gpu).items["main"]["options"]["apps"]
        # Agents are chosen per desktop now. An old record gets the base
        # desktop apps and none of the agents it never asked for.
        self.assertIn("firefox", apps)
        for agent in ("chatgpt", "claude-desktop", "hermes"):
            self.assertNotIn(agent, apps)
