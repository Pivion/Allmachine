"""Installers, permission boundaries and desktop/headless compatibility."""

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import client, console_menu, headless, updates
from allmachine.common import DEVICE_SWITCHES
from allmachine.devices import Devices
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

    def enroll(self, kind="cli", **flags):
        setup = self.profile(**flags)
        headers = self.download(dict(kind=kind, setup=setup))
        raw = self.browser.get("/api/install", headers=headers)
        self.assertEqual(raw.status_code, 200)
        # Whoever sits at the computer is asked. Only a guest made here is not.
        self.assertNotIn("--approved", raw.text)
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

    def temporary(self, **changes):
        setup = dict(
            name="Borrowed laptop",
            hours=2,
            settings=dict(
                metrics=True, commands=True, terminal=True, desktop=True, timeout=600
            ),
        )
        setup.update(changes)
        return dict(kind="temporary", setup=setup)

    def start_temporary(self, **changes):
        headers = self.download(self.temporary(**changes))
        raw = self.browser.get("/api/install", headers=headers)
        self.assertEqual(raw.status_code, 200)
        # It runs from the throwaway folder. Nothing is installed.
        self.assertIn("python3 -I client.pyz temporary --profile setup.json", raw.text)
        self.assertNotIn("client.pyz install", raw.text)
        blob = raw.text.split("<<'ALLMACHINE_PROFILE'\n")[1].splitlines()[0]
        data = json.loads(base64.b64decode(blob))
        self.assertEqual(data.pop("server"), URL)
        claim = dict(code=data.pop("code"), setup=data)
        machine = self.post("device-enroll", claim, who=self.browser)
        self.post("device-enroll", claim, 403, who=self.browser)
        return data, machine

    def listed(self):
        return {m["id"]: m for m in self.admin.get("/api/state").json()["machines"]}

    def test_temporary_machine_registers_for_a_while_and_then_is_gone(self):
        self.operator()
        self.post("install-link", self.temporary(), 403, self.browser)
        self.post("install-link", dict(kind="temporary"), 400)
        for bad in (
            dict(hours=0),
            dict(hours=169),
            dict(hours="2"),
            dict(name=""),
            dict(settings=dict(metrics=True, commands=True)),
            dict(
                settings=dict(
                    metrics=True,
                    commands=True,
                    terminal=False,
                    desktop=False,
                    timeout=600,
                    autostart=True,
                )
            ),
        ):
            self.post("install-link", self.temporary(**bad), 400)
        before = time.time()
        setup, machine = self.start_temporary()
        key = machine["id"]
        self.assertTrue(key.startswith("temp-"))
        self.assertEqual((setup["kind"], setup["hours"]), ("temporary", 2))
        # It can never start by itself or be changed from the dashboard later.
        for never in ("autostart", "remote_config", "remote_updates"):
            self.assertFalse(setup["settings"][never])
        self.assertAlmostEqual(machine["expires"], before + 7200, delta=30)
        self.assertEqual(self.listed()[key]["expires"], machine["expires"])
        self.assertIsNone(self.listed()["testpc"]["expires"])
        who = dict(machine=key, key=machine["key"])
        self.assertEqual(
            self.post("device-temporary", who, who=self.browser)["expires"],
            machine["expires"],
        )
        self.post("device-temporary", dict(who, key="x" * 48), 401, self.browser)
        # The key opens machine channels only: no page and no API of a person.
        guest = self.new_browser()
        for auth in ("Bearer " + machine["key"], machine["key"]):
            reply = guest.get("/api/state", headers={"authorization": auth})
            self.assertEqual(reply.status_code, 401)
        guest.cookies.set("__Host-allmachine", machine["key"])
        self.assertEqual(guest.get("/api/state").status_code, 401)
        self.assertEqual(guest.get("/api/settings").status_code, 401)
        # No key to replace, and a permanent machine cannot be ended this way.
        self.post("machine", dict(op="rotate", id=key), 400)
        self.post("machine", dict(op="end", id="testpc"), 400)
        self.assertIn("testpc", self.listed())
        # When its time is up the key stops working everywhere and it is removed.
        with patch("allmachine.registry.time.time", return_value=before + 7300):
            self.post("device-temporary", who, 401, self.browser)
            self.assertNotIn(key, self.listed())
        self.assertNotIn(key, self.listed())
        self.post("device-temporary", who, 401, self.browser)
        fresh = create_app(dict(url=URL, machines={}), self.root / "db.sqlite")
        # A restart does not bring it back.
        self.assertNotIn(key, fresh.state.queue.machines)

    def test_temporary_machine_ends_from_either_side(self):
        _, first = self.start_temporary()
        _, second = self.start_temporary(hours=168)
        self.assertNotEqual(first["id"], second["id"])
        leaving = dict(machine=first["id"], key=first["key"], op="end")
        self.post("device-temporary", dict(leaving, key="y" * 48), 401, self.browser)
        self.assertEqual(self.post("device-temporary", leaving, who=self.browser), dict(ended=True))
        self.assertNotIn(first["id"], self.listed())
        self.post("device-temporary", leaving, 401, self.browser)
        self.operator()
        self.post("machine", dict(op="end", id=second["id"]), 403, self.browser)
        self.post("machine", dict(op="end", id=second["id"]))
        self.assertNotIn(second["id"], self.listed())
        check = dict(machine=second["id"], key=second["key"])
        self.post("device-temporary", check, 401, self.browser)

    def test_temporary_package_can_share_a_desktop_and_the_headless_one_cannot(self):
        from allmachine import download

        def source(package):
            data = package[package.index(b"PK") :]
            return ZipFile(io.BytesIO(data)).read("allmachine/client.py")

        self.assertIn(b"class ScreenShare", source(download.cli_package(URL, desktop=True)))
        self.assertNotIn(b"class ScreenShare", source(download.cli_package(URL)))

    def test_temporary_run_stops_at_its_time_and_when_ended_elsewhere(self):
        self.assertEqual(headless.duration(4 * 3600), "4 h")
        self.assertEqual(headless.duration(5400), "1 h 30 min")
        self.assertEqual(headless.duration(20), "1 min")
        self.assertEqual(headless.duration(72 * 3600), "3 days")
        machine = dict(server=URL, machine="temp-1", token="k" * 48)
        run = headless.TemporaryRuntime(machine, time.time() + 600)
        with patch.object(headless.client, "Portal") as portal:
            portal.return_value.call.return_value = dict(expires=int(time.time()) + 300)
            run.poll()
            self.assertFalse(run.stop.is_set())
            # The server's end time wins when it is earlier.
            self.assertLess(run.expires, time.time() + 301)
            portal.return_value.call.side_effect = PermissionError("revoked")
            run.poll()
        self.assertTrue(run.stop.is_set())
        self.assertIn("dashboard", run.ended)
        self.assertTrue(run.give_up.is_set())
        late = headless.TemporaryRuntime(machine, time.time() - 1)
        late.poll()
        self.assertTrue(late.stop.is_set())
        self.assertIn("time", late.ended)
        self.assertTrue(late.give_up.is_set())
        self.assertEqual(late.folders.available(), [])

    def test_windows_gets_a_powershell_installer_with_the_same_guarantees(self):
        import hashlib
        import re

        headers = self.download(dict(kind="windows"))
        raw = self.browser.get("/api/install", headers=headers)
        self.assertEqual(raw.status_code, 200)
        text = raw.text
        self.assertIn("function Install-Allmachine", text)
        self.assertNotIn("#!/bin/sh", text)
        self.assertNotIn(KEY, text)
        # Every byte is checked before anything is unpacked.
        blob = text.split("$payload = @'\n")[1].split("'@")[0]
        payload = base64.b64decode(blob)
        self.assertIn("'" + hashlib.sha256(payload).hexdigest() + "'", text)
        names = ZipFile(io.BytesIO(payload)).namelist()
        self.assertIn("Allmachine/allmachine/linux.py", names)
        self.assertIn("Allmachine/run.py", names)
        self.assertIn("$profile64 = ''", text)
        self.assertEqual(self.browser.get("/api/install", headers=headers).status_code, 403)
        # Registered during installation: the same one-use profile, as the graphical client.
        wanted = self.profile(commands=True, autostart=True)
        headers = self.download(dict(kind="windows", setup=wanted))
        text = self.browser.get("/api/install", headers=headers).text
        data = json.loads(base64.b64decode(re.search(r"\$profile64 = '([A-Za-z0-9+/=]+)'", text)[1]))
        self.assertEqual((data["kind"], data["id"], data["server"]), ("client", "new-machine", URL))
        claim = dict(code=data.pop("code"), setup={k: v for k, v in data.items() if k != "server"})
        self.assertEqual(self.post("device-enroll", claim, who=self.browser)["id"], "new-machine")
        # What Windows cannot do yet is not offered.
        # The terminal and desktop sharing can be asked for, unlike on a headless server.
        both = dict(self.profile(terminal=True, desktop=True), id="another")
        self.download(dict(kind="windows", setup=both))

    def test_packages_cut_from_the_client_still_define_everything_they_use(self):
        """The headless and temporary packages are the client with sections
        cut out. A name used in what is left but defined in what was cut only
        fails when that line runs, on someone's server."""
        import ast
        import builtins

        from allmachine import download

        for desktop in (False, True):
            package = download.cli_package(URL, desktop=desktop)
            source = ZipFile(io.BytesIO(package[package.index(b"PK") :])).read("allmachine/client.py")
            tree = ast.parse(source)
            defined = set(dir(builtins)) | {"__file__"}
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    defined.add(node.name)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    defined.update(a.asname or a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    defined.add(node.id)
                elif isinstance(node, ast.arg):
                    defined.add(node.arg)
                elif isinstance(node, ast.ExceptHandler) and node.name:
                    defined.add(node.name)
            used = {
                n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
            }
            self.assertEqual(sorted(used - defined), [], "desktop sharing kept" if desktop else "headless")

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

    def test_the_folders_switch_travels_beside_the_settings(self):
        info = self.enroll(kind="client", remote_config=True)
        settings = {k: headless.DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")}
        machine = dict(
            server=URL, machine=info["id"], token=info["key"],
            managed=dict(kind="client", settings=settings, applied=0, checked=0,
                         grants=dict(remote_config=True, remote_updates=False)),
        )  # fmt: skip
        seen = []

        def call(portal, action, body):
            seen.append(body)
            return self.post(action, body, who=self.browser)

        def known():
            return self.admin.get("/api/settings").json()["installations"][info["id"]].get("folder_service")

        configure = dict(machine=info["id"], op="configure", settings=settings)
        with patch.object(client.Portal, "call", call):
            # An older client says nothing, and cannot be asked. Nor is the strict list any longer.
            client.device_poll(machine)
            self.assertIsNone(known())
            self.assertEqual(set(seen[-1]["settings"]), {*DEVICE_SWITCHES, "timeout"})
            self.post("device-config", dict(configure, folders=False), 409)
            # One that has the switch reports it, whatever was asked for before.
            for on in (True, False, True):
                self.assertNotIn("folders", client.device_poll(machine, folders=on))
                self.assertIs(known(), on)
            self.post("device-config", dict(configure, folders=False))
            new = client.device_poll(machine, folders=True)
            self.assertEqual((new["folders"], new["applied"]), (False, 1))
            # Until it was applied, what the client says does not undo it.
            self.assertIs(known(), False)
            machine["managed"]["applied"] = 1
            client.device_poll(machine, folders=False)
            self.assertIs(known(), False)
            # Other settings leave it alone.
            self.post("device-config", dict(configure, settings=dict(settings, commands=True)))
            self.assertIs(client.device_poll(machine, folders=False)["folders"], False)
        # A server that does not know it yet answers without it.
        reply = dict(revision=2, update=0, desired=settings)
        with patch.object(client.Portal, "call", return_value=reply):
            self.assertNotIn("folders", client.device_poll(machine, folders=True))

    def test_a_new_client_can_be_registered_with_every_service(self):
        for wrong in (dict(folders=1), dict(other=True), []):
            self.post("install-link", dict(kind="client", setup=dict(self.profile(), services=wrong)), 400)
        self.post("install-link", dict(kind="cli", setup=dict(self.profile(), services=dict(folders=True))), 400)
        setup = dict(self.profile(), services=dict(folders=False, tunnels=True))
        self.post("install-link", dict(kind="client", setup=setup))
        chosen = Devices(self.app.state.queue, None).options("client", setup)
        self.assertEqual(chosen["services"], dict(folders=False, tunnels=True))
        path, target = self.root / "setup.json", self.root / "config/machine.json"
        path.write_text(json.dumps(dict(chosen, server=URL, code="x")))
        sent = []

        def call(portal, action, body):
            sent.append(body)
            return dict(id=chosen["id"], url=URL, key=KEY)

        with patch.object(client.Portal, "call", call), patch.object(client, "terminal_requirements", return_value=[]), patch("builtins.print") as said:
            client.provision(path, "client", target, approved=True)
        self.assertEqual(sent[0]["setup"], chosen)
        self.assertIn("port tunnels", str(said.call_args_list))
        self.assertTrue(client.tunnel_settings(target.parent)["enabled"])
        self.assertIs(json.loads((target.parent / "preferences.json").read_text())["folders"], False)
        self.assertEqual(json.loads(target.read_text())["managed"]["settings"]["worker"], True)

    def test_the_terminal_menu_lists_the_services_a_client_has(self):
        services = ["folders", "commands", "terminal", "desktop", "tunnels"]
        order = [key for key, *_ in console_menu.OPTIONS]
        self.assertEqual([key for key in order if key in services], services)
        for key in ("metrics", "autostart", "remote_config"):
            self.assertGreater(order.index(key), order.index("tunnels"))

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

    def test_new_registration_links_existing_sign_in(self):
        self.post("login", dict(**OWNER, launcher=True), who=self.browser)
        saved = self.post(
            "remember-launcher", dict(kind="desktop", device="Linux"), who=self.browser
        )
        self.post(
            "machine", dict(op="create", id="newpc", name="New PC"), who=self.browser
        )
        self.assertEqual(
            self.admin.get("/api/settings").json()["saved_logins"][0]["machine"],
            "newpc",
        )
        self.post("machine", dict(op="delete", id="newpc"))
        self.post("resume-launcher", saved, 401, self.new_browser())

    def test_scoped_login_session_and_rotation(self):
        import sqlite3
        from contextlib import closing

        from allmachine.accounts import digest

        opts = dict(machine="testpc", kind="cli", device="Linux", key=KEY)
        self.post("remember-launcher", opts, 403)
        self.post("login", dict(**OWNER, launcher=True), who=self.browser)
        self.post("remember-launcher", dict(opts, key="incorrect"), 403, self.browser)
        saved = self.post("remember-launcher", opts, who=self.browser)
        with closing(sqlite3.connect(self.root / "db.sqlite")) as db:
            self.assertEqual(
                db.execute("SELECT secret FROM launcher_logins").fetchone()[0],
                digest(saved["secret"]),
            )
        details = self.admin.get("/api/settings").json()
        self.assertNotIn(saved["secret"], str(details))
        self.assertEqual(details["saved_logins"][0]["id"], saved["id"])
        restored = self.new_browser()
        self.post("resume-launcher", dict(secret="x" * 64), 401, restored)
        self.post("resume-launcher", saved, who=restored)
        self.assertEqual(restored.get("/api/settings").status_code, 403)
        self.assertEqual(set(restored.get("/api/state").json()), {"machines"})
        self.post("machine", dict(op="rotate", id="testpc"), 403, restored)
        self.post("remember-launcher", opts, 403, restored)
        self.post("renew-launcher", {}, who=restored)
        self.post("machine", dict(op="rotate", id="testpc"))
        for browser in (restored, self.browser):
            self.assertEqual(browser.get("/api/client-info").status_code, 401)
        self.post("resume-launcher", saved, 401, restored)

    def test_saved_session_disabled_or_expired(self):
        from allmachine.accounts import transaction

        opts = dict(kind="desktop", device="Workstation")
        self.post("login", dict(**OWNER, launcher=True), who=self.browser)
        saved = self.post("remember-launcher", opts, who=self.browser)
        with transaction(self.root / "db.sqlite") as db:
            db.execute("UPDATE launcher_logins SET expires=0")
        self.post("resume-launcher", saved, 401, self.new_browser())
        self.post("login", dict(**OWNER, launcher=True), who=self.browser)
        saved = self.post("remember-launcher", opts, who=self.browser)
        general = self.admin.get("/api/settings").json()["configuration"]["general"]
        self.post(
            "configure",
            dict(section="general", values=dict(general, renew_launchers=False)),
        )
        self.post("resume-launcher", saved, 401, self.new_browser())
        self.assertFalse(self.admin.get("/api/settings").json()["saved_logins"])
        self.assertEqual(self.browser.get("/api/client-info").status_code, 401)

    def test_folder_permission_and_path_limits(self):
        poll = dict(
            machine="testpc",
            kind="cli",
            key=KEY,
            version=updates.VERSION,
            applied=0,
            checked=0,
            remote_config=True,
            remote_updates=False,
            settings={k: headless.DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")},
        )
        sync = dict(
            machine="testpc",
            key=KEY,
            roots=[dict(id="a" * 32, name="Games", desktop=False)],
            shares=[],
        )
        self.post("folder-sync", sync, 403)
        self.post("device-poll", poll)
        self.post("folder-sync", dict(sync, key="bad"), 403)
        self.post("folder-sync", sync)
        self.post(
            "manage",
            dict(
                name="guest", password=OWNER["password"], op="create", role="operator"
            ),
        )
        self.post(
            "login", dict(name="guest", password=OWNER["password"]), who=self.browser
        )
        body = dict(
            machine="testpc", op="publish", source="a" * 32, user="owner", path="One"
        )
        self.post("device-folders", body, 403, self.browser)
        for path in (
            "",
            "/tmp",
            "../secret",
            "foo//bar",
            "foo/../secret",
            ".ssh",
            "./secret",
        ):
            self.post("device-folders", dict(body, path=path), 400)
        self.post("device-folders", dict(body, desktop=True), 403)
        self.post("device-folders", dict(body, user="guest"), 409)
        self.post("device-folders", dict(body, source="b" * 32), 409)
        self.post("device-folders", body)
        self.assertEqual(len(self.post("folder-sync", sync)["requests"]), 1)
        self.post("device-poll", dict(poll, remote_config=False))
        self.post("folder-sync", sync, 403)
        self.post("device-poll", poll)
        self.assertFalse(self.post("folder-sync", sync)["requests"])

    def test_child_directory_and_pinning(self):
        config = self.root / "cli"
        parent = self.root / "Projects"
        child = parent / "Game"
        child.mkdir(parents=True)
        (parent / "link").symlink_to(self.root)
        machine = dict(machine="testpc", token=KEY, server=URL)
        client.change_parent(config, machine, "owner", path=parent)
        roots = client.approved_roots(config, machine, "owner")
        self.assertFalse(
            client.approved_roots(config, dict(machine, token="changed"), "owner")
        )
        self.assertFalse(client.approved_roots(config, machine, "guest"))

        def publication(**kwargs):
            request = dict(
                source=next(iter(roots)), id="c" * 32, desktop=False, path="Game"
            )
            return client.managed_publication(
                config, machine, "owner", roots, dict(request, **kwargs)
            )

        self.assertEqual(publication()["root"], str(child))
        for path in (
            "",
            "..",
            "../Projects/Game",
            "link/Projects/Game",
            "/",
            "/etc",
            "Ghost",
            "Game/.config",
        ):
            with self.assertRaises((ValueError, OSError)):
                publication(path=path)
        with self.assertRaises(ValueError):
            publication(desktop=True)
        child.rename(parent / "Previous")
        child.mkdir()
        with self.assertRaises(ValueError):
            publication()
        parent.rename(self.root / "Previous")
        child.mkdir(parents=True)
        with self.assertRaises(ValueError):
            publication(id="d" * 32)

    def test_update_feedback_and_acknowledgement(self):
        poll = dict(
            machine="testpc",
            kind="cli",
            key=KEY,
            version=updates.VERSION,
            applied=0,
            checked=0,
            remote_config=True,
            remote_updates=True,
            settings={k: headless.DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")},
        )
        self.post("device-poll", poll)
        self.post(
            "device-config",
            dict(
                machine="testpc",
                op="configure",
                settings=dict(poll["settings"], terminal_sudo=True),
            ),
            400,
        )
        self.post(
            "device-config", dict(machine="testpc", op="update", restart_folders=True)
        )

        def status():
            return self.admin.get("/api/device-status").json()["installations"][
                "testpc"
            ]

        self.assertEqual(self.browser.get("/api/device-status").status_code, 401)
        self.post("device-poll", dict(poll, update_request=0, update_status="job"))
        self.assertNotIn("update_status", status())
        request = self.post(
            "device-poll", dict(poll, update_request=1, update_status="terminal")
        )
        self.assertTrue(request["restart_folders"])
        self.assertEqual(status()["update_status"], "terminal")
        self.post(
            "device-poll",
            dict(poll, update_request=1, update_status="unknown or sensitive"),
        )
        self.assertEqual(status()["update_status"], "terminal")
        self.post("device-poll", dict(poll, checked=1))
        self.assertNotIn("update_status", status())
        self.assertNotIn("restart_folders", status())
        self.assertEqual(status()["checked"], status()["update"])

    def test_terminal_sudo_is_local_only_and_preserves_service_customizations(self):
        machine = dict(
            machine="testpc",
            token=KEY,
            server=URL,
            managed=dict(settings=dict(terminal=True), grants={}),
        )
        unit = self.root / "unit"
        binary = self.root / "allmachine"
        binary.touch()
        with (
            patch.object(headless, "UNIT", unit),
            patch.object(headless, "BIN", binary),
            patch.object(headless, "KEY", self.root / "machine.json"),
            patch.object(headless, "systemctl") as ctl,
        ):
            unit.write_text(headless.OLD_SERVICE)
            headless.set_terminal_sudo(machine, True)
            self.assertEqual(unit.read_text(), headless.SERVICE)
            ctl.assert_called_once_with("daemon-reload")
            self.assertTrue(headless.key()["terminal_sudo"])
            self.assertNotIn("terminal_sudo", headless.options(headless.key()))
            unit.write_text("custom")
            headless.set_terminal_sudo(machine, False)
            self.assertFalse(headless.key()["terminal_sudo"])
            self.assertEqual(unit.read_text(), "custom")

    def test_worker_and_terminal_thread_policies(self):
        import queue

        def flag():
            return next(
                int(s.split()[1])
                for s in Path("/proc/thread-self/status").read_text().splitlines()
                if s.startswith("NoNewPrivs:")
            )

        reports = queue.Queue()

        def worker(config, stop, notify):
            reports.put(("worker", flag()))
            stop.wait(10)

        def terminal(session, machine, cert, notify):
            reports.put(("terminal", flag()))
            session.stop_event.wait(10)

        settings = dict(headless.DEFAULTS, terminal=True, worker=True)
        machine = dict(
            machine="testpc",
            token=KEY,
            server=URL,
            managed=dict(settings=settings, grants={}),
        )
        runtime = headless.Runtime(machine, headless.parser().parse_args(["run"]))
        with (
            patch.object(client, "terminal_requirements", return_value=[]),
            patch.object(client, "start_worker", side_effect=worker),
            patch.object(
                client.TerminalShare, "serve", autospec=True, side_effect=terminal
            ),
        ):
            try:
                runtime.apply()
                self.assertEqual(
                    dict(reports.get(timeout=3) for _ in range(2)),
                    {"worker": 1, "terminal": 1},
                )
                machine["terminal_sudo"] = True
                runtime.apply()
                self.assertEqual(reports.get(timeout=3), ("terminal", flag()))
                runtime.stop_worker()
                runtime.apply()
                self.assertEqual(reports.get(timeout=3), ("worker", 1))
                machine["terminal_sudo"] = False
                runtime.apply()
                self.assertEqual(reports.get(timeout=3), ("terminal", 1))
            finally:
                runtime.stop_worker()
                runtime.stop_terminal()

    def test_graphical_installation_bundles_cli_and_preserves_existing_command(self):
        from allmachine.download import client_zip

        base = self.root / ".local/share/allmachine"
        base.mkdir(parents=True)
        env = dict(
            os.environ,
            HOME=str(self.root),
            PYTHONPATH=str(base),
            QT_QPA_PLATFORM="offscreen",
        )
        with ZipFile(io.BytesIO(client_zip(URL, None))) as archive:
            for name in archive.namelist():
                target = base / Path(name).relative_to("Allmachine")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))

        def install():
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from allmachine.linux import install_command; install_command()",
                ],
                cwd=base,
                env=env,
                check=True,
            )

        install()
        binary = self.root / ".local/bin/allmachine"

        def run(*args):
            return subprocess.check_output(
                [str(binary), *args], cwd=self.root, env=env, text=True
            )

        self.assertIn("config-menu", run("--help"))
        self.assertNotIn("terminal-sudo", run("--help"))
        self.assertIn(updates.VERSION, run("--version"))
        client.private_json(
            self.root / ".config/allmachine/machine.json",
            dict(machine="existing", server=URL, token=KEY),
        )
        data = run("status")
        self.assertNotIn(KEY, data)
        self.assertEqual(json.loads(data)["machine"], "existing")
        self.assertFalse((self.root / ".config/allmachine/cli").exists())
        binary.unlink()
        binary.write_text("unrelated")
        install()
        self.assertEqual(binary.read_text(), "unrelated")
        self.assertTrue(binary.with_name("allmachine-gui").is_symlink())

    def test_headless_update_wait_and_reconnect(self):
        self.enterContext(patch.object(headless, "KEY", self.root / "machine.json"))
        machine = dict(
            server=URL,
            machine="testpc",
            token=KEY,
            managed=dict(
                kind="cli",
                settings=dict(autostart=False),
                grants=dict(remote_config=False, remote_updates=True),
                applied=0,
                checked=0,
            ),
        )
        client.private_json(headless.KEY, machine)
        runtime = headless.Runtime(machine, headless.parser().parse_args(["run"]))
        runtime.folders.tunnels["x"] = object()

        def poll(machine, **_):
            return dict(machine["managed"], checked=1, restart_folders=True)

        with (
            patch.object(client, "device_poll", side_effect=poll),
            patch.object(headless, "upgrade", return_value=True) as upgrade,
        ):
            runtime.terminal_status = "Terminal in use"
            runtime.poll()
            self.assertEqual(runtime.update_feedback, (1, "terminal"))
            self.assertFalse(runtime.reexec)
            self.assertEqual(headless.key()["managed"]["checked"], 0)
            upgrade.assert_called_once_with(machine, check=True)
            runtime.terminal_status = "Ready"
            runtime.poll()
            self.assertTrue(runtime.reexec)
            self.assertEqual(headless.key()["managed"]["checked"], 1)
            self.assertNotIn("restart_folders", headless.key()["managed"])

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

    def test_session_type_names_how_the_client_runs(self):
        from allmachine import worker

        for env, expected in [
            (dict(WAYLAND_DISPLAY="wayland-1", DISPLAY=":1"), "wayland"),
            (dict(XDG_SESSION_TYPE="wayland"), "wayland"),
            (dict(DISPLAY=":0"), "x11"),
            ({}, "headless"),
        ]:
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(worker.session_type(), expected)
                self.assertEqual(worker.system_details()["session"], expected)

    def test_service_that_stops_at_logout_is_reported(self):
        def loginctl(answer):
            return patch.object(
                headless.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, stdout=answer + "\n"),
            )

        with loginctl("no"):
            self.assertIs(headless.stays_after_logout(), False)
            with patch("sys.stderr", io.StringIO()) as err:
                headless.linger_note()
            self.assertIn("loginctl enable-linger", err.getvalue())
        with loginctl("yes"):
            self.assertIs(headless.stays_after_logout(), True)
            with patch("sys.stderr", io.StringIO()) as err:
                headless.linger_note()
            self.assertEqual(err.getvalue(), "")
        with loginctl(""):
            self.assertIsNone(headless.stays_after_logout())
        with patch.object(headless.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(headless.stays_after_logout())

    def test_automatic_startup_keeps_the_service_after_logout(self):
        calls = []
        state = ["no"]

        def run(cmd, **_):
            calls.append(cmd)
            if "enable-linger" in cmd:
                state[0] = "yes"
            return subprocess.CompletedProcess(cmd, 0, stdout=state[0] + "\n")

        with patch.object(headless.subprocess, "run", side_effect=run):
            self.assertIs(headless.keep_after_logout(), True)
            self.assertEqual(
                [c for c in calls if "enable-linger" in c],
                [["loginctl", "--no-ask-password", "enable-linger", headless.getpass.getuser()]],
            )
            calls.clear()
            self.assertIs(headless.keep_after_logout(), True)
            self.assertFalse([c for c in calls if "enable-linger" in c])

        def refused(cmd, **_):
            return subprocess.CompletedProcess(cmd, 1, stdout="no\n")

        with patch.object(headless.subprocess, "run", side_effect=refused):
            self.assertIs(headless.keep_after_logout(), False)

    def test_cli_update_pins_server_and_keeps_settings(self):
        import hashlib

        from allmachine.download import cli_package

        archive = cli_package(URL)
        machine = dict(server=URL)
        manifest = dict(version="15.0.0", sha256=hashlib.sha256(archive).hexdigest())
        target = self.root / "allmachine"
        with patch.object(headless, "BIN", target):
            with patch.object(
                updates, "read", side_effect=[json.dumps(manifest), OSError("no change log"), b"bad"]
            ):
                with self.assertRaises(ValueError):
                    headless.upgrade(machine)
            self.assertFalse(target.exists())
            with patch.object(
                updates, "read", side_effect=[json.dumps(manifest), OSError("no change log"), archive]
            ):
                self.assertTrue(headless.upgrade(machine))
            self.assertEqual(target.read_bytes(), archive)
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            with patch.object(
                updates, "read", side_effect=[json.dumps(manifest), OSError("no change log"), archive]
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
                # Reply to the close frame as the client does. Exiting the
                # test context before the relay unregisters cancels its task.
                host.close(1000)
                for _ in range(100):
                    if "testpc" not in self.app.state.queue.terminals:
                        break
                    time.sleep(0.01)
                self.assertNotIn("testpc", self.app.state.queue.terminals)
