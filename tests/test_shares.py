import os
import socket
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import paramiko
import uvicorn
from starlette.exceptions import HTTPException
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import client, registry
from allmachine.machine_folders import Publications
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

    def test_a_temporary_machine_shares_no_folder(self):
        key = "k" * 48
        machines = dict(pc=dict(name="PC", key_hash=registry.key_hash(key)))
        shares = types.SimpleNamespace(
            storage=types.SimpleNamespace(locations=[]),
            sites=types.SimpleNamespace(permits=lambda *_: True),
        )
        folders = Publications(shares, machines)
        body = dict(machine="pc", key=key, name="Work", id="a" * 32)
        pub = folders.grant(dict(name="alice"), body)
        self.assertTrue(folders.registered(pub))
        machines["pc"]["expires"] = int(time.time()) + 600
        self.assertFalse(folders.registered(pub))
        with self.assertRaisesRegex(HTTPException, "temporary machine"):
            folders.grant(dict(name="alice"), body)

    def test_publisher_in_launcher_update(self):
        import io
        import sys
        from zipfile import ZipFile

        from allmachine.download import launcher_update

        package = self.root / "package"
        with ZipFile(io.BytesIO(launcher_update()[1])) as archive:
            archive.extractall(package)
        with patch.object(client, "__file__", str(package / "client.py")):
            fd = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with client.FolderPublisher.open_service(sys.executable, fd) as helper:
                    output, _ = helper.communicate(timeout=10)
                    self.assertEqual(output, b"ready\n")
                    self.assertEqual(helper.returncode, 0)
            finally:
                os.close(fd)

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

    def managed_launcher(self):
        from allmachine import headless, updates
        from allmachine.common import DEVICE_SWITCHES

        self.online()
        record = self.portal.call(
            "machine", dict(op="create", id="managed", name="Managed")
        )
        state = dict(
            kind="cli",
            applied=0,
            checked=0,
            grants=dict(remote_config=True, remote_updates=False),
            settings={k: headless.DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")},
        )
        self.device = dict(
            machine="managed", server=self.url, token=record["key"], managed=state
        )
        client.device_poll(self.device)
        home = self.root / "ManagedHome"
        home.mkdir(mode=0o700)
        self.config = home / "cli"
        self.enterContext(patch.object(headless, "HOME", home))
        self.enterContext(patch.object(headless, "CONFIG", self.config))
        self.enterContext(patch.object(headless, "UNIT", home / "unused"))
        self.enterContext(patch.object(headless, "KEY", self.config / "machine.json"))
        client.private_json(headless.KEY, self.device)
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("getpass.getpass", return_value=USER["password"]),
        ):
            headless.dispatch(
                headless.parser().parse_args(["login", "--user", USER["name"]])
            )
        self.record = headless.credentials(self.device)
        self.assertIsNotNone(self.record)
        self.assertNotIn(USER["password"], client.login_path(self.config).read_text())
        self.assertEqual(client.login_path(self.config).stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            self.portal.call("settings")["installations"]["managed"]["version"],
            updates.VERSION,
        )
        self.args = headless.parser().parse_args(["run"])
        self.control = dict(user=USER["name"], machine="managed")

    def test_managed_publication_reconnect_and_revoke_parent(self):
        from allmachine import headless

        self.managed_launcher()
        parent = self.root / "Projects"
        (parent / "Games" / "Prototype" / "Game").mkdir(parents=True)
        client.change_parent(self.config, self.device, USER["name"], path=parent)
        folders = headless.Folders(self.device, self.args)
        self.addCleanup(folders.close)
        folders.start()
        folders.refresh()
        data = self.portal.call("settings")["installations"]["managed"]["folders"]
        self.assertNotIn(str(parent), str(data))
        source = next(iter(data["roots"]))
        self.portal.call(
            "device-folders",
            dict(**self.control, source=source, op="publish", path="Games/Prototype"),
        )
        folders.refresh()

        def present():
            return any(
                x.get("machine") == "managed" and x["name"] == "Prototype · managed"
                for x in self.portal.call("client-info")["locations"]
            )

        def until(expected):
            for _ in range(75):
                if present() == expected:
                    return
                time.sleep(0.1)
            self.fail("Publication failed to change state")

        until(True)
        folders.close()
        until(False)
        folders.start()
        folders.refresh()
        until(True)
        client.change_parent(self.config, self.device, USER["name"], remove=source)
        folders.refresh()
        until(False)
        self.assertFalse(
            self.portal.call("settings")["installations"]["managed"]["folders"][
                "requests"
            ]
        )
        headless.signout(self.device)
        folders.refresh()
        self.assertIsNone(folders.portal)
        self.assertFalse(client.login_path(self.config).exists())

    @unittest.skipUnless(
        os.environ.get("TEST_FUSE") == "1", "requires a Linux desktop FUSE session"
    )
    def test_managed_mount_restarts_then_disconnects(self):
        from allmachine import headless
        from allmachine.common import projects

        self.managed_launcher()
        folders = headless.Folders(self.device, self.args)
        self.addCleanup(folders.close)
        folders.start()
        folders.refresh()
        result = self.portal.call(
            "device-folders", dict(**self.control, op="mount", source=self.identity)
        )
        folders.refresh()
        self.assertEqual(folders.available(), [self.identity])
        folders.close()
        self.assertEqual(headless.credentials(self.device), self.record)
        folders = headless.Folders(self.device, self.args)
        self.addCleanup(folders.close)
        folders.start()
        folders.refresh()
        (projects(folders.mount(self.identity))["Game"] / "managed.txt").write_text(
            "reconnected"
        )
        self.assertEqual((self.folder / "Game/managed.txt").read_text(), "reconnected")
        self.portal.call(
            "device-folders",
            dict(**self.control, op="remove", id=result["requests"][0]["id"]),
        )
        folders.refresh()
        self.assertFalse(folders.available())
        self.assertFalse((headless.HOME / "allmachine-mounts" / "Shared").is_symlink())
        self.portal.call("revoke-launcher", dict(id=self.record["id"]))
        with self.assertRaises(PermissionError):
            folders.refresh()
        self.assertIsNone(headless.credentials(self.device))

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
    def test_headless_mount_and_unmount(self):
        from allmachine import headless
        from allmachine.common import projects

        self.online()
        name = self.profile["locations"][0]["name"]
        (self.root / "user").mkdir(mode=0o700)
        args = headless.parser().parse_args(["run", "--mount", name])
        with (
            patch.object(headless, "HOME", self.root / "user"),
            patch.object(headless, "CONFIG", self.root / "user" / "cli"),
            patch.object(headless, "login", return_value=(self.portal, self.profile)),
            patch.object(headless, "install_tools") as tools,
        ):
            folders = headless.Folders(dict(server=self.url), args)
            try:
                folders.start()
                tools.assert_called_once_with(mount=True, publish=False)
                self.assertEqual(folders.available(), [self.identity])
                target = projects(folders.mount(self.identity))["Game"] / "cli-test"
                target.write_text("headless")
                self.assertEqual(
                    (self.folder / "Game/cli-test").read_text(), "headless"
                )
                link = headless.HOME / "allmachine-mounts" / name
                self.assertTrue(link.is_symlink())
            finally:
                folders.close()
            self.assertFalse(link.is_symlink())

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

    def publishing(self, desktop=False):
        self.online()
        self.source = self.root / "Laptop"
        (self.source / "Game").mkdir(parents=True)
        record = self.portal.call(
            "machine", dict(op="create", id="laptop", name="Rare laptop")
        )
        self.machine = dict(server=self.url, machine="laptop", token=record["key"])
        self.export = dict(
            root=str(self.source),
            name="Laptop",
            kind="local",
            publication=dict(
                machine="laptop",
                id="a" * 32,
                user=USER["name"],
                server=self.url,
                directory=client.local_folder(self.source),
                desktop=desktop,
            ),
        )
        self.pub = client.FolderPublisher(self.export, self.machine)
        self.messages = []

        def run():
            try:
                self.pub.serve(self.portal, self.profile, "auto", self.messages.append)
            except Exception as exc:
                self.messages.append(str(exc))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 4)
        self.addCleanup(self.pub.stop)
        self.second = client.Portal(self.url)
        self.second.sign_in(**USER)
        for _ in range(90):
            self.other = self.second.call("client-info")
            items = [
                entry
                for entry in self.other["locations"]
                if entry["kind"] == "machine" and entry["count"]
            ]
            if items:
                self.published = items[0]
                return
            time.sleep(0.1)
        self.fail(str(self.messages))

    def test_published_folder_permissions_and_duplex(self):
        from websockets.exceptions import ConnectionClosed

        self.publishing()
        locations = self.other["locations"]
        self.assertNotIn(str(self.root), str(locations))
        self.assertEqual(self.published["machine"], "laptop")
        self.assertFalse(self.published["desktop"])
        state = self.second.call("state")
        self.assertNotIn(self.machine["token"], str(state))
        self.assertEqual(state["project_sources"]["Game"]["kind"], "local")
        self.assertEqual(
            state["project_sources"]["Game · Laptop · laptop"]["machine"], "laptop"
        )
        self.assertNotIn(str(self.root), str(state))
        self.portal.call(
            "manage",
            dict(op="create", role="operator", name="other", password=USER["password"]),
        )
        restricted = client.Portal(self.url)
        info = restricted.sign_in("other", USER["password"])
        self.assertFalse(info["can_publish"])
        self.assertNotIn(self.published["share"], str(info))
        self.assertNotIn(
            "Game · Laptop · laptop", restricted.call("state")["project_sources"]
        )
        with self.assertRaises(ValueError):
            restricted.call(
                "share-ticket", dict(origin=self.url, share=self.published["share"])
            )
        with self.assertRaises(ValueError):
            self.portal.call(
                "publish-folder",
                dict(
                    origin=self.url,
                    machine="laptop",
                    key="wrong",
                    id="0" * 32,
                    name="Test",
                ),
            )
        (self.source / "Outside").symlink_to(self.folder)
        (self.root / "secret").write_text("private")
        (self.source / "hardlink").hardlink_to(self.root / "secret")
        streams = []
        for _ in range(2):
            sock, _ = client.share_socket(
                self.second, self.other, self.published["share"], "auto"
            )
            self.addCleanup(sock.close)
            streams.append((sock, paramiko.SFTPClient(Wire(sock))))
        first, second = [pair[1] for pair in streams]
        # Refresh the reader in place while two existing tunnels still use its
        # original session ID. Both must keep working until access is revoked.
        self.second.renew_after = 0
        self.assertTrue(self.second.call("client-info")["renew_launcher"])
        self.assertGreater(self.second.renew_after, time.time())
        self.assertEqual(first.listdir("/"), ["Game"])
        for path in ("/../secret", "/Outside/test", "/hardlink"):
            with self.assertRaises(OSError):
                first.open(path, "w")
        with self.assertRaises(OSError):
            first.remove("/hardlink")
        with self.assertRaises(OSError):
            first.rename("/Outside", "/Link")
        self.assertEqual((self.root / "secret").read_text(), "private")
        with first.open("Game/readme", "wb") as file:
            file.write(b"hello world")
        with second.open("Game/readme", "rb") as file:
            self.assertEqual(file.read(), b"hello world")
        second.rename("Game/readme", "Game/hello")
        self.assertEqual((self.source / "Game/hello").read_text(), "hello world")
        self.assertFalse((self.folder / "Game/hello").exists())
        self.portal.call("machine", dict(op="rotate", id="laptop"))
        for sock, _ in streams:
            with self.assertRaises(ConnectionClosed):
                sock.recv(timeout=7)
        self.assertNotIn(self.published["share"], str(self.second.call("client-info")))

    def test_published_folder_stops_and_pins_directory(self):
        self.publishing()
        self.pub.stop()
        for _ in range(50):
            if self.published["share"] not in str(self.second.call("client-info")):
                break
            time.sleep(0.1)
        with self.assertRaises(ValueError):
            self.second.call(
                "share-ticket", dict(origin=self.url, share=self.published["share"])
            )
        self.source.rename(self.root / "Previous")
        self.source.mkdir()
        with self.assertRaisesRegex(ValueError, "changed"):
            client.FolderPublisher(self.export, self.machine).serve(
                self.portal, self.profile, "auto", self.messages.append
            )

    @unittest.skipUnless(
        os.environ.get("TEST_FUSE") == "1", "requires a Linux desktop FUSE session"
    )
    def test_mount_from_another_machine(self):
        self.publishing()
        share = client.Share(self.url, self.published["share"], USER["name"])
        try:
            place = share.start(self.second, self.other, "auto")
            path = Path(place["root"]) / "Game" / "save.txt"
            path.write_text("test")
            self.assertEqual((self.source / "Game/save.txt").read_text(), "test")
            self.pub.stop()
            self.assertTrue(share.stopped.wait(10))
            self.assertIsNone(client.mount_info(share.target))
        finally:
            share.stop()
            share.stopped.wait(5)
