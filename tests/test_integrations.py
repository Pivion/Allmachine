"""Installers, permission boundaries and desktop/headless compatibility."""

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import client, headless, updates
from allmachine.common import DEVICE_SWITCHES
from allmachine.server import create_app

URL = "https://test.example.org"
ORIGIN = {"origin": URL}
OWNER = dict(name="owner", password="test-setup-password")
ADMIN_TOKEN = "test-setup-code"
KEY = "fake-registration-key" * 3


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = create_app(
            dict(url=URL, machines={"testpc": dict(name="Test PC", token=KEY)}),
            self.root / "db.sqlite",
            setup_token=ADMIN_TOKEN,
        )
        self.admin = self.new_browser()
        self.post("setup", dict(**OWNER, token=ADMIN_TOKEN))
        self.browser = self.new_browser()

    def new_browser(self):
        return self.enterContext(TestClient(self.app, base_url=URL))

    def post(self, path, body, code=200, who=None):
        response = (who or self.admin).post("/api/" + path, headers=ORIGIN, json=body)
        self.assertEqual(response.status_code, code, response.text[:120])
        if code == 200:
            return response.json()

    def operator(self):
        cred = dict(name="operator", password="test-only-credential")
        self.post("manage", dict(cred, op="create", role="operator"))
        self.post("login", cred, who=self.browser)

    def download(self, request, who=None):
        token = self.post("install-link", request, who=who)
        self.assertEqual(token["url"], URL + "/api/install")
        return {"authorization": "Allmachine-Install " + token["token"]}

    def profile(self, **flags):
        return dict(
            id="new-machine", name="Build PC", settings=dict(headless.DEFAULTS, **flags)
        )

    def enroll(self, **flags):
        setup = self.profile(**flags)
        headers = self.download(dict(kind="cli", setup=setup))
        raw = self.browser.get("/api/install", headers=headers)
        self.assertEqual(raw.status_code, 200)
        blob = raw.text.split("<<'ALLMACHINE_PROFILE'\n")[1].splitlines()[0]
        data = json.loads(base64.b64decode(blob))
        self.assertEqual(data.pop("server"), URL)
        claim = dict(code=data.pop("code"), setup=data)
        self.assertNotIn("key", data)
        machine = self.post("device-enroll", claim, who=self.browser)
        self.post("device-enroll", claim, 403, who=self.browser)
        return machine

    def test_one_use_installer_and_revocation(self):
        self.post("install-link", dict(kind="cli"), 401, self.browser)
        self.post("install-link", dict(kind="bad"), 400)
        headers = self.download(dict(kind="cli"))
        response = self.browser.get("/api/install", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(KEY, response.text)
        self.assertIn("python3 -I client.pyz install", response.text)
        self.assertEqual(
            self.browser.get("/api/install", headers=headers).status_code, 403
        )
        headers = self.download(dict(kind="client"))
        self.post("logout", {})
        self.assertEqual(
            self.browser.get("/api/install", headers=headers).status_code, 403
        )

    def test_install_authority_and_expiry(self):
        self.operator()
        self.post(
            "install-link", dict(kind="cli", setup=self.profile()), 403, self.browser
        )
        self.post(
            "install-link", dict(kind="cli", setup=self.profile(desktop=True)), 400
        )
        self.post(
            "install-link",
            dict(kind="client", setup=self.profile(url="https://other.invalid")),
            400,
        )
        self.post("install-link", dict(kind="cli", setup=self.profile(timeout=-1)), 400)
        headers = self.download(dict(kind="client"))
        with patch("allmachine.server.time.monotonic", return_value=10**14):
            self.assertEqual(
                self.browser.get("/api/install", headers=headers).status_code, 403
            )

    def test_dashboard_control_requires_separate_grants(self):
        info = self.enroll(remote_config=True)
        desired = {k: headless.DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")}
        request = dict(
            machine=info["id"],
            op="configure",
            settings=dict(desired, terminal=True, commands=True, timeout=0),
        )
        self.post("device-config", dict(request, op="update"), 403)
        self.post(
            "device-config", dict(request, settings=dict(desired, desktop=True)), 400
        )
        for field in (
            "token",
            "server",
            "username",
            "remote_updates",
            "remote_config",
            "argv",
        ):
            self.post(
                "device-config",
                dict(request, settings=dict(desired, **{field: True})),
                400,
            )
        self.post("device-config", request)
        poll = dict(
            machine=info["id"],
            key=info["key"],
            kind="cli",
            applied=0,
            checked=0,
            version=updates.VERSION,
            settings=desired,
            remote_config=True,
            remote_updates=False,
        )
        self.post("device-poll", dict(poll, key=KEY), 403, self.browser)
        reply = self.post("device-poll", poll, who=self.browser)
        self.assertEqual(reply["desired"], request["settings"])
        self.assertEqual(reply["revision"], 1)
        self.post(
            "device-poll",
            dict(poll, remote_config=False, remote_updates=True),
            who=self.browser,
        )
        self.post("device-config", request, 403)
        self.post("device-config", dict(request, op="update"))
        self.assertNotIn(info["key"], str(self.admin.get("/api/settings").json()))
        self.post("machine", dict(op="rotate", id=info["id"]))
        self.post("device-poll", poll, 403, self.browser)
        self.assertNotIn(
            info["id"], self.admin.get("/api/settings").json()["installations"]
        )

    def test_local_settings_ignore_unsolicited_remote_changes(self):
        settings = {k: headless.DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")}
        managed = dict(
            kind="cli",
            settings=settings,
            grants=headless.DEFAULTS,
            applied=0,
            checked=0,
        )
        machine = dict(machine="pc", server=URL, token=KEY, managed=managed)
        with patch.object(
            client.Portal,
            "call",
            return_value=dict(
                revision=1, update=1, desired=dict(settings, terminal=True)
            ),
        ):
            self.assertEqual(client.device_poll(machine), managed)

    def test_headless_archive_and_private_import(self):
        self.assertEqual(self.browser.get("/api/cli").status_code, 401)
        payload = self.admin.get("/api/cli").content
        with ZipFile(io.BytesIO(payload)) as archive:
            script = archive.read("allmachine/client.py")
            self.assertNotIn("allmachine/linux.py", archive.namelist())
            self.assertNotIn(b"class ScreenShare", script)
            self.assertNotIn(b"import tkinter", script)
            self.assertIn(b"class TerminalShare", script)
            for name in archive.namelist():
                data = archive.read(name)
                for secret in (KEY, OWNER["password"], ADMIN_TOKEN):
                    self.assertNotIn(secret.encode(), data)
        pyz = self.root / "client.pyz"
        pyz.write_bytes(payload)
        env = dict(HOME=str(self.root), PATH=os.environ["PATH"])

        def call(*args):
            return subprocess.check_output(
                [sys.executable, "-I", str(pyz), *args], env=env, text=True, timeout=8
            )

        self.assertIn("config-menu", call("--help"))
        self.assertIn(updates.VERSION, call("--version"))
        registration = self.root / "machine.toml"
        registration.write_text(
            f'url="{URL}"\nmachine="testpc"\ntoken="{KEY}"\nagent_work=true\n'
        )
        call("import", str(registration))
        status = call("status")
        self.assertNotIn(KEY, status)
        self.assertFalse(json.loads(status)["settings"]["commands"])
        self.assertEqual(
            (self.root / ".config/allmachine/cli/machine.json").stat().st_mode & 0o777,
            0o600,
        )

    def test_cli_update_pins_server_and_keeps_settings(self):
        import hashlib

        from allmachine.download import cli_package

        archive = cli_package(URL)
        machine = dict(server=URL)
        manifest = dict(version="15.0.0", sha256=hashlib.sha256(archive).hexdigest())
        target = self.root / "allmachine"
        with patch.object(headless, "BIN", target):
            with patch.object(
                updates, "read", side_effect=[json.dumps(manifest), b"bad"]
            ):
                with self.assertRaises(ValueError):
                    headless.upgrade(machine)
            self.assertFalse(target.exists())
            with patch.object(
                updates, "read", side_effect=[json.dumps(manifest), archive]
            ):
                self.assertTrue(headless.upgrade(machine))
            self.assertEqual(target.read_bytes(), archive)
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            with patch.object(
                updates, "read", side_effect=[json.dumps(manifest), archive]
            ):
                with self.assertRaises(ValueError):
                    headless.upgrade(dict(server="https://other.invalid"))

    def test_terminal_relay_is_separate_and_admin_by_default(self):
        self.operator()
        host_url = "wss://test.example.org/api/terminal-host"
        viewer = "wss://test.example.org/api/terminal/testpc"
        with self.admin.websocket_connect(host_url, headers=ORIGIN) as host:
            host.send_json(dict(machine="testpc", key=KEY))
            self.assertEqual(host.receive_text(), "ready")
            for who, headers in [
                (self.browser, ORIGIN),
                (self.admin, dict(origin="https://bad.invalid")),
            ]:
                with (
                    self.assertRaises(WebSocketDisconnect),
                    who.websocket_connect(viewer, headers=headers),
                ):
                    pass
            self.assertNotIn(
                "terminal", self.browser.get("/api/state").json()["machines"][0]
            )
            advertised = self.admin.get("/api/state").json()["machines"][0]
            self.assertEqual(advertised["terminal"], "ready")
            self.assertNotIn("remote", advertised)
            with self.admin.websocket_connect(viewer, headers=ORIGIN) as session:
                self.assertEqual(host.receive_text(), "start")
                host.send_bytes(b"test output")
                self.assertEqual(session.receive_bytes(), b"test output")
                with (
                    self.assertRaises(WebSocketDisconnect),
                    self.admin.websocket_connect(viewer, headers=ORIGIN),
                ):
                    pass
                self.post("logout", {})
                with self.assertRaises(WebSocketDisconnect):
                    session.receive_bytes()
                with self.assertRaises(WebSocketDisconnect):
                    host.receive_bytes()
