import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import paramiko
import uvicorn
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import client
from allmachine.server import create_app

USER = {"name": "demo-admin", "password": "testing-only-password"}
TOKEN = "temporary-setup"


class Wire:
    def __init__(self, ws):
        self.ws = ws
        self.buffer = b""

    def send(self, data):
        n = len(data)
        while data:
            self.ws.send(data[:65536])
            data = data[65536:]
        return n

    def recv(self, n):
        if not self.buffer:
            self.buffer = self.ws.recv(timeout=8)
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def get_name(self):
        return "test"

    def close(self):
        self.ws.close()


class ShareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "Work"
        (self.folder / "Game").mkdir(parents=True)
        self.url = "https://work.example.org"

    def app(self):
        return create_app(
            dict(url=self.url, storage={"local": str(self.folder)}),
            self.root / "db.sqlite",
            setup_token=TOKEN,
        )

    def test_requirements(self):
        for tool, expected in [
            ("apt-get", "sshfs"),
            ("dnf", "fuse-sshfs"),
            ("pacman", "sshfs"),
            ("zypper", "sshfs"),
        ]:
            command = client.packages(
                ["sshfs", "fusermount3", "not-a-package"],
                lambda p, tool=tool: p == "/usr/bin/" + tool,
            )
            self.assertEqual(command[-2:], [expected, "fuse3"])
        self.assertEqual(client.packages(["websockets"], lambda _: False), [])

    def test_admission(self):
        with TestClient(self.app(), base_url=self.url) as c:

            def post(action, data):
                return c.post("/api/" + action, json=data, headers={"origin": self.url})

            def ticket():
                return post("share-ticket", dict(origin=self.url, share=identity))

            def failed(key):
                with (
                    self.assertRaises(WebSocketDisconnect),
                    c.websocket_connect(
                        "wss://work.example.org/api/share", headers={"origin": self.url}
                    ) as ws,
                ):
                    ws.send_text(key)
                    ws.receive_text()

            failed("invalid")
            post("setup", {**USER, "token": TOKEN})
            post(
                "storage", dict(op="add", storage=dict(kind="local", name="Workspace"))
            )
            identity = c.get("/api/client-info").json()["locations"][0]["share"]
            self.assertEqual(
                post(
                    "share-ticket", dict(origin="https://other.invalid", share=identity)
                ).status_code,
                403,
            )
            self.assertEqual(
                post(
                    "share-ticket", dict(origin=self.url, share="../other")
                ).status_code,
                403,
            )
            grant = ticket().json()["ticket"]
            with c.websocket_connect(
                "wss://work.example.org/api/share", headers={"origin": self.url}
            ) as ws:
                ws.send_text(grant)
                self.assertEqual(ws.receive_text(), "ready")
            failed(grant)
            grant = ticket().json()["ticket"]
            post(
                "manage",
                {**USER, "name": "operator", "role": "operator", "op": "create"},
            )
            post("logout", {})
            failed(grant)
            self.assertEqual(ticket().status_code, 401)
            post("login", {**USER, "name": "operator"})
            self.assertNotIn("share", c.get("/api/client-info").json()["locations"][0])
            self.assertEqual(ticket().status_code, 403)

    def online(self):
        cert, key = self.root / "test.crt", self.root / "test.key"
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
        self.url = f"https://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                self.app(),
                log_level="error",
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
                ws="websockets",
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs=dict(sockets=[sock]), daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 8)
        self.addCleanup(setattr, server, "should_exit", True)
        for _ in range(120):
            if server.started:
                break
            time.sleep(0.05)
        env = patch.dict(os.environ, SSL_CERT_FILE=str(cert))
        env.start()
        self.addCleanup(env.stop)
        self.portal = client.Portal(self.url)
        self.portal.call("setup", {**USER, "token": TOKEN})
        self.portal.call(
            "storage", dict(op="add", storage=dict(kind="local", name="Shared"))
        )
        self.profile = self.portal.call("client-info")
        self.identity = self.profile["locations"][0]["share"]

    def test_prefer_lan_and_retry_public(self):
        import ssl
        from unittest.mock import Mock

        portal = Mock(url=self.url, certificate=None)
        portal.call.return_value = {"ticket": "once"}
        profile = {"lan": "https://192.168.10.2:8791", "certificate": "test cert"}
        with (
            patch("allmachine.client.reachable", return_value=True),
            patch("allmachine.client.trusted_context"),
            patch("allmachine.client.websocket_client") as lib,
        ):
            result = Mock()
            result.socket = Mock(spec=ssl.SSLSocket, server_hostname="work.example.org")
            result.request.path = "/api/share"
            result.request.headers = {"Host": "work.example.org"}
            result.recv.return_value = "ready"
            lib.return_value.side_effect = [OSError("LAN went away"), result]
            self.assertEqual(
                client.share_socket(portal, profile, "id", "auto"), (result, self.url)
            )
            self.assertEqual(
                [x.args[1]["origin"] for x in portal.call.call_args_list],
                [profile["lan"], self.url],
            )
            self.assertEqual(result.send.call_args.args, ("once",))
            lib.return_value.side_effect = OSError("route lost")
            with self.assertRaises(ValueError):
                client.share_socket(portal, profile, "id", "direct")
            self.assertEqual(portal.call.call_count, 3)

    def test_https_read_write_and_revocation(self):
        self.online()
        sock, origin = client.share_socket(
            self.portal, self.profile, self.identity, "auto"
        )
        self.addCleanup(sock.close)
        self.assertEqual(origin, self.url)
        fs = paramiko.SFTPClient(Wire(sock))
        self.assertEqual(fs.listdir("/"), ["Game"])
        fs.mkdir("/Game/code")
        content = os.urandom(180000)
        with fs.open("/Game/code/test", "wb") as stream:
            stream.write(content)
        path = self.folder / "Game/code/test"
        self.assertEqual(path.read_bytes(), content)
        with fs.open("/Game/code/test", "rb") as stream:
            self.assertEqual(stream.read(), content)
        fs.posix_rename("/Game/code/test", "/Game/example")
        fs.rmdir("/Game/code")
        fs.remove("/Game/example")
        self.assertFalse(path.exists())
        (self.folder / "outside").symlink_to(self.root)
        (self.folder / "file").symlink_to(self.root / "db.sqlite")
        for path in ("/outside/db.sqlite", "/file", "/../db.sqlite"):
            with self.assertRaises(OSError):
                fs.open(path, "rb")
        self.assertEqual(fs.listdir("/"), ["Game"])
        prefs = self.portal.call("settings")["configuration"]["general"]
        self.portal.call(
            "configure", dict(section="general", values=dict(prefs, share_access="off"))
        )
        from websockets.exceptions import ConnectionClosed

        with self.assertRaises(ConnectionClosed):
            sock.recv(timeout=6)
        self.assertNotIn("share", self.portal.call("client-info")["locations"][0])

    @unittest.skipUnless(
        os.environ.get("TEST_FUSE") == "1", "requires a Linux desktop FUSE session"
    )
    def test_linux_mount(self):
        self.online()
        share = client.Share(self.url, self.identity, USER["name"])
        try:
            place = share.start(self.portal, self.profile, "auto")
            from allmachine.common import projects

            project = projects(place)["Game"]
            path = project / "test"
            path.write_bytes(b"test")
            self.assertEqual((self.folder / "Game/test").read_bytes(), b"test")
            path.rename(project / "done")
            self.assertEqual((project / "done").read_bytes(), b"test")
            import shutil

            if shutil.which("git"):
                for args in (["init", "-q"], ["add", "done"], ["write-tree"]):
                    subprocess.run(
                        ["git", *args],
                        cwd=project,
                        check=True,
                        timeout=15,
                        stdout=subprocess.DEVNULL,
                    )
            self.portal.logout()
            self.assertTrue(share.stopped.wait(10))
            self.assertIsNone(client.mount_info(share.target))
        finally:
            share.stop()
            share.stopped.wait(5)
