import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import uvicorn
from starlette.testclient import TestClient

from allmachine import client, linux, worker
from allmachine.server import create_app

USER = {"name": "demo-admin", "password": "testing-only-password"}
TOKEN = "temporary-setup"
SOURCE = "192.168.10.8:/pool/projects"


class ClientTests(unittest.TestCase):
    def test_existing_install(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "preferences.json"
            client.private_json(
                path,
                dict(
                    kind="nas",
                    root="/mnt/myshare",
                    source=SOURCE,
                    editor=["/usr/bin/test"],
                ),
            )
            settings = client.settings(path, dict(url="https://work.example.org"))
            self.assertEqual(settings["places"][0]["source"], SOURCE)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(settings["editor"], ["/usr/bin/test"])

    def test_choose_connection(self):
        public = "https://work.example.org"
        profile = dict(lan="https://192.168.10.5:8791")
        self.assertEqual(client.route(profile, public, "auto", True), profile["lan"])
        self.assertEqual(client.route(profile, public, "auto", False), public)
        self.assertEqual(client.route(profile, public, "remote", True), public)
        with self.assertRaises(ValueError):
            client.route(profile, public, "direct", False)
        with self.assertRaises(ValueError):
            client.Portal("http://work.example.org")

    def test_automount_plan(self):
        for target in [
            "1.1.1.1:/mnt/share",
            "host:/",
            "host:/../etc",
            "host:/mnt/../etc",
            "host:/mnt/drive,bind",
            "-bad:/export",
        ]:
            with self.assertRaises(ValueError):
                client.mount_command(target)
        command = client.mount_command(SOURCE)
        self.assertIn("--automount=yes", command)
        self.assertIn("--options=vers=4,hard,nosuid,nodev", command)
        self.assertEqual(command[-1], str(client.mount_target(SOURCE)))
        self.assertEqual(
            client.source_plan(dict(source=SOURCE + "[/work]", folder="games")),
            (SOURCE, "work/games"),
        )
        with self.assertRaises(ValueError):
            client.source_plan(dict(source=SOURCE, folder="../other"))
        with patch("allmachine.client.local_route", return_value="wg0"):
            self.assertEqual(client.private_source(SOURCE, None, False, "wg0"), SOURCE)
            with self.assertRaises(ValueError):
                client.private_source(SOURCE, None, False, "tun1")
            with self.assertRaises(ValueError):
                client.private_source(SOURCE, None, False)
            self.assertEqual(
                client.private_source(SOURCE, "https://192.168.10.10:8791", True),
                SOURCE,
            )
            with self.assertRaises(ValueError):
                client.private_source("1.1.1.1:/public", None, False, "wg0")

    def test_automount_requires_approval_and_rechecks_source(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root)
            (target / "Game").mkdir()
            absent = subprocess.CompletedProcess([], 1)
            success = subprocess.CompletedProcess([], 0)
            mounted = dict(source=SOURCE, root=root, mount=root, kind="nas")
            with (
                patch("allmachine.client.mount_target", return_value=target),
                patch(
                    "allmachine.client.network_root", return_value=mounted
                ) as root_check,
                patch(
                    "allmachine.client.subprocess.run",
                    side_effect=[absent, absent, success, success],
                ) as call,
                patch("pathlib.Path.is_file", return_value=True),
            ):
                with self.assertRaises(ValueError):
                    client.mount_nfs(SOURCE, "")
                self.assertEqual(call.call_count, 1)
                result = client.mount_nfs(SOURCE, "Game", authorize=True)
                self.assertEqual(result["root"], str(target / "Game"))
                self.assertEqual(
                    call.call_args_list[2].args[0], client.mount_command(SOURCE)
                )
                root_check.return_value = {**mounted, "source": "nas:/unrelated"}
                with self.assertRaises(ValueError):
                    client.mount_nfs(SOURCE, "")

    def test_monitor_and_commands(self):
        self.assertIn("memory", worker.Resources().read())
        self.assertEqual(
            client.approve_task("App", "Test", "/usr/bin/printf", '"a b" ; date'),
            ["/usr/bin/printf", "a b", ";", "date"],
        )
        with self.assertRaises(ValueError):
            client.approve_task("App", "Test", "relative", "")

    def test_profile_and_telemetry_permissions(self):
        url = "https://work.example.org"
        cfg = dict(
            url=url,
            machines={"desk": dict(name="Desk", token="A" * 40)},
            lan_ip="192.168.10.2",
            lan_cert=dict(pem="public cert", fingerprint="abcd"),
        )
        with tempfile.TemporaryDirectory() as temp:
            with TestClient(
                create_app(cfg, Path(temp) / "queue.sqlite", setup_token=TOKEN),
                base_url=url,
            ) as c:

                def post(path, data):
                    return c.post("/api/" + path, json=data, headers={"origin": url})

                self.assertEqual(c.get("/api/client-info").status_code, 401)
                post("setup", {**USER, "token": TOKEN})
                profile = c.get("/api/client-info").json()
                self.assertTrue(profile["can_register"])
                self.assertNotIn("A" * 40, str(profile))
                headers = {"authorization": "Bearer " + "A" * 40}
                for value, code in [(101, 400), (True, 400), (65, 200)]:
                    result = c.post(
                        "/api/worker",
                        headers=headers,
                        json=dict(
                            machine="desk",
                            projects={},
                            mounted=False,
                            metrics=dict(cpu=value),
                        ),
                    )
                    self.assertEqual(result.status_code, code)
                self.assertEqual(
                    c.get("/api/state").json()["machines"][0]["metrics"], dict(cpu=65)
                )
                post(
                    "manage", {**USER, "name": "view", "op": "create", "role": "viewer"}
                )
                post("login", {**USER, "name": "view"})
                profile = c.get("/api/client-info").json()
                self.assertFalse(profile["can_register"])
                self.assertFalse(profile["locations"])
                self.assertEqual(
                    c.get("/api/state").json()["machines"][0]["metrics"], {}
                )


@unittest.skipUnless(
    linux.W and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
    "Run with PySide6 and QT_QPA_PLATFORM=offscreen",
)
class NativeWorkflowTest(unittest.TestCase):
    def test_gui_and_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Work" / "Example").mkdir(parents=True)
            cert, key = root / "test.crt", root / "test.key"
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:prime256v1",
                    "-noenc",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=127.0.0.1",
                    "-addext",
                    "subjectAltName=IP:127.0.0.1",
                    "-out",
                    str(cert),
                    "-keyout",
                    str(key),
                ],
                stderr=subprocess.DEVNULL,
                check=True,
            )
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            url = f"https://127.0.0.1:{sock.getsockname()[1]}"
            config = dict(url=url, storage={"nas": str(root / "Work")})
            app = create_app(config, root / "jobs.sqlite", setup_token=TOKEN)
            mount = dict(fstype="nfs4", source=SOURCE, target=str(root / "Work"))
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    log_level="error",
                    ssl_certfile=str(cert),
                    ssl_keyfile=str(key),
                    ws="none",
                )
            )
            thread = threading.Thread(
                target=server.run, kwargs=dict(sockets=[sock]), daemon=True
            )
            gui = linux.W.QApplication.instance() or linux.W.QApplication([])

            def wait(predicate, timeout=12):
                end = time.monotonic() + timeout
                while time.monotonic() < end:
                    gui.processEvents()
                    if predicate():
                        return
                    time.sleep(0.04)
                self.fail("Timed out in the native client workflow")

            client.private_json(root / "preferences.json", dict(check_updates=False))
            win = linux.Window(root, root, dict(url=url))
            win.show()
            thread.start()
            try:
                with (
                    patch.dict(os.environ, SSL_CERT_FILE=str(cert)),
                    patch("allmachine.storage.mount", return_value=mount),
                    patch("allmachine.linux.choose", return_value=True),
                    patch(
                        "allmachine.common.subprocess.run",
                        return_value=subprocess.CompletedProcess(
                            [], 0, json.dumps({"filesystems": [mount]})
                        ),
                    ),
                ):
                    wait(lambda: server.started)
                    owner = client.Portal(url)
                    owner.call("setup", {**USER, "token": TOKEN})
                    owner.call(
                        "storage",
                        dict(op="add", storage=dict(name="Shared", kind="nas")),
                    )
                    win.username.setText(USER["name"])
                    win.password.setText(USER["password"])
                    win.login.click()
                    wait(lambda: win.portal)
                    self.assertTrue(win.locations.currentData()["remote"])
                    self.assertEqual(win.locations.currentData()["source"], SOURCE)
                    self.assertNotIn(USER["password"], win.path.read_text())
                    self.assertEqual(win.password.text(), "")
                    win.go("Worker")
                    win.machine_id.setText("testpc")
                    win.machine_name.setText("Test PC")
                    win.register_btn.click()
                    wait(lambda: win.machine)
                    self.assertEqual(win.key_path.stat().st_mode & 0o777, 0o600)
                    win.connections["Shared"] = dict(
                        kind="nas",
                        name="Shared",
                        source=SOURCE,
                        root=str(root / "Work"),
                        mount=str(root / "Work"),
                    )
                    win.refresh_places()
                    wait(lambda: win.files.count())
                    win.worker_source.setCurrentIndex(1)
                    win.task_set()["Example"] = {
                        "Check": client.approve_task(
                            "Example", "Check", "/usr/bin/printf", "passed"
                        )
                    }
                    win.start_btn.click()

                    def live():
                        return next(
                            m
                            for m in owner.call("state")["machines"]
                            if m["id"] == "testpc"
                        )

                    wait(lambda: live()["mounted"])
                    self.assertIn("memory", live()["metrics"])
                    self.assertEqual(live()["projects"], {"Example": ["Check"]})
                    owner.call(
                        "jobs", dict(machine="testpc", project="Example", task="Check")
                    )
                    wait(lambda: owner.call("state")["jobs"][0]["status"] == "success")
                    self.assertEqual(owner.call("state")["jobs"][0]["log"], "passed")
                    win.start_btn.click()
                    wait(lambda: not win.running())
                    win.sign_out()
                    self.assertIsNone(win.portal)
            finally:
                win.stop_event.set()
                if win.worker:
                    win.worker.join(10)
                win.closing = True
                win.close()
                server.should_exit = True
                thread.join(10)
                sock.close()
