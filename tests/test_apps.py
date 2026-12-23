"""Cloud apps: code that an agent wrote and nobody has reviewed."""

import asyncio
import base64
import gzip
import io
import json
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.testclient import TestClient

from allmachine import app_spec, graphics
from allmachine.accounts import Accounts
from allmachine.desktops import Desktops
from allmachine.server import create_app
from tests.test_desktops import OPTIONS, URL

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24
MANIFEST = dict(
    name="Build board",
    description="Shows the machines.",
    run=["python3", "server.py"],
    port=8000,
)


def api(**parameters):
    return dict(name="check", description="Checks it.", parameters=parameters)


def archive(files=None, manifest=MANIFEST, extra=(), mode="w:gz"):
    """A published folder as the desktop's tool sends it."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:
        entries = dict(files or {"server.py": b"print('hi')\n"})
        if manifest is not None:
            entries[app_spec.MANIFEST] = (
                manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode()
            )
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for info in extra:
            tar.addfile(info)
    return out.getvalue()


def entry(name, kind=tarfile.REGTYPE, link="", size=0):
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.size = kind, link, size
    return info


class Manifest(unittest.TestCase):
    def test_ids_are_apart_from_desktops(self):
        from allmachine.desktop_spec import valid_id

        key = "a" + "0" * 16
        self.assertTrue(app_spec.valid_app(key))
        self.assertFalse(valid_id(key))
        for bad in ("main", "d" + "0" * 16, key + "0", key + "\n", "../" + key, None, 5):
            self.assertFalse(app_spec.valid_app(bad), bad)

    def test_a_complete_manifest_is_kept_as_written(self):
        room = dict(type="choice", options=["hall", "attic"], required=True, description="Where")
        full = dict(MANIFEST, icon="art/icon.png", apis=[api(room=room)], actions=[
            dict(id="go", label="Go", confirm="Really?")], settings=[
            dict(key="unit", label="Unit", type="choice", options=["C", "F"], default="C", description="")], permissions=[
            dict(use="files.read", project="photos", reason="Why", optional=False)])
        self.assertEqual(app_spec.manifest(json.dumps(full)), full)

    def test_what_can_be_left_out_gets_a_value(self):
        short = dict(name="A", run=["./app"], port=8000)
        self.assertEqual(
            app_spec.manifest(json.dumps(short)), dict(short, description="", icon="", apis=[], actions=[], settings=[], permissions=[])
        )

    def test_a_manifest_says_what_is_wrong(self):
        for change, word in (
            (dict(name=""), "name"),
            (dict(name="x" * 49), "name"),
            (dict(name="two\nlines"), "name"),
            (dict(description="x" * 201), "description"),
            (dict(description="a\nb"), "description"),
            (dict(run="python3 server.py"), "run"),
            (dict(run=[]), "run"),
            (dict(run=[""]), "run"),
            (dict(run=["a\0b"]), "run"),
            (dict(run=["x"] * 33), "run"),
            (dict(run=["x" * 2001]), "run"),
            (dict(port=80), "port"),
            (dict(port=True), "port"),
            (dict(port="8000"), "port"),
            (dict(port=app_spec.API_PORT), "port"),
            (dict(icon="../icon.png"), "icon"),
            (dict(icon="/icon.png"), "icon"),
            (dict(privileged=True), "privileged"),
            (dict(name="- -"), "name"),
            (dict(actions=[dict(id="go", label="Go")] * 2), "twice"),
            (dict(actions=[dict(id=f"a{i}", label="Go") for i in range(5)]), "actions"),
            (dict(actions=[dict(id="Go", label="Go")]), "Go"),
            (dict(actions=[dict(id="go", label="x" * 31)]), "label"),
            (dict(actions=[dict(id="go", label="Go", confirm=1)]), "confirm"),
            (dict(settings=[dict(key="a", label="A", type="file")]), "type"),
            (dict(settings=[dict(key="a", label="A", type="number", default="1")]), "default"),
            (dict(settings=[dict(key="a", label="A", type="secret", default="x")]), "default"),
            (dict(settings=[dict(key="a", label="A", type="choice")]), "options"),
            (dict(settings=[dict(key=f"a{i}", label="A", type="text") for i in range(21)]), "settings"),
            (dict(apis={}), "apis"),
            (dict(apis=[dict(name="Check", description="x")]), "Check"),
            (dict(apis=[dict(name="a", description="")]), "description"),
            (dict(apis=[dict(name="a", description="x")] * 2), "twice"),
            (dict(apis=[dict(name="a", description="x", run="y")]), "run"),
            (dict(apis=[dict(name=f"a{i}", description="x") for i in range(31)]), "apis"),
            (dict(apis=[api(p=dict(type="file"))]), "type"),
            (dict(apis=[api(p=dict(type="choice"))]), "options"),
            (dict(apis=[api(p=dict(type="text", options=["a"]))]), "options"),
            (dict(apis=[api(P=dict(type="text"))]), "P"),
            (dict(apis=[api(p=dict(type="text", required=1))]), "required"),
        ):
            with self.assertRaisesRegex(ValueError, word, msg=change):
                app_spec.manifest(json.dumps(dict(MANIFEST, **change)))
        for text in ("", "[]", "null", "{", "x" * 70000, "[" * 9000):
            with self.assertRaises(ValueError):
                app_spec.manifest(text)
        for key in ("name", "run", "port"):
            with self.assertRaisesRegex(ValueError, key):
                app_spec.manifest(json.dumps({k: v for k, v in MANIFEST.items() if k != key}))


class Bundle(unittest.TestCase):
    def unpack(self, data):
        """Returns the manifest, the icon and the clean archive's members."""
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "in", Path(tmp) / "out"
            source.write_bytes(data)
            found, icon = app_spec.repack(source, target)
            with tarfile.open(target, "r:") as tar:
                members = {
                    m.name: (m, tar.extractfile(m).read() if m.isreg() else None)
                    for m in tar
                }
            return found, icon, members

    def test_files_arrive_with_nothing_but_name_and_content(self):
        info = entry("bin/tool")
        info.mode, info.uid, info.uname = 0o6755, 0, "root"
        found, icon, members = self.unpack(archive({"server.py": b"x", "lib/a.py": b"y"}, extra=[info]))
        self.assertEqual(found["name"], "Build board")
        self.assertIsNone(icon)
        self.assertEqual(members["lib/a.py"][1], b"y")
        # The folder is there for its file, and special bits are gone.
        self.assertTrue(members["lib"][0].isdir())
        self.assertEqual(members["bin/tool"][0].mode, 0o755)
        self.assertEqual(members["server.py"][0].mode, 0o644)

    def test_a_folder_entry_cannot_hide_what_follows_it(self):
        hidden = entry("up", tarfile.SYMTYPE, "../../etc")
        folder = entry("lib", tarfile.DIRTYPE)
        raw = archive(mode="w:", extra=[folder, hidden])
        # The folder claims the next entry as its content. tarfile reads it anyway.
        at = raw.index(b"lib/") // 512 * 512 if b"lib/" in raw else raw.index(b"lib\0") // 512 * 512
        head = tarfile.TarInfo("lib")
        head.type, head.size = tarfile.DIRTYPE, 512
        forged = raw[:at] + head.tobuf(tarfile.USTAR_FORMAT) + raw[at + 512 :]
        for name, data in (("forged", forged), ("old kind", archive(extra=[entry("a/", tarfile.AREGTYPE)]))):
            with self.subTest(name), self.assertRaises(ValueError):
                self.unpack(gzip.compress(data) if name == "forged" else data)

    def test_names_as_tar_writes_them_are_accepted(self):
        data = archive({"./server.py": b"x"}, extra=[entry("./", tarfile.DIRTYPE)])
        self.assertIn("server.py", self.unpack(data)[2])

    def test_anything_but_files_and_folders_is_refused(self):
        for bad in (
            entry("link", tarfile.SYMTYPE, "/etc/passwd"),
            entry("inside", tarfile.SYMTYPE, "server.py"),
            entry("hard", tarfile.LNKTYPE, "server.py"),
            entry("dev", tarfile.CHRTYPE),
            entry("disk", tarfile.BLKTYPE),
            entry("pipe", tarfile.FIFOTYPE),
            entry("../out"),
            entry("a/../../out"),
            entry("/etc/cron.d/x"),
            entry("a\\b"),
            entry("new\nline"),
            entry("x" * 300),
            entry("server.py"),
            entry("server.py/below"),
        ):
            with self.assertRaises(ValueError, msg=bad.name):
                self.unpack(archive(extra=[bad]))

    def test_size_and_number_are_limited_after_unpacking(self):
        with patch.object(app_spec, "UNPACKED", 1000), self.assertRaisesRegex(ValueError, "large"):
            self.unpack(archive({"zeros": b"\0" * 5000}))
        with patch.object(app_spec, "FILES", 3), self.assertRaisesRegex(ValueError, "files"):
            self.unpack(archive({f"f{i}": b"" for i in range(9)}))

    def test_an_archive_that_is_none_or_cut_is_refused(self):
        whole = archive({"big": bytes(range(256)) * 900})
        for data in (b"", b"no archive", whole[: len(whole) // 2]):
            with self.assertRaises(ValueError):
                self.unpack(data)

    def test_the_manifest_has_to_be_there(self):
        with self.assertRaisesRegex(ValueError, app_spec.MANIFEST):
            self.unpack(archive(manifest=None))

    def test_an_icon_is_what_its_first_bytes_say(self):
        with_icon = dict(MANIFEST, icon="icon.png")
        self.assertEqual(self.unpack(archive({"icon.png": PNG}, with_icon))[1], PNG)
        for files in (
            {"icon.png": b"<svg onload=alert(1)>"},
            {"icon.png": PNG + b"\0" * app_spec.ICON},
            {"icon.png": b"GIF89a" + b"\0" * 20},
            {"other": PNG},
        ):
            with self.assertRaisesRegex(ValueError, "icon"):
                self.unpack(archive(files, with_icon))


class Dashboard(unittest.TestCase):
    CONFIG = {}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.path = base / "state.sqlite"
        self.asked, self.running, self.able, self.broken = [], {}, True, set()

        def manager(request, payload=None):
            op, key = request["op"], request.get("id")
            if op in ("list", "app-list"):
                return dict(self.running) if op == "app-list" else {}
            if op == "abilities":
                return dict(apps=True) if self.able else {}
            self.asked.append(request)
            if op == "app-install":
                size = Path(payload).stat().st_size
                self.assertEqual(request["size"], size)
            elif op == "app-start":
                if request["version"] in self.broken:
                    from starlette.exceptions import HTTPException

                    raise HTTPException(409, "The app did not answer on its port in time.")
                self.running[key] = dict(
                    state="running", health="healthy", version=request["version"], outdated=False
                )
            elif op == "app-stop":
                self.running[key]["state"] = "exited"
            elif op == "app-remove":
                self.running.pop(key, None)
            elif op == "app-logs":
                return dict(text="said this", failed="")
            return {}

        gpu = graphics.Graphics(
            base / "gpu", dict(node="", render=False, encode=False), [], lambda: None
        )
        Accounts(self.path, setup_token="example-token")
        self.d = Desktops(self.path, gpu, manager)
        with (
            patch("allmachine.server.ManagedDesktops", return_value=self.d),
            patch.object(self.d, "start"),
        ):
            self.app = create_app(
                dict(
                    url=URL, managed_desktops=True, graphics=gpu,
                    storage={"local": str(base)}, **self.CONFIG,
                ),
                self.path,
                setup_token="example-token",
            )
        self.apps = self.app.state.apps
        self.c = self.browser()
        self.creds = dict(name="owner", password="test-only-temp-password")
        self.post("setup", dict(**self.creds, token="example-token"))

    def browser(self):
        client = TestClient(self.app, base_url=URL, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def post(self, action, body, code=200, client=None):
        reply = (client or self.c).post("/api/" + action, json=body, headers={"origin": URL})
        self.assertEqual(reply.status_code, code, reply.text[:200])
        return reply

    def allow(self, *desktops, enabled=True):
        self.post("apps", dict(op="configure", enabled=enabled, publishers=list(desktops)))

    def desk(self, op, key="main", code=200, **body):
        """What `allmachine app` in a cloud desktop sends over its own channel."""
        reply = asyncio.run(
            self.app.state.control.handle(key, dict(op="app", body=dict(op=op, **body)))
        )
        self.assertEqual(reply["status"], code, reply)
        return reply["data"]

    def settle(self):
        until = time.monotonic() + 10
        while self.apps.jobs and time.monotonic() < until:
            time.sleep(0.01)
        self.assertFalse(self.apps.jobs)
        self.apps.refresh()

    def publish(self, key="main", manifest=MANIFEST, files=None, code=200):
        data = archive(files, manifest)
        half = len(data) // 2
        first = self.desk("upload", key, data=base64.b64encode(data[:half]).decode())
        self.desk(
            "upload", key, upload=first["upload"], data=base64.b64encode(data[half:]).decode()
        )
        reply = self.desk("publish", key, code, upload=first["upload"])
        self.settle()
        return reply

    def shown(self):
        return self.c.get("/api/state").json()["apps"]

    def test_nothing_works_until_a_person_switches_it_on(self):
        self.assertEqual(self.shown(), [])
        self.desk("status", code=403)
        self.assertNotIn("main", self.app.state.control.changed())
        self.allow()
        self.assertIn("may not publish", self.desk("status", code=403)["error"])
        self.allow("main")
        self.assertIn("main", self.app.state.control.changed())
        self.assertEqual(self.desk("status"), dict(apps=[]))
        self.allow("main", enabled=False)
        self.desk("status", code=403)
        self.post("apps", dict(op="configure", enabled=True, publishers=["d" + "0" * 16]), 400)

    def test_a_new_app_waits_for_a_person(self):
        self.allow("main")
        key = self.publish()["id"]
        self.assertTrue(app_spec.valid_app(key))
        self.assertEqual([r["op"] for r in self.asked], ["app-install", "app-prune"])
        app = self.shown()[0]
        self.assertEqual((app["name"], app["status"], app["version"]), ("Build board", "new", 1))
        # The desktop that made it cannot be the one that lets it run.
        self.assertIn("person", self.desk("start", code=403, name="Build board")["error"])
        self.post("apps", dict(op="start", id=key))
        self.settle()
        self.assertEqual(self.shown()[0]["status"], "healthy")

    def test_only_a_development_desktop_lets_an_app_run_like_a_person(self):
        self.allow("main")
        key = self.publish()["id"]
        options = dict(self.d.items["main"]["options"], control="admin")
        self.post(
            "desktops",
            dict(op="edit", id="main", name="Agent desktop", access="shared", options=options,
                 authorize=self.creds["password"]),
        )  # fmt: skip
        start = dict(method="POST", action="apps", body=dict(op="start", id=key))
        self.assertEqual(asyncio.run(self.app.state.control.handle("main", start))["status"], 403)
        self.assertEqual(self.shown()[0]["status"], "new")
        options = dict(options, control="development")
        self.post(
            "desktops",
            dict(op="edit", id="main", name="Agent desktop", access="shared", options=options,
                 authorize=self.creds["password"]),
        )  # fmt: skip
        url = asyncio.run(self.app.state.control.handle("main", dict(op="session")))["data"]["url"]
        browser = self.browser()
        self.assertEqual(browser.get(url).status_code, 303)
        self.assertEqual(browser.get("/api/state").json()["me"]["name"], "desktop:main")
        self.post("apps", dict(op="configure", enabled=True, publishers=["main"]), client=browser)
        self.post("apps", dict(op="start", id=key), client=browser)
        self.settle()
        self.assertEqual(self.shown()[0]["status"], "healthy")

    def test_a_running_app_is_updated_and_an_old_version_kept(self):
        self.allow("main")
        key = self.publish()["id"]
        self.post("apps", dict(op="start", id=key))
        self.settle()
        for _ in range(3):
            self.assertEqual(self.publish()["id"], key)
        self.assertEqual(self.running[key]["version"], 4)
        self.assertEqual(self.asked[-1], dict(op="app-prune", id=key, keep=[2, 3, 4]))
        self.assertEqual(len(self.shown()), 1)

    def test_a_version_that_does_not_start_leaves_the_old_one(self):
        self.allow("main")
        key = self.publish()["id"]
        self.post("apps", dict(op="start", id=key))
        self.settle()
        self.broken = {2}
        self.publish(manifest=dict(MANIFEST, description="Changed."))
        app = self.shown()[0]
        self.assertEqual((app["version"], app["description"]), (1, "Shows the machines."))
        self.assertIn("did not answer", app["error"])
        self.assertIn("did not answer", self.desk("status")["apps"][0]["error"])
        # The next one gets a number of its own, and clears the message.
        self.publish()
        app = self.shown()[0]
        self.assertEqual((app["version"], app["error"]), (3, ""))

    def test_a_stopped_app_stays_stopped_when_it_is_updated(self):
        self.allow("main")
        key = self.publish()["id"]
        self.post("apps", dict(op="start", id=key))
        self.settle()
        self.desk("stop", name="Build board")
        self.settle()
        self.publish()
        self.assertEqual(self.shown()[0]["status"], "exited")
        # A person let it run before, so its desktop can start it again.
        self.desk("start", name="Build board")
        self.settle()
        self.assertEqual(self.running[key]["version"], 2)

    def test_a_desktop_reaches_only_its_own_apps(self):
        other = self.post(
            "desktops", dict(op="create", name="Other", access="admin", options=OPTIONS)
        ).json()["id"]
        self.allow("main", other)
        self.publish()
        self.assertEqual(self.desk("status", other), dict(apps=[]))
        for op in ("logs", "stop", "start"):
            self.desk(op, other, 400, name="Build board")
        self.assertIn("another", self.publish(other, code=400)["error"])
        # An upload belongs to the desktop that began it.
        begun = self.desk("upload", data=base64.b64encode(b"x").decode())["upload"]
        self.desk("upload", other, 400, upload=begun, data="eA==")
        self.desk("publish", other, 400, upload=begun)
        # A deleted desktop does not get the permission back with its home.
        self.post("desktops", dict(op="delete", id=other, confirm="Other"))
        self.post("desktops", dict(op="restore", id=other))
        self.desk("status", other, 403)

    def test_a_bad_folder_is_explained_and_leaves_nothing(self):
        self.allow("main")
        reply = self.publish(manifest=dict(MANIFEST, port=1), code=400)
        self.assertIn("port", reply["error"])
        self.assertEqual((self.shown(), self.asked), ([], []))
        self.assertEqual([p for p in self.apps.folder.rglob("*") if p.is_file()], [])

    def test_uploads_have_an_end(self):
        from allmachine import apps

        self.allow("main")
        for bad in (dict(data="%"), dict(data=5), dict(data="eA==", upload="../x"), {}):
            self.desk("upload", code=400, **bad)
        with patch.object(apps, "PACKED", 10):
            begun = self.desk("upload", data=base64.b64encode(b"x" * 8).decode())["upload"]
            self.desk("upload", code=400, upload=begun, data=base64.b64encode(b"x" * 8).decode())
            self.desk("upload", code=400, upload=begun, data="eA==")
        # A new upload of the same desktop takes the place of the one before.
        for _ in range(5):
            self.desk("upload", data="eA==")
        self.assertEqual(len([p for p in self.apps.folder.rglob("*") if p.is_file()]), 1)

    def test_the_icon_is_served_to_those_who_see_the_app(self):
        self.allow("main")
        self.publish(manifest=dict(MANIFEST, icon="i.png"), files={"i.png": PNG})
        icon = self.shown()[0]["icon"]
        reply = self.c.get(icon)
        self.assertEqual((reply.content, reply.headers["content-type"]), (PNG, "image/png"))
        self.assertEqual(self.browser().get(icon).status_code, 401)
        self.assertEqual(self.c.get("/api/app-icon?id=../state.sqlite").status_code, 404)

    def test_only_administrators_see_and_change_apps(self):
        self.allow("main")
        key = self.publish()["id"]
        self.post("manage", dict(op="create", name="op", password="x" * 14, role="operator"))
        operator = self.browser()
        self.post("login", dict(name="op", password="x" * 14), client=operator)
        self.assertEqual(operator.get("/api/state").json()["apps"], [])
        self.assertIsNone(operator.get("/api/settings").json()["apps"])
        self.post("apps", dict(op="start", id=key), 403, operator)

    def test_output_and_removal(self):
        self.allow("main")
        key = self.publish()["id"]
        self.post("apps", dict(op="start", id=key))
        self.settle()
        self.assertEqual(self.post("apps", dict(op="logs", id=key)).json()["text"], "said this")
        self.assertEqual(self.desk("logs", name="build board")["text"], "said this")
        self.post("apps", dict(op="delete", id=key, confirm="other"), 400)
        self.post("apps", dict(op="delete", id=key, confirm="Build board"))
        self.settle()
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.asked[-1], dict(op="app-remove", id=key))

    def test_switching_it_off_stops_what_runs(self):
        self.allow("main")
        key = self.publish()["id"]
        self.post("apps", dict(op="start", id=key))
        self.settle()
        self.allow("main", enabled=False)
        self.settle()
        self.assertEqual(self.running[key]["state"], "exited")
        self.assertEqual(self.shown(), [])
        self.post("apps", dict(op="start", id=key), 400)

    def test_apps_survive_a_restart_of_the_dashboard(self):
        from allmachine.apps import Apps

        self.allow("main")
        key = self.publish()["id"]
        again = Apps(self.path, self.d, lambda: True)
        self.assertEqual(again.items[key]["name"], "Build board")
        self.assertTrue(again.publishes("main"))

    def test_an_older_manager_is_named_as_the_reason(self):
        self.able = False
        self.app.state.abilities.clear()
        self.assertFalse(self.c.get("/api/settings").json()["apps"]["supported"])
        self.post("apps", dict(op="configure", enabled=True, publishers=[]), 400)

    def tool(self, *args, code=0):
        """The command itself, with its socket replaced by the channel behind it."""
        import contextlib

        from deploy.container import app as command

        def ask(body):
            reply = asyncio.run(self.app.state.control.handle("main", dict(op="app", body=body)))
            return command.result(reply)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                self.assertEqual(command.main(args, ask, pause=0.01), code)
            except SystemExit as exc:
                self.assertNotEqual(code, 0, exc)
                return str(exc.code)
        return out.getvalue()

    def test_an_agent_publishes_a_folder_with_one_command(self):
        self.allow("main")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for path in ("lib", ".git", "lib/__pycache__"):
                (folder / path).mkdir()
            (folder / "server.py").write_text("print(1)")
            (folder / "lib/a.py").write_text("x=1")
            (folder / "lib/same.py").symlink_to("a.py")
            (folder / ".git/config").write_text("secret")
            (folder / "lib/__pycache__/a.pyc").write_text("x")
            self.assertIn(app_spec.MANIFEST, self.tool("publish", tmp, code=1))
            (folder / app_spec.MANIFEST).write_text(json.dumps(MANIFEST))
            with patch("allmachine.apps.repack", wraps=app_spec.repack) as repack:
                said = self.tool("publish", tmp)
            self.assertEqual(repack.call_count, 1)
            self.assertIn("Version 1", said)
            self.assertIn("person", said)
            from deploy.container.app import pack

            with tarfile.open(fileobj=io.BytesIO(pack(folder)), mode="r:gz") as tar:
                self.assertEqual(
                    sorted(tar.getnames()),
                    [app_spec.MANIFEST, "lib", "lib/a.py", "lib/same.py", "server.py"],
                )
                self.assertEqual(tar.extractfile("lib/same.py").read(), b"x=1")
            self.post("apps", dict(op="start", id=self.shown()[0]["id"]))
            self.settle()
            self.assertIn("running", self.tool("status"))
            self.assertIn("said this", self.tool("logs", "Build board"))
            self.broken = {2}
            self.assertIn("did not answer", self.tool("publish", tmp, code=1))
            self.tool("stop", "Build board")
            self.assertIn("stopped", self.tool("status"))
            # What leads out of the folder would be missing in the container.
            (folder / "python").symlink_to("/usr/bin/python3")
            self.assertIn("--target", self.tool("publish", tmp, code=1))

    def test_the_command_says_what_the_dashboard_said(self):
        self.assertIn("switched off", self.tool("status", code=1))
        self.allow()
        self.assertIn("may not publish", self.tool("status", code=1))


class Functions(Dashboard):
    """What an app offers to agents. The app here is a real server on a real socket."""

    TEMPERATURE = dict(
        name="check_temperature",
        description="Temperature of a room",
        parameters=dict(
            room=dict(type="choice", options=["hall", "attic"], required=True, description=""),
            digits=dict(type="number", required=False, description="Decimals"),
            fahrenheit=dict(type="switch", required=False, description=""),
        ),
    )
    WEATHER = dict(MANIFEST, name="Weather Station", apis=[TEMPERATURE])

    def setUp(self):
        import http.server
        import socketserver
        import threading

        super().setUp()
        seen = self.seen = []
        self.answer = (200, b'{"celsius": 21.5}')

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(handler):
                body = handler.rfile.read(int(handler.headers["content-length"]))
                seen.append((handler.path, json.loads(body), dict(handler.headers)))
                handler.send_response(self.answer[0])
                handler.end_headers()
                handler.wfile.write(self.answer[1])

            def log_message(self, *args):
                pass

        self.allow("main")
        self.key = self.publish(manifest=self.WEATHER)["id"]
        bus = tempfile.TemporaryDirectory()
        self.addCleanup(bus.cleanup)
        (Path(bus.name) / self.key).mkdir()
        server = socketserver.ThreadingUnixStreamServer(
            str(Path(bus.name) / self.key / "web.sock"), Handler
        )
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        bus = patch("allmachine.apps.BUS", Path(bus.name))
        bus.start()
        self.addCleanup(bus.stop)
        self.post("apps", dict(op="start", id=self.key))
        self.settle()

    def call(self, key="main", code=200, function="check_temperature", **values):
        return self.desk(
            "call", key, code, name="weather-station", function=function, parameters=values
        )

    def test_a_call_reaches_the_app_with_checked_values(self):
        self.assertEqual(
            self.call(room="attic", digits="1", fahrenheit="no"), dict(answer=dict(celsius=21.5))
        )
        path, body, headers = self.seen[0]
        self.assertEqual(path, "/_allmachine/api/check_temperature")
        self.assertEqual(body, dict(room="attic", digits=1, fahrenheit=False))
        self.assertEqual(headers["X-Allmachine-Caller"], "desktop:main")

    def test_a_wrong_call_never_reaches_the_app(self):
        for values, word in (
            ({}, "room"),
            (dict(room="cellar"), "hall"),
            (dict(room="hall", digits="many"), "digits"),
            (dict(room="hall", digits="nan"), "digits"),
            (dict(room="hall", fahrenheit="maybe"), "fahrenheit"),
            (dict(room="hall", floor="2"), "floor"),
        ):
            self.assertIn(word, self.call(code=400, **values)["error"])
        self.assertIn("check_temperature", self.call(code=400, function="reset")["error"])
        self.call(code=400, function="../action")
        self.assertEqual(self.seen, [])

    def test_answers_are_limited_and_errors_passed_on(self):
        from allmachine import apps

        self.answer = (200, b"warm\x1b[2J enough")
        self.assertEqual(self.call(room="hall"), dict(answer="warm[2J enough"))
        self.answer = (404, b"no sensor there")
        self.assertIn("no sensor there", self.call(code=400, room="hall")["error"])
        with patch.object(apps, "ANSWER", 5):
            self.assertIn("too long", self.call(code=400, room="hall")["error"])

    def test_an_app_that_does_not_run_is_named_as_the_reason(self):
        self.post("apps", dict(op="stop", id=self.key))
        self.settle()
        self.assertIn("not running", self.call(code=400, room="hall")["error"])

    def test_another_desktop_calls_only_after_a_person_said_so(self):
        other = self.post(
            "desktops", dict(op="create", name="Other", access="admin", options=OPTIONS)
        ).json()["id"]
        self.assertNotIn(other, self.app.state.control.changed())
        self.call(other, 403, room="hall")
        self.assertEqual(self.seen, [])
        self.post("apps", dict(op="callers", id=self.key, desktops=[other]))
        self.assertIn(other, self.app.state.control.changed())
        self.call(other, room="hall")
        self.assertEqual(self.seen[0][2]["X-Allmachine-Caller"], "desktop:" + other)
        self.assertEqual(self.desk("apis", other)["apps"][0]["app"], "weather-station")
        # Calling is not publishing, stopping or reading its output.
        for op in ("status", "stop", "logs", "publish"):
            self.desk(op, other, 403, name="Weather Station")
        self.post("apps", dict(op="callers", id=self.key, desktops=["dx"]), 400)
        self.post("desktops", dict(op="delete", id=other, confirm="Other"))
        self.post("desktops", dict(op="restore", id=other))
        self.call(other, 403, room="hall")

    def test_the_command_an_agent_uses(self):
        self.assertIn("weather-station", self.tool("--apis"))
        listed = self.tool("--apis", "weather-station")
        for word in ("check_temperature", "room", "hall, attic", "required"):
            self.assertIn(word, listed)
        said = self.tool("--apis", "weather-station", "check_temperature", "room=hall")
        self.assertEqual(json.loads(said), dict(celsius=21.5))
        self.assertIn("NAME=VALUE", self.tool("--apis", "weather-station", "check_temperature", "hall", code=1))
        self.assertIn("room", self.tool("--apis", "weather-station", "check_temperature", code=1))

    def test_names_that_look_the_same_in_a_command_are_one_app(self):
        self.assertEqual(self.publish(manifest=dict(self.WEATHER, name="weather  station"))["id"], self.key)


class Card(Functions):
    """What an app puts on its own card, over its own channel."""

    WEATHER = dict(
        Functions.WEATHER,
        actions=[dict(id="measure", label="Measure now", confirm="Now?")],
        settings=[
            dict(key="unit", label="Unit", type="choice", options=["C", "F"], default="C"),
            dict(key="every", label="Minutes", type="number", default=5),
            dict(key="loud", label="Loud", type="switch"),
            dict(key="token", label="Sensor token", type="secret"),
        ],
    )

    def say(self, function, body=None, status=200, key=None):
        """What the app sends to http://127.0.0.1:8099/v1/FUNCTION."""
        reply = self.apps.from_app(key or self.key, dict(function=function, body=body))
        self.assertEqual(reply["status"], status, reply)
        return reply["data"]

    def app_card(self):
        return next(a for a in self.shown() if a["id"] == self.key)

    def test_an_app_shows_information_on_its_card(self):
        info = [dict(label="Hall", value="21.5 °C"), dict(label="Attic", value="17 °C")]
        self.say("card", dict(info=info, status="Two sensors", progress=40))
        card = self.app_card()["card"]
        self.assertEqual((card["info"], card["status"], card["progress"]), (info, "Two sensors", 40))
        self.assertLess(card["age"], 5)
        self.say("card", {})
        self.assertEqual(self.app_card()["card"]["info"], [])

    def test_a_card_takes_only_short_plain_lines(self):
        for bad in (
            [], None, dict(html="<b>"), dict(info="x"), dict(info=[dict(label="a")]),
            dict(info=[dict(label="a", value=1)]), dict(info=[dict(label="a", value="b")] * 7),
            dict(info=[dict(label="a\nb", value="c")]), dict(status="x" * 121),
            dict(progress=101), dict(progress=True), dict(info=[dict(label="a", value="b", link="c")]),
        ):  # fmt: skip
            self.say("card", bad, 400)
        self.assertIsNone(self.app_card()["card"])

    def test_the_card_is_cleared_when_the_app_stops(self):
        self.say("card", dict(status="here"))
        self.post("apps", dict(op="stop", id=self.key))
        self.settle()
        self.assertIsNone(self.app_card()["card"])

    def test_anything_else_is_refused(self):
        for function in ("machines.read", "commands.run", "state", "", None, 5):
            self.say(function, {}, 403)
        self.say("card", dict(status="x"), 403, key="a" + "9" * 16)
        for request in (None, [], "x"):
            self.assertEqual(self.apps.from_app(self.key, request)["status"], 403)

    def test_the_client_gets_what_it_shows_and_nothing_that_decides(self):
        self.say("card", dict(info=[dict(label="Hall", value="21")], status="Fine"))
        self.assertEqual(self.c.get("/api/client-info").json()["apps"], [])  # No address to open them at.
        app = next(a for a in self.c.get("/api/client-apps").json()["apps"] if a["id"] == self.key)
        self.assertEqual(
            set(app), {"id", "name", "description", "status", "step", "error", "card", "said", "icon", "opens", "asks", "actions"}
        )
        self.assertEqual((app["card"]["status"], app["actions"][0]["label"]), ("Fine", "Measure now"))
        with patch.object(self.apps, "address", lambda: True):
            named = self.c.get("/api/client-info").json()["apps"]
            self.assertIn(dict(id=self.key, name="Weather Station"), named)
        self.answer = (200, b"Measured.")
        press = dict(id=self.key, action="measure", op="delete", confirm="Weather Station")
        self.assertEqual(self.post("client-app-action", press).json()["said"], "Measured.")
        self.assertEqual(self.app_card()["name"], "Weather Station")
        self.post("client-app-action", dict(id=self.key, action="none"), 400)
        self.post("client-app-action", dict(id="x", action="measure"), 400)
        self.assertEqual(self.c.get("/api/client-app-icon?id=" + self.key).status_code, 404)
        # Not for other accounts, and gone with the feature.
        self.post("manage", dict(op="create", name="olga", role="operator", password="a long enough password"))
        other = self.browser()
        self.post("login", dict(name="olga", password="a long enough password"), client=other)
        self.assertIsNone(other.get("/api/client-info").json()["apps"])
        self.assertEqual(other.get("/api/client-apps").status_code, 403)
        self.post("client-app-action", press, 403, other)
        self.post("apps", dict(op="configure", enabled=False, publishers=[]))
        self.assertIsNone(self.c.get("/api/client-info").json()["apps"])
        self.assertEqual(self.c.get("/api/client-apps").status_code, 403)

    def test_a_restored_sign_in_sees_and_presses_but_decides_nothing(self):
        from allmachine.accounts import RESTORED_PREFIX, digest, transaction

        sid = RESTORED_PREFIX + "x" * 43
        with transaction(self.app.state.control.accounts.path) as db:
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(sid), "owner", time.time() + 600))
        client = self.browser()
        client.cookies.set("__Host-allmachine", sid)
        self.assertEqual(client.get("/api/client-apps").status_code, 200)
        self.answer = (200, b"ok")
        self.post("client-app-action", dict(id=self.key, action="measure"), client=client)
        for op in ("stop", "start", "permissions", "approve", "delete"):
            self.post("apps", dict(op=op, id=self.key), 403, client)
        self.assertEqual(client.get("/api/settings").status_code, 403)

    def test_a_button_reaches_the_app_and_its_answer_comes_back(self):
        self.answer = (200, b"Measured.\x1b[2J\nSecond line")
        press = dict(op="action", id=self.key, action="measure")
        self.assertEqual(self.post("apps", press).json()["said"], "Measured.[2J Second line")
        path, body, headers = self.seen[0]
        self.assertEqual((path, body), ("/_allmachine/action", dict(action="measure")))
        self.assertEqual(headers["X-Allmachine-Caller"], "person:owner")
        self.answer = (500, b"Sensor unplugged")
        self.assertIn("Sensor unplugged", self.post("apps", press, 400).text)
        self.post("apps", dict(press, action="erase"), 400)
        self.assertEqual(len(self.seen), 2)

    def test_settings_are_checked_kept_and_told_to_the_app(self):
        self.assertEqual(self.say("settings"), dict(unit="C", every=5, loud=False, token=""))
        change = dict(op="settings", id=self.key)
        values = dict(unit="F", every=10, loud=True, token="s3cret-value")
        self.post("apps", dict(change, values=values))
        self.assertEqual(self.say("settings"), values)
        self.assertEqual(self.seen[-1][:2], ("/_allmachine/settings", {}))
        # A secret goes to the app and to nobody else.
        for reply in (self.c.get("/api/state"), self.c.get("/api/settings")):
            self.assertNotIn("s3cret-value", reply.text)
        self.assertNotIn("s3cret-value", json.dumps(self.desk("status")))
        token = self.app_card()["settings"][3]
        self.assertEqual((token["value"], token["stored"]), ("", True))
        # Left empty it stays; null forgets it.
        self.post("apps", dict(change, values=dict(values, token="")))
        self.assertEqual(self.say("settings")["token"], "s3cret-value")
        self.post("apps", dict(change, values=dict(values, token=None)))
        self.assertEqual(self.say("settings")["token"], "")
        for bad in (
            dict(values, unit="K"), dict(values, every="10"), dict(values, every=float(10**40)),
            dict(values, loud="yes"), dict(values, extra=1), dict(unit="C"), None,
            dict(values, token="x" * 5000),
        ):  # fmt: skip
            self.post("apps", dict(change, values=bad), 400)

    def test_settings_of_a_new_version_keep_what_still_fits(self):
        values = dict(unit="F", every=10, loud=True, token="s3cret-value")
        self.post("apps", dict(op="settings", id=self.key, values=values))
        fields = [
            dict(key="unit", label="Unit", type="choice", options=["C", "K"], default="K"),
            dict(key="every", label="Minutes", type="number", default=5),
            # A secret is not shown because a later version calls it a text.
            dict(key="token", label="Token", type="text"),
        ]
        self.publish(manifest=dict(self.WEATHER, settings=fields))
        self.assertEqual(self.say("settings"), dict(unit="K", every=10, token=""))
        self.assertNotIn("s3cret-value", self.c.get("/api/state").text)

    def test_a_desktop_changes_no_settings_and_presses_no_button(self):
        for op in ("settings", "action"):
            self.desk(op, code=400, id=self.key, name="Weather Station", action="measure", values={})
        self.assertEqual(self.seen, [])


def load_tests(loader, standard, pattern):
    """Functions inherits the fixture of Dashboard, not its tests."""
    suite = unittest.TestSuite()
    for case in (Manifest, Bundle, Dashboard, Functions, Card):
        for name in loader.getTestCaseNames(case):
            if not any(name in dir(base) for base in case.__mro__[1:]):
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
