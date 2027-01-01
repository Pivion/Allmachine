import io
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import uvicorn
from starlette.testclient import TestClient

from allmachine import client, linux, worker
from allmachine.server import create_app

REAL_CHOOSE = linux.choose

USER = {"name": "demo-admin", "password": "testing-only-password"}
TOKEN = "temporary-setup"
SOURCE = "192.168.10.8:/pool/projects"


class MountLinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.links = client.MountLinks(self.home / ".config", self.home)
        self.live = {}
        mounts = patch("allmachine.client.mount_info", side_effect=self.live.get)
        mounts.start()
        self.addCleanup(mounts.stop)

    def place(self, name):
        target = self.home / ("allmachine-" + name)
        target.mkdir()
        self.live[target] = ("fuse.sshfs", target.name)
        return dict(
            kind="share", root=str(target), mount=str(target), source=target.name
        )

    def test_multiple_mounts_restart_and_disconnect(self):
        one, two = self.place("one"), self.place("two")
        first = self.links.add("Game Assets", one)
        second = self.links.add("Projects", two)
        self.assertEqual(first, self.home / "allmachine-mounts/Game Assets")
        self.assertTrue(first.is_symlink())
        self.assertEqual(first.readlink(), Path(one["mount"]))
        self.assertEqual(self.links.add("Game Assets", one), first)
        (first / "saved.txt").write_text("ok")
        del self.live[first.readlink()]
        restarted = client.MountLinks(self.home / ".config", self.home)
        restarted.remove()
        self.assertFalse(first.is_symlink())
        self.assertTrue(second.is_symlink())
        self.assertEqual((Path(one["mount"]) / "saved.txt").read_text(), "ok")
        restarted.remove(two["mount"])
        self.assertFalse(second.is_symlink())

    def test_existing_entries_and_replaced_shortcuts_are_preserved(self):
        one = self.place("one")
        folder = self.links.folder
        # Private whatever the umask: the shortcut folder must not be shared.
        folder.mkdir(mode=0o700)
        (folder / "Games").write_text("mine")
        (folder / "Games (2)").mkdir()
        (folder / "Games (3)").symlink_to(self.home / "missing")
        shortcut = self.links.add("Games", one)
        self.assertEqual(shortcut, folder / "Games (4)")
        shortcut.unlink()
        shortcut.symlink_to(self.home / "other")
        self.links.remove(one["mount"])
        self.assertEqual(shortcut.readlink(), self.home / "other")
        self.assertEqual((folder / "Games").read_text(), "mine")
        self.assertTrue((folder / "Games (2)").is_dir())
        self.assertTrue((folder / "Games (3)").is_symlink())
        other = self.links.add("Projects", one)
        other.unlink()
        other.write_text("keep")
        self.links.remove(one["mount"])
        self.assertEqual(other.read_text(), "keep")

    def test_refuse_unverified_mounts_paths_and_redirected_folder(self):
        place = self.place("work")
        for bad in ("..", "/tmp/elsewhere", "../outside", "a/b"):
            with self.assertRaises(ValueError):
                self.links.add(bad, place)
        with self.assertRaises(ValueError):
            self.links.add("Wrong", dict(place, source="other"))
        self.links.folder.symlink_to(self.home)
        with self.assertRaises(OSError):
            self.links.add("Projects", place)
        self.assertFalse((self.home / "Projects").is_symlink())
        self.live.clear()
        with self.assertRaises(ValueError):
            self.links.add("Projects", place)

    def test_custom_folder_rejects_redirects_and_shared_directories(self):
        parent = self.home / "redirect"
        parent.symlink_to(self.home)
        links = client.MountLinks(self.home / ".config", self.home, parent / "Work")
        with self.assertRaises(ValueError):
            links.prepare()
        self.assertFalse((self.home / "Work").exists())
        parent.unlink()
        parent.mkdir()
        links.folder.mkdir()
        links.folder.chmod(0o777)
        with self.assertRaises(ValueError):
            links.prepare()

    def test_custom_shortcut_folder_cannot_be_published(self):
        folder = self.home / "Work"
        folder.mkdir()
        client.private_json(
            self.home / ".config/allmachine/preferences.json",
            dict(shortcut_folder=str(folder)),
        )
        with (
            patch.object(Path, "home", return_value=self.home),
            self.assertRaisesRegex(ValueError, "mount directories"),
        ):
            client.local_folder(folder)

    def test_unrecorded_link_rolled_back(self):
        place = self.place("work")
        with patch("allmachine.client.private_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.links.add("Projects", place)
        self.assertFalse((self.links.folder / "Projects").is_symlink())
        self.assertTrue(Path(place["root"]).is_dir())


class ClientTests(unittest.TestCase):
    def test_native_x11_binary_preferred_to_package_wrapper(self):
        with (
            patch.object(client, "wayland", return_value=False),
            patch.object(
                client.shutil, "which", side_effect=lambda name: "/usr/bin/" + name
            ),
        ):
            binary = client.screen_server()
            self.assertEqual(binary, "/usr/bin/X0tigervnc")
            args = client.screen_command(binary, Path("/tmp/desktop"))
            self.assertIn("-SendCutText=0", args)
            self.assertIn("-AcceptCutText=0", args)
            self.assertEqual(args[args.index("-rfbport") + 1], "-1")

    def test_pop_wayland_uses_verified_helper_even_with_xwayland(self):
        with (
            patch.dict(
                os.environ,
                WAYLAND_DISPLAY="wayland-1",
                DISPLAY=":0",
                XDG_CURRENT_DESKTOP="GNOME",
            ),
            patch.object(
                client.platform,
                "freedesktop_os_release",
                return_value={"ID": "pop", "VERSION_ID": "26.04"},
            ),
            patch.object(client.platform, "machine", return_value="x86_64"),
            patch.object(client, "websocket_client", return_value=object()),
            patch.object(
                client, "screen_server", side_effect=[None, None, "w0vncserver"]
            ),
            patch.object(client, "install_ubuntu_vnc") as portable,
            patch.object(client, "setup_tools") as install,
        ):
            self.assertEqual(client.screen_requirements(), ["ubuntu_wayland_vnc"])
            self.assertIn("ubuntu-24.04LTS/amd64", client.ubuntu_vnc_package()[0])
            client.setup_screen()
            portable.assert_called_once_with()
            install.assert_not_called()
        with self.assertRaisesRegex(ValueError, "X11 package"):
            client.packages(["wayland_vnc"], lambda p: p == "/usr/bin/apt-get")
        self.assertEqual(
            client.packages(["x11_vnc"], lambda p: p == "/usr/bin/apt-get")[-1],
            "tigervnc-scraping-server",
        )

    def test_cosmic_helper_replaces_neither_stock_nor_user_binary(self):
        origin = "https://work.example.com"
        archive = io.BytesIO()
        with ZipFile(archive, "w") as package:
            package.writestr("w0vncserver", b"patched")
            package.writestr("../unwanted", b"ignored")
        data = archive.getvalue()
        helper = dict(
            architecture=client.platform.machine(),
            version=client.updates.COSMIC_HELPER,
            sha256=client.hashlib.sha256(data).hexdigest(),
        )
        manifest = json.dumps(dict(wayland_helper=helper)).encode()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.dict(
                os.environ,
                WAYLAND_DISPLAY="wayland-1",
                DISPLAY=":0",
                XDG_CURRENT_DESKTOP="pop:COSMIC",
            ),
            patch.object(client.shutil, "which", return_value="/usr/bin/w0vncserver"),
            patch.object(client, "websocket_client", return_value=object()),
            patch.object(client.updates, "read", side_effect=[manifest, data]) as read,
            patch.object(
                client.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(
                    [], 0, "", "TigerVNC server version " + client.VNC_RELEASE
                ),
            ) as check,
        ):
            old = client.personal_tools() / "w0vncserver"
            old.write_bytes(b"stock")
            old.chmod(0o700)
            self.assertEqual(client.screen_requirements(), ["cosmic_vnc"])
            read.assert_not_called()
            client.setup_screen(origin)
            self.assertEqual(check.call_count, 1)
            self.assertEqual(check.call_args.args[0][1:], ["--version"])
            self.assertEqual(read.call_args.args[:2], (origin, "wayland-helper"))
            binary = Path(client.screen_server())
            self.assertEqual(binary.read_bytes(), b"patched")
            self.assertEqual(binary.stat().st_mode & 0o777, 0o700)
            self.assertEqual((binary.parent / "wayland-helper.zip").read_bytes(), data)
            self.assertEqual(old.read_bytes(), b"stock")
            self.assertEqual(list(Path(tmp).rglob("unwanted")), [])
            self.assertEqual(client.screen_requirements(), [])
            client.setup_screen(origin)
            self.assertEqual(read.call_count, 2)

    def test_cosmic_helper_checks_origin_platform_checksum_and_archive(self):
        helper = dict(
            version=client.updates.COSMIC_HELPER,
            architecture=client.platform.machine(),
            sha256=client.hashlib.sha256(b"bad").hexdigest(),
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(client.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                client.install_cosmic_vnc("http://server.example.com")
            for meta, error in (
                ({}, "matching"),
                (dict(helper, architecture="other"), "no COSMIC helper"),
                (dict(helper, sha256="0" * 64), "checksum"),
                (helper, "Invalid TigerVNC"),
            ):
                with (
                    self.subTest(error=error),
                    patch.object(
                        client.updates,
                        "read",
                        side_effect=[json.dumps(dict(wayland_helper=meta)), b"bad"],
                    ),
                    self.assertRaisesRegex(ValueError, error),
                ):
                    client.install_cosmic_vnc("https://work.example.com")
            run.assert_not_called()
            self.assertFalse(client.cosmic_directory().exists())

    def test_cosmic_sharing_uses_private_state_for_each_registration(self):
        machine = dict(server="https://work.example.com", machine="tower")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(client, "websocket_client", return_value=object()),
            patch.object(
                client,
                "screen_server",
                return_value=str(client.cosmic_directory() / "w0vncserver"),
            ),
            patch.object(client.subprocess, "Popen") as start,
        ):
            legacy = Path(tmp) / ".vnc"
            legacy.mkdir()
            start.return_value.stderr = io.BytesIO()
            start.return_value.poll.return_value = 1
            with self.assertRaisesRegex(ValueError, "TigerVNC stopped"):
                client.ScreenShare().serve(machine, None, lambda _: None)
            self.assertIn("-RememberDisplayChoice=Always", start.call_args.args[0])
            self.assertEqual(start.call_args.kwargs["umask"], 0o077)
            state = Path(start.call_args.kwargs["env"]["XDG_STATE_HOME"])
            self.assertEqual(state, client.display_state(machine))
            choice = client.display_choice(machine)
            self.assertEqual(choice.parent, state / "tigervnc")
            for path in (state, choice.parent):
                self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            self.assertNotEqual(
                choice, client.display_choice(dict(machine, machine="other"))
            )
            self.assertNotEqual(
                choice,
                client.display_choice(
                    dict(machine, server="https://other.example.com")
                ),
            )
            self.assertEqual(list(legacy.iterdir()), [])
            self.assertNotIn(
                "-RememberDisplayChoice=Always",
                client.screen_command("x0vncserver", Path(tmp) / "display"),
            )
            choice.symlink_to(legacy / "unrelated")
            with self.assertRaisesRegex(ValueError, "saved display"):
                client.screen_environment(machine)

    def test_screen_error_reports_known_cause_without_raw_logs(self):
        for line, expected in (
            (b"no more output formats", "video format"),
            (b"no more input formats", "video format"),
            (b"local user denied", "declined"),
            (b"Only one stream supported", "single screen"),
            (b"unexpected", "exit 1"),
        ):
            message = client.screen_failure([b"Private session data", line], 1)
            self.assertIn(expected, message)
            self.assertNotIn("Private", message)

    def test_helper_start_failure_propagates_stderr_cause(self):
        with (
            patch.object(client, "screen_server", return_value="w0vncserver"),
            patch.object(client, "websocket_client", return_value=object()),
            patch.object(client.subprocess, "Popen") as start,
        ):
            start.return_value.stderr = io.BytesIO(b"no more output formats")
            start.return_value.poll.return_value = 1
            with self.assertRaisesRegex(ValueError, "video format"):
                client.ScreenShare().serve(
                    {"server": "https://work.example.com"}, None, lambda _: None
                )
            self.assertTrue(start.return_value.stderr.closed)

    def test_ubuntu_vnc_architecture_and_platform(self):
        for release, arch, path in (
            (
                {"ID": "ubuntu", "VERSION_ID": "24.04"},
                "aarch64",
                "ubuntu-24.04LTS/arm64",
            ),
            ({"ID": "pop", "VERSION_ID": "22.04"}, "x86_64", "ubuntu-22.04LTS/amd64"),
            ({"ID": "ubuntu", "VERSION_ID": "26.04"}, "riscv64", None),
            ({"ID": "fedora", "VERSION_ID": "45"}, "x86_64", None),
        ):
            with (
                self.subTest(release=release, arch=arch),
                patch.object(
                    client.platform, "freedesktop_os_release", return_value=release
                ),
                patch.object(client.platform, "machine", return_value=arch),
            ):
                candidate = client.ubuntu_vnc_package()
                if path:
                    self.assertIn(path, candidate[0])
                    self.assertRegex(candidate[1], r"^[0-9a-f]{64}$")
                else:
                    self.assertIsNone(candidate)

    def test_helper_checksum_before_extraction_and_https_redirects(self):
        with (
            patch.object(
                client,
                "ubuntu_vnc_package",
                return_value=("https://test.example/server.deb", "0" * 64),
            ),
            patch.object(client.os.path, "isfile", return_value=True),
            patch.object(client, "build_opener") as opener,
            patch.object(client.subprocess, "run") as run,
        ):
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"unexpected data"
            with self.assertRaisesRegex(ValueError, "checksum"):
                client.install_ubuntu_vnc()
            run.assert_not_called()
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            client.VNCDownloadRedirect().redirect_request(
                None, None, 302, "", {}, "http://test.example/"
            )

    def test_private_wayland_install_checks_version_and_preserves_existing_file(self):
        def execute(args, **kwargs):
            if args[0] == "/usr/bin/dpkg-deb":
                binary = Path(args[-1]) / "usr/bin/w0vncserver"
                binary.parent.mkdir(parents=True)
                binary.write_bytes(b"helper")
                return subprocess.CompletedProcess(args, 0)
            self.assertEqual(args[1:], ["--version"])
            return subprocess.CompletedProcess(
                args, 0, "", "TigerVNC server version " + client.VNC_RELEASE
            )

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(
                client,
                "ubuntu_vnc_package",
                return_value=(
                    "https://test.example/server.deb",
                    client.hashlib.sha256(b"deb").hexdigest(),
                ),
            ),
            patch.object(client.os.path, "isfile", return_value=True),
            patch.object(client, "build_opener") as opener,
            patch.object(client.subprocess, "run", side_effect=execute),
        ):
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"deb"
            client.install_ubuntu_vnc()
            path = Path(tmp) / ".local/share/allmachine/tools/w0vncserver"
            self.assertEqual(path.read_bytes(), b"helper")
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            path.write_bytes(b"mine")
            with self.assertRaises(FileExistsError):
                client.install_ubuntu_vnc()
            self.assertEqual(path.read_bytes(), b"mine")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_vnc_install_only_missing_tools_for_session(self):
        for wayland, tool, package in (
            (True, "wayland_vnc", "tigervnc-wayland-server"),
            (False, "x11_vnc", "tigervnc-x11-server"),
        ):
            with (
                patch.object(client, "wayland", return_value=wayland),
                patch.object(client, "cosmic_session", return_value=False),
                patch.object(client, "ubuntu_vnc_package", return_value=None),
                patch.object(client, "screen_server", side_effect=[None, "vnc"]),
                patch.object(client, "websocket_client", return_value=None),
                patch.object(client, "setup_tools") as install,
            ):
                client.setup_screen()
                install.assert_called_once_with([tool, "websockets"], screen=True)
                self.assertEqual(
                    client.packages([tool], lambda p: p == "/usr/bin/dnf")[-1], package
                )
        with (
            patch.object(client, "screen_server", return_value="vnc"),
            patch.object(client, "websocket_client", return_value=object()),
            patch.object(client, "setup_tools") as install,
        ):
            client.setup_screen()
            install.assert_not_called()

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

    def test_keyring_scopes_and_protects_the_password(self):
        with patch("allmachine.client.subprocess.run") as run:
            url = "https://work.example.org"
            test_value = "dummy value ℗"
            client.login_keyring("store", url, "Alice", test_value)
            args = run.call_args.args[0]
            self.assertNotIn(test_value, str(args))
            self.assertEqual(args[-4:], ["server", url, "username", "alice"])
            self.assertEqual(run.call_args.kwargs["input"], test_value.encode())
            run.return_value.stdout = test_value.encode()
            self.assertEqual(client.login_keyring("lookup", url, "alice"), test_value)
            client.login_keyring("clear", url, "alice")
            self.assertEqual(run.call_args.args[0][1], "clear")
            run.side_effect = OSError("private detail")
            with self.assertRaisesRegex(ValueError, "Linux keyring") as error:
                client.login_keyring("lookup", url, "alice")
            self.assertNotIn("private detail", str(error.exception))

    def test_monitor_and_private_addresses(self):
        self.assertIn("memory", worker.Resources().read())
        self.assertTrue(client.private_address("192.168.10.5:8791"))
        for addr in (
            "",
            "https://[",
            "https://work.example.org",
            "https://10.2.3.4.example.org",
        ):
            self.assertFalse(client.private_address(addr))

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


class NetworkMessageTests(unittest.TestCase):
    def test_connection_failures_are_sentences_with_a_next_step(self):
        from urllib.error import URLError

        portal = client.Portal("https://work.example.com")
        cases = [
            (URLError(socket.gaierror(-2, "Name or service not known")), "Cannot find"),
            (URLError(ConnectionRefusedError(111, "refused")), "refused the connection"),
            (TimeoutError("timed out"), "did not respond in time"),
            (URLError(OSError("unreachable")), "Cannot reach"),
        ]
        for failure, expected in cases:
            with patch.object(portal.opener, "open", side_effect=failure):
                with self.assertRaises(OSError) as raised:
                    portal.call("client-info")
            message = str(raised.exception)
            self.assertIn(expected, message)
            self.assertIn("work.example.com", message)
            self.assertNotIn("urlopen", message)
            self.assertNotIsInstance(raised.exception, PermissionError)

    def test_non_json_reply_is_explained(self):
        portal = client.Portal("https://work.example.com")
        with patch.object(portal.opener, "open") as opened:
            opened.return_value.__enter__.return_value = io.BytesIO(b"<html>")
            with self.assertRaisesRegex(ValueError, "unexpected reply"):
                portal.call("client-info")


class WindowlessStartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.menu = self.root / ".local/share/applications/allmachine.desktop"
        self.login = self.root / ".config/autostart/allmachine.desktop"
        for path in (self.menu, self.login):
            path.parent.mkdir(parents=True)
        self.entry = '[Desktop Entry]\nName=Allmachine\nExec="/usr/bin/python3" "/home/a/allmachine/run.py"\nTerminal=false\n'
        self.menu.write_text(self.entry)

    def test_only_the_start_at_login_is_without_a_window(self):
        client.gui_autostart(True)
        self.assertIn('\nExec="/usr/bin/python3" "/home/a/allmachine/run.py" --hidden\n', self.login.read_text())
        self.assertEqual(self.menu.read_text(), self.entry)
        client.gui_autostart(False)
        self.assertFalse(self.login.exists())

    def test_an_entry_from_an_older_client_is_changed_once(self):
        client.hide_autostart()
        self.assertFalse(self.login.exists())
        self.login.write_text(self.entry)
        for _ in range(2):
            client.hide_autostart()
            self.assertEqual(self.login.read_text().count(" --hidden\n"), 1)
        # A command somebody wrote themself stays as it is.
        self.login.write_text("[Desktop Entry]\nExec=my-own-start\n")
        client.hide_autostart()
        self.assertEqual(self.login.read_text(), "[Desktop Entry]\nExec=my-own-start\n")

    def test_a_restart_can_stay_without_a_window(self):
        for hidden, extra in ((False, []), (True, ["--hidden"])):
            with patch.object(client, "WINDOWS", False), patch.object(client.os, "execv") as run:
                run.side_effect = SystemExit
                with self.assertRaises(SystemExit):
                    client.relaunch(self.root, hidden=hidden)
                self.assertEqual(run.call_args.args[1][1:], [str(self.root / "run.py"), *extra])

    @unittest.skipUnless(linux.W and os.environ.get("QT_QPA_PLATFORM") == "offscreen", "Run with PySide6")
    def test_the_client_starts_without_a_window_when_asked(self):
        import sys

        (self.root / "site.json").write_text(json.dumps(dict(url="https://work.example.org")))
        # The real start, up to the event loop. "busy" stands for a client that runs already.
        script = (
            "import sys; from pathlib import Path\n"
            "from allmachine import client, linux\n"
            "root, busy = Path(sys.argv.pop(1)), sys.argv.pop(1) == 'busy'\n"
            "linux.__file__ = str(root / 'allmachine/linux.py')\n"
            "client.private_json(client.config_dir() / 'preferences.json', dict(check_updates=False))\n"
            "lock = linux.C.QLockFile(str(client.config_dir() / 'launcher.lock'))\n"
            "assert not busy or lock.tryLock(0)\n"
            "def loop(*_):\n"
            "    shown = [w.isVisible() for w in linux.W.QApplication.topLevelWidgets() if isinstance(w, linux.Window)]\n"
            "    print('visible' if shown == [True] else 'hidden' if shown == [False] else shown, flush=True)\n"
            "    linux.os._exit(0)\n"
            "linux.W.QApplication.exec = loop\n"
            "linux.run()\n"
            "print('asked' if (client.config_dir() / 'show-window').exists() else 'left alone')\n"
        )
        env = dict(os.environ, HOME=str(self.root), PYTHONPATH=str(Path(linux.__file__).parents[1]))
        env.pop("XDG_CONFIG_HOME", None)
        cases = (("free", [], "visible"), ("free", ["--hidden"], "hidden"), ("busy", ["--hidden"], "left alone"), ("busy", [], "asked"))
        running = [
            subprocess.Popen([sys.executable, "-c", script, str(self.root), state, *more], env=dict(env, HOME=str(self.root / str(n))), stdout=subprocess.PIPE, text=True)
            for n, (state, more, _) in enumerate(cases)
            if not (self.root / str(n)).mkdir()
        ]
        self.assertEqual([child.communicate(timeout=60)[0].strip() for child in running], [said for *_, said in cases])


class LifecycleCommandTests(unittest.TestCase):
    def setUp(self):
        from allmachine import desktop_cli

        self.cli = desktop_cli
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.object(desktop_cli, "BASE", self.root))
        self.enterContext(patch.object(desktop_cli, "CONFIG", self.root))
        (self.root / "run.py").write_text("import time\ntime.sleep(60)\n")

    def start(self):
        import sys

        child = subprocess.Popen(
            [sys.executable, str(self.root / "run.py")],
            env=dict(os.environ, WAYLAND_DISPLAY="wayland-test"),
        )
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        (self.root / "launcher.lock").write_text(f"{child.pid}\nAllmachine\nhost\n")
        deadline = time.monotonic() + 5
        while not self.cli.launcher_process() and time.monotonic() < deadline:
            time.sleep(0.02)
        return child

    def test_commands_are_offered_by_both_launchers(self):
        from allmachine import headless

        self.assertTrue(
            headless.parser(graphical=True).parse_args(["quit", "--force"]).force
        )
        self.assertEqual(headless.parser().parse_args(["restart"]).action, "restart")
        with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
            headless.parser().parse_args(["quit", "--force"])

    def test_force_restart_reuses_the_desktop_session(self):
        child = self.start()
        with (
            patch("builtins.input", return_value="yes"),
            patch.object(self.cli, "launch") as launch,
            patch("sys.stdout", io.StringIO()) as out,
        ):
            self.cli.lifecycle("restart", True)
        self.assertEqual(child.wait(5), -15)
        self.assertEqual(launch.call_args.args[0]["WAYLAND_DISPLAY"], "wayland-test")
        self.assertIn("Restarted", out.getvalue())

    def test_force_quit_needs_confirmation_and_ignores_other_processes(self):
        child = self.start()
        with (
            patch("builtins.input", return_value="no"),
            patch("sys.stdout", io.StringIO()),
        ):
            self.cli.lifecycle("quit", True)
        self.assertIsNone(child.poll())
        # A stale lock that names an unrelated process must never be signaled.
        (self.root / "launcher.lock").write_text(f"{os.getpid()}\nAllmachine\nhost\n")
        with (
            patch("builtins.input", return_value="yes"),
            patch("sys.stdout", io.StringIO()) as out,
        ):
            self.cli.lifecycle("quit", True)
        self.assertIn("Not running", out.getvalue())

    def test_start_over_ssh_borrows_the_desktop_session(self):
        socket_path = self.root / "wayland-7"
        socket_path.touch()
        shell = dict(PATH="/usr/bin", SSH_CONNECTION="10.0.0.2 1 10.0.0.3 22")
        desktop = dict(
            WAYLAND_DISPLAY="wayland-7",
            XDG_RUNTIME_DIR=str(self.root),
            XDG_CURRENT_DESKTOP="COSMIC",
            PATH="/opt/session/bin",
        )
        stale = dict(WAYLAND_DISPLAY="wayland-gone", XDG_RUNTIME_DIR=str(self.root))
        with (
            patch.dict(os.environ, shell, clear=True),
            patch.object(
                self.cli, "account_environments", return_value=[shell, stale, desktop]
            ),
        ):
            env = self.cli.session_environment()
            self.assertEqual(env["WAYLAND_DISPLAY"], "wayland-7")
            self.assertEqual(env["XDG_CURRENT_DESKTOP"], "COSMIC")
            self.assertEqual(env["PATH"], "/usr/bin")
            self.assertNotIn("SSH_CONNECTION", env)
            with patch.object(self.cli, "account_environments", return_value=[shell]):
                with self.assertRaisesRegex(ValueError, "Log in on this PC"):
                    self.cli.session_environment()
        with patch.dict(os.environ, dict(DISPLAY=":0"), clear=True):
            self.assertIsNone(self.cli.session_environment())
        self.assertTrue(any("PATH" in env for env in self.cli.account_environments()))

    def test_start_reports_a_launcher_that_cannot_open(self):
        (self.root / "run.py").write_text("raise SystemExit(1)\n")
        with (
            patch.object(self.cli, "HOME", self.root),
            patch.object(self.cli, "session_environment", return_value=None),
            patch("sys.stdout", io.StringIO()),
        ):
            with self.assertRaisesRegex(ValueError, "could not start"):
                self.cli.lifecycle("start")

    def test_start_runs_the_launcher_as_the_desktop_application(self):
        started = []

        class Child:
            def __init__(self, command, **options):
                started.append(command)
                self.scoped = "--scope" in command

            def poll(self):
                # The scoped attempt fails, as without a systemd user manager.
                return 1 if self.scoped else None

        answers = iter([OSError(), dict(running=True)])

        def status(op):
            reply = next(answers)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with (
            patch.object(self.cli.shutil, "which", return_value="/usr/bin/systemd-run"),
            patch.object(self.cli.subprocess, "Popen", Child),
            patch.object(self.cli, "request", side_effect=status),
            patch.object(self.cli, "session_environment", return_value=None),
        ):
            self.cli.launch()
        scoped, direct = started
        self.assertRegex(
            " ".join(scoped),
            r"systemd-run --user --scope .*--slice=app\.slice --unit=app-allmachine-[0-9a-f]{8}\.scope -- ",
        )
        self.assertEqual(direct, scoped[-2:])
        self.assertTrue(direct[-1].endswith("run.py"))

    def test_start_can_leave_the_window_closed(self):
        from allmachine import headless

        args = headless.parser(graphical=True).parse_args(["start", "--hidden"])
        with patch.object(self.cli, "site_file", return_value=dict(url="https://work.example.org")):
            with patch.object(self.cli, "session_environment", return_value=None), patch("sys.stdout", io.StringIO()):
                with patch.object(self.cli, "app_scope", return_value=[]), patch.object(self.cli.subprocess, "Popen") as run:
                    with patch.object(self.cli, "request", return_value=dict(running=True)):
                        self.cli.dispatch(args)
        self.assertEqual(run.call_args.args[0][1:], [str(self.root / "run.py"), "--hidden"])
        with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
            headless.parser().parse_args(["start", "--hidden"])

    def test_start_and_quit_report_the_result(self):
        with (
            patch.object(self.cli, "launch") as launch,
            patch("sys.stdout", io.StringIO()) as out,
        ):
            self.cli.lifecycle("start")
            launch.assert_called_once_with(hidden=False)
            child = self.start()
            self.cli.lifecycle("start")
            launch.assert_called_once_with(hidden=False)

            def stop(op):
                self.assertEqual(op, "stop")
                child.terminate()

            with patch.object(self.cli, "request", side_effect=stop):
                self.cli.lifecycle("quit", yes=True)
        self.assertEqual(
            out.getvalue().split("\n")[:3], ["Started.", "Already running.", "Stopped."]
        )

    def test_leftover_lock_is_not_a_running_launcher(self):
        from allmachine import headless

        (self.root / "launcher.lock").write_text("999999999\nAllmachine\nhost\n")
        self.assertEqual(self.cli.read_status(), dict(running=False))
        self.assertFalse(client.launcher_running(self.root, self.root))
        child = self.start()
        self.assertTrue(client.launcher_running(self.root, self.root))
        with self.assertRaisesRegex(ValueError, "starting or busy"):
            self.cli.read_status()
        child.kill()
        self.assertEqual(headless.setting_change("commands", "On"), dict(commands=True))
        self.assertEqual(headless.setting_change("timeout", "0"), dict(timeout=0))
        with self.assertRaises(ValueError):
            headless.setting_change("commands", "maybe")
        args = headless.parser(graphical=True).parse_args(["set", "desktop", "on"])
        self.assertEqual((args.setting, args.value), ("desktop", "on"))
        self.assertEqual(headless.parser(graphical=True).parse_args(["cancel"]).action, "cancel")

    def test_busy_launcher_points_to_force(self):
        self.start()
        with (
            patch.object(
                self.cli, "request", side_effect=ValueError("The client is busy.")
            ),
            patch("builtins.input", return_value="yes"),
        ):
            with self.assertRaisesRegex(ValueError, "allmachine quit --force"):
                self.cli.lifecycle("quit", False)


@unittest.skipUnless(
    linux.W and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
    "Run with PySide6 and QT_QPA_PLATFORM=offscreen",
)
class CloudAppsTest(unittest.TestCase):
    """The page with cloud apps, whose words were written by agents."""

    KEY, OTHER = "a" + "1" * 16, "a" + "2" * 16

    def setUp(self):
        self.gui = linux.W.QApplication.instance() or linux.W.QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        client.private_json(self.root / "preferences.json", dict(check_updates=False, mode="browser"))
        self.win = linux.Window(self.root, self.root, dict(url="https://work.example.org"))
        self.addCleanup(self.finish)
        self.win.heartbeat.stop()
        self.asked, self.replies = [], {}
        self.apps = [self.app()]

        class Portal:
            url, saved = "https://work.example.org", None

            def call(portal, endpoint, data=None):
                self.asked.append((endpoint, data))
                if endpoint == "client-apps":
                    if isinstance(self.apps, Exception):
                        raise self.apps
                    return dict(apps=self.apps, address=True)
                reply = self.replies.get(endpoint.split("?")[0])
                if isinstance(reply, Exception):
                    raise reply
                return reply or {}

            def logout(portal):
                pass

        self.win.portal = Portal()
        self.offer([dict(id=self.KEY, name="Weather")])
        self.win.show()

    def finish(self):
        self.win.closing = True
        self.win.close()

    def app(self, **changes):
        return dict(
            dict(id=self.KEY, name="Weather", description="Shows it", status="healthy", step="", error="", icon="", opens=True,
                 asks=False, said=None, card=None, actions=[]),
            **changes,
        )  # fmt: skip

    def offer(self, apps):
        self.win.profile = dict(me=dict(name="alice", role="admin"), locations=[], apps=apps)
        self.win.offer_apps()

    def wait(self, test):
        until = time.monotonic() + 4
        while time.monotonic() < until:
            self.gui.processEvents()
            if test():
                return
            time.sleep(0.01)
        self.fail(f"Timed out. {self.win.notice.text()} {self.texts()}")

    def texts(self):
        page = self.win.stack.widget(self.win.pages["Cloud apps"]).widget()
        return [w.text() for w in page.findChildren(linux.W.QLabel)]

    def buttons(self):
        page = self.win.stack.widget(self.win.pages["Cloud apps"]).widget()
        return {w.text(): w for w in page.findChildren(linux.W.QPushButton)}

    def tab(self):
        return self.win.links[list(self.win.pages).index("Cloud apps")]

    def test_it_is_there_only_where_the_server_offers_apps(self):
        self.assertFalse(self.tab().isHidden())
        self.assertTrue(self.win.tray_apps.menuAction().isVisible())
        self.assertEqual([a.text() for a in self.win.tray_apps.actions()], ["Weather"])
        self.win.go("Cloud apps")
        self.offer(None)  # Switched off, an older server or another account.
        self.assertTrue(self.tab().isHidden())
        self.assertFalse(self.win.tray_apps.menuAction().isVisible())
        self.assertNotEqual(self.win.stack.currentIndex(), self.win.pages["Cloud apps"])
        for odd in ("x", 5, {}, [None, dict(id="../x", name="Bad"), dict(name="none")]):
            self.offer(odd)
        self.assertEqual(self.win.offered_apps(), [])

    def test_a_card_is_shown_as_plain_text(self):
        bad = "<b>Linux</b> <img src=x>"
        self.apps = [self.app(name=bad, card=dict(info=[dict(label="Hall", value=bad)], status="Two & more", progress=40, age=130))]
        with patch.object(client, "WINDOWS", True):
            self.win.go("Cloud apps")
            self.wait(lambda: "Hall" in self.texts())
        self.assertEqual(self.texts().count(bad), 2)  # Not reworded for Windows either.
        self.assertIn("2 min ago", self.texts())
        page = self.win.stack.widget(self.win.pages["Cloud apps"]).widget()
        for label in page.findChildren(linux.W.QLabel):
            self.assertEqual(label.textFormat(), linux.C.Qt.TextFormat.PlainText, label.text())
        self.assertEqual(page.findChildren(linux.W.QProgressBar)[0].value(), 40)

    def test_it_opens_through_the_dashboard(self):
        self.win.go("Cloud apps")
        self.wait(lambda: "Open  ↗" in self.buttons())
        with patch.object(linux.webbrowser, "open") as browser, patch.object(client, "reachable", return_value=False):
            self.buttons()["Open  ↗"].click()
            self.wait(lambda: browser.called)
        browser.assert_called_once_with("https://work.example.org/api/app-open?id=" + self.KEY)
        self.assertFalse(any(endpoint == "work-target" for endpoint, _ in self.asked))

    def test_a_button_asks_when_the_app_wants_it_to_and_says_what_came_of_it(self):
        self.apps = [self.app(actions=[dict(id="measure", label="Measure & save", confirm="<i>Now?</i>"), dict(id="stop", label="Halt")])]
        self.replies["client-app-action"] = dict(said="21 °C")
        self.win.go("Cloud apps")
        self.wait(lambda: "Measure && save" in self.buttons())
        with patch.object(linux, "choose_plain", return_value=False) as ask:
            self.buttons()["Measure && save"].click()
        ask.assert_called_once_with("Weather", "Weather asks: <i>Now?</i>", "Measure & save")
        self.assertFalse(any(endpoint == "client-app-action" for endpoint, _ in self.asked))
        with patch.object(linux, "choose_plain", return_value=True):
            self.buttons()["Measure && save"].click()
            self.wait(lambda: self.win.notice.text() == "Weather: 21 °C")
        self.assertIn(("client-app-action", dict(id=self.KEY, action="measure")), self.asked)
        self.replies["client-app-action"] = ValueError("The app answered 500: broken")
        self.buttons()["Halt"].click()
        self.wait(lambda: "broken" in self.win.notice.text())

    def test_states_that_need_somebody_and_ones_without_apps(self):
        self.apps = [self.app(status="new", asks=True, opens=False), self.app(id=self.OTHER, status="exited", error="It ended")]
        self.win.go("Cloud apps")
        self.wait(lambda: "Waiting for you" in self.texts())
        for words in ("Stopped", "It ended", "Waits for your decision on the dashboard."):
            self.assertIn(words, self.texts())
        self.assertNotIn("Open  ↗", self.buttons())
        self.apps = []
        self.win.load_apps()
        self.wait(lambda: any("no apps yet" in words for words in self.texts()))
        self.apps = ValueError("away")
        self.win.load_apps()
        self.wait(lambda: any("could not be read: away" in words for words in self.texts()))

    def test_it_asks_only_while_somebody_looks(self):
        self.win.apps_loaded = 0
        self.win.monitor()
        self.assertNotIn(("client-apps", None), self.asked)
        self.win.go("Cloud apps")
        self.wait(lambda: not self.win.apps_loading)
        count = self.asked.count(("client-apps", None))
        self.win.monitor()
        self.assertEqual(self.asked.count(("client-apps", None)), count)
        self.win.apps_loaded = 0
        self.win.monitor()
        self.wait(lambda: self.asked.count(("client-apps", None)) == count + 1)

    def test_an_icon_is_fetched_once_and_a_strange_one_does_no_harm(self):
        import base64

        image = linux.G.QImage(300, 200, linux.G.QImage.Format.Format_RGB32)
        image.fill(linux.C.Qt.GlobalColor.red)
        store = linux.C.QBuffer()
        store.open(linux.C.QIODevice.OpenModeFlag.WriteOnly)
        image.save(store, "PNG")
        self.replies["client-app-icon"] = dict(data=base64.b64encode(bytes(store.data())).decode())
        self.apps = [self.app(icon="v1")]
        self.win.go("Cloud apps")
        self.wait(lambda: self.win.app_icons)
        picture = self.win.app_icons[self.KEY, "v1"]
        self.assertLessEqual(max(picture.width(), picture.height()), 28)
        self.win.load_apps()
        self.wait(lambda: not self.win.apps_loading)
        self.assertEqual(sum(endpoint.startswith("client-app-icon") for endpoint, _ in self.asked), 1)
        for data in (b"", b"no picture", b"\x89PNG\r\n\x1a\n" + b"\xff" * 60):
            self.assertIsNone(linux.app_picture(data))
        self.replies["client-app-icon"] = dict(data="%%%")
        self.apps = [self.app(icon="v2")]
        self.win.load_apps()
        self.wait(lambda: (self.KEY, "v2") in self.win.app_icons)
        self.assertIsNone(self.win.app_icons[self.KEY, "v2"])


@unittest.skipUnless(
    linux.W and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
    "Run with PySide6 and QT_QPA_PLATFORM=offscreen",
)
class ServiceControlsTest(unittest.TestCase):
    def setUp(self):
        self.gui = linux.W.QApplication.instance() or linux.W.QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.url = "https://work.example.org"
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        client.private_json(
            self.root / "preferences.json", dict(check_updates=False, mode="worker")
        )
        self.jobs = []
        self.proceed = threading.Event()
        self.proceed.set()

        def work(config, stop, notify):
            self.jobs.append(config)
            notify("Connected")
            stop.wait(10)
            self.proceed.wait(10)

        def share(screen, machine, cert, notify):
            notify("Waiting for viewer")
            screen.stop_event.wait(10)

        self.enterContext(patch.object(client, "start_worker", side_effect=work))
        self.enterContext(
            patch.object(client.ScreenShare, "serve", autospec=True, side_effect=share)
        )
        self.enterContext(patch.object(client, "cosmic_session", return_value=True))
        self.enterContext(patch.object(client, "screen_requirements", return_value=[]))
        self.enterContext(patch.object(client.Portal, "logout", return_value=None))
        self.questions = []
        self.accept = True

        def ask(title, body):
            self.questions.append((title, self.win.running(), self.win.sharing()))
            return self.accept

        self.enterContext(patch.object(linux, "choose", side_effect=ask))
        self.win = w = linux.Window(self.root, self.root, dict(url=self.url))
        self.addCleanup(self.finish)
        w.heartbeat.stop()
        w.portal = client.Portal(self.url)
        w.profile = dict(
            me=dict(name="alice", role="admin"), can_share=True, locations=[]
        )
        w.set_machine(self.url, "pc", "PC", "x" * 36)
        w.info = {"version": "10.0.0"}
        w.show()

    def finish(self):
        self.proceed.set()
        self.win.stop_event.set()
        if self.win.worker:
            self.win.worker.join(3)
        self.win.pause_desktop()
        self.win.closing = True
        self.win.close()

    def wait(self, test):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.gui.processEvents()
            if test():
                return
            time.sleep(0.015)
        self.fail(
            f"Timed out. Prompts {self.questions}, notice {self.win.notice.text()}"
        )

    def both(self):
        w = self.win
        # A registered client is present by itself; only desktop sharing is a switch.
        w.ensure_presence()
        w.screen_btn.click()
        self.wait(lambda: w.running() and w.sharing() and self.jobs)
        self.questions.clear()

    def test_a_message_can_be_dismissed_and_hides_itself(self):
        w = self.win
        w.report("Saved")
        self.assertFalse(w.notice_bar.isHidden())
        w.dismiss.click()
        self.assertTrue(w.notice_bar.isHidden())
        w.report("Failed", True)
        self.assertFalse(w.notice_bar.isHidden())
        self.assertEqual(w.notice_timer.interval(), linux.WARNING_SECONDS * 1000)
        w.notice_timer.timeout.emit()
        self.assertTrue(w.notice_bar.isHidden())
        # While something can still be cancelled the message stays.
        w.report("Waiting")
        w.cancel_pause.show()
        w.dismiss.click()
        self.assertFalse(w.notice_bar.isHidden())
        w.cancel_pause.hide()
        w.dismiss.click()
        self.assertTrue(w.notice_bar.isHidden())

    def test_terminate_leaves_without_prompting(self):
        w = self.win
        self.both()
        with patch.object(linux.W.QApplication, "quit") as leave:
            w.terminate()
            w.terminate()
        leave.assert_called_once()
        self.assertTrue(w.closing)
        self.assertEqual(self.questions, [])
        self.proceed.set()
        self.wait(lambda: not w.running())

    def test_connected_viewer_is_asked_before_being_disconnected(self):
        w = self.win
        self.both()
        w.screen_state.setText("Viewer connected · Disable remote desktop to disconnect")
        done = []
        self.accept = False
        w.pause_for(done.append, worker=True, desktop=True, prompt=("Update", "Go?"))
        self.assertEqual(self.questions, [("Update", True, True)])
        self.assertTrue(w.running() and w.sharing() and not w.pausing)
        self.assertEqual(done, [])
        self.questions.clear()
        self.accept = True
        w.pause_for(done.append, worker=True, desktop=True, prompt=("Update", "Go?"))
        self.proceed.set()
        self.wait(lambda: done)
        self.assertEqual(self.questions, [("Update", True, True)])
        self.assertFalse(w.running() or w.sharing())

    def test_cli_cancel_dismisses_a_waiting_question(self):
        w = self.win
        self.both()
        replies = []
        with patch.object(linux, "choose", REAL_CHOOSE):
            linux.C.QTimer.singleShot(
                150,
                lambda: (
                    replies.append(self.busy_error()),
                    replies.append(w.local_command(dict(op="cancel"))),
                ),
            )
            w.pause_for(replies.append, worker=True, prompt=("Sign out", "Go?"))
            self.proceed.set()
            self.wait(lambda: len(replies) == 2 and not w.pausing and w.running())
        self.assertIn("allmachine cancel", replies[0])
        self.assertIn("dismissed", replies[1]["canceled"])
        self.assertIsNone(w.local_command(dict(op="cancel"))["canceled"])

    def busy_error(self):
        try:
            self.win.local_command(dict(op="logout"))
        except ValueError as exc:
            return str(exc)

    def test_own_shared_folder_is_never_offered_for_mounting(self):
        w = self.win

        def shared(machine):
            return dict(
                kind="machine",
                name=f"Work · {machine}",
                folder="Work",
                machine=machine,
                share="share-" + machine,
                available=True,
                filesystem="sshfs",
                count=0,
            )

        own, other = shared("pc"), shared("laptop")
        w.profile["locations"] = [own, other]
        w.cfg["shares"] = [w.approval(own), w.approval(other)]
        self.assertTrue(w.own_share(own))
        self.assertFalse(w.own_share(other))
        # Not publishing it right now must not make it look like a remote folder.
        self.assertIsNone(w.own_folder(own))
        w.refresh_places()
        listed = [w.locations.itemText(i) for i in range(w.locations.count())]
        self.assertEqual(listed, ["laptop   /   Work"])
        self.assertEqual(w.local_command(dict(op="status"))["folders"], [other["name"]])
        started = []
        with patch.object(client, "Share", side_effect=started.append):
            w.connect_share(own)
        self.assertEqual(started, [])
        self.assertNotIn(own["name"], w.tunnels)
        self.assertFalse(client.own_share(own, {}))
        self.assertFalse(client.own_share(dict(own, kind="nas"), w.machine))

    def test_unanswered_prompt_resumes_paused_services(self):
        w = self.win
        self.both()
        done = []
        with (
            patch.object(linux, "choose", REAL_CHOOSE),
            patch.object(linux, "PROMPT_SECONDS", 0.3),
        ):
            w.pause_for(
                lambda resume: done.append(resume),
                worker=True,
                desktop=True,
                prompt=("Install update", "Install and restart?"),
            )
            self.proceed.set()
            self.wait(lambda: not w.pausing and w.running() and w.sharing())
        self.assertEqual(done, [])
        self.assertIn("No answer", w.notice.text())
        self.assertTrue(w.local_command(dict(op="status"))["worker"])

    def test_shortcut_preferences_move_and_restore(self):
        w = self.win
        parent = self.root / "Documents"
        folder = parent / "Work files"
        parent.mkdir()
        # Private whatever the umask: the shortcut folder must not be shared.
        folder.mkdir(mode=0o700)
        (folder / "Projects").write_text("mine")
        target = self.root / "allmachine-live"
        place = dict(
            mount=str(target),
            source=target.name,
            root=str(target),
            name="Projects",
            kind="share",
        )
        with patch.object(
            client, "mount_info", return_value=("fuse.sshfs", target.name)
        ):
            w.connections["Projects"] = place
            old = w.mount_links.add("Projects", place)
            w.shortcuts["Projects"] = old
            w.link_parent.setText(str(parent))
            w.link_name.setText("../outside")
            w.save_prefs()
            self.assertTrue(old.is_symlink())
            self.assertFalse((self.root / "outside").exists())
            w.link_name.setText(folder.name)
            w.save_prefs()
            new = folder / "Projects (2)"
            self.assertEqual(new.readlink(), target)
            self.assertEqual(w.shortcuts["Projects"], new)
            self.assertFalse(old.is_symlink())
            saved = client.settings(w.path, w.site)
            self.assertEqual(saved["shortcut_folder"], str(folder))
            restarted = client.MountLinks(
                self.root, self.root, saved["shortcut_folder"]
            )
            self.assertEqual(restarted.add("Projects", place), new)
            w.link_parent.setText(str(self.root))
            w.link_name.setText(client.DEFAULT_LINK_FOLDER)
            w.save_prefs()
            self.assertFalse(new.is_symlink())
            self.assertEqual(old.readlink(), target)
            self.assertEqual((folder / "Projects").read_text(), "mine")
            w.drop_share("Projects")
            self.assertFalse(old.is_symlink())

    def test_failed_shortcut_move_preserves_originals(self):
        w = self.win
        target = self.root / "allmachine-one"
        place = dict(mount=str(target), source=target.name)
        with patch.object(
            client, "mount_info", return_value=("fuse.sshfs", target.name)
        ):
            w.connections.update(One=place, Two=dict(place, source="wrong"))
            old = w.mount_links.add("One", place)
            w.link_name.setText("New")
            w.save_prefs()
            self.assertTrue(old.is_symlink())
            self.assertFalse((self.root / "New/One").is_symlink())
            self.assertEqual(w.mount_links.folder, old.parent)
            self.assertNotIn("shortcut_folder", json.loads(w.path.read_text()))
            w.connections.clear()
            w.mount_links.remove(target)

    def test_tray_terminal_independent_consent_and_update_cancel(self):
        w = self.win
        w.profile["can_terminal"] = True
        w.refresh_controls()

        def connected(share, machine, cert, notify):
            notify("Ready")
            share.stop_event.wait(6)

        with (
            patch.object(client, "terminal_requirements", return_value=[]),
            patch.object(
                client.TerminalShare, "serve", autospec=True, side_effect=connected
            ),
        ):
            self.accept = False
            w.tray_terminal.trigger()
            self.assertIsNone(w.terminal)
            self.accept = True
            w.terminal_btn.click()
            self.wait(lambda: w.terminal_state.text() == "Ready")
            self.assertEqual(w.tray_terminal.text(), "Disable remote terminal")
            self.assertFalse(w.running() or w.sharing())
            session = w.terminal
            self.accept = False
            w.do_update()
            self.wait(lambda: w.terminal is not None and w.terminal is not session)
            self.assertTrue(session.stop_event.is_set())
            w.tray_terminal.trigger()
            self.wait(lambda: w.terminal is None)
            self.assertNotIn("terminal_user", w.machine)

    def test_update_restarts_with_mount_only_after_dashboard_confirmation(self):
        w = self.win
        self.accept = True
        w.remote_updates.setChecked(True)
        w.prefs_save.click()
        from unittest.mock import Mock

        w.tunnels["Mounted"] = Mock()
        pending = dict(w.machine["managed"], checked=1)
        with (
            patch.object(
                client, "device_poll", side_effect=lambda *a, **kw: dict(pending)
            ),
            patch.object(client.updates, "check", return_value={"version": "10.0.0"}),
            patch.object(w, "install_update") as install,
        ):

            def poll():
                w.next_device_poll = 0
                w.sync_device()
                self.wait(lambda: not w.device_polling)

            poll()
            install.assert_not_called()
            self.assertEqual(w.update_feedback, (1, "folders"))
            pending["restart_folders"] = True
            w.worker_state.setText("Running · job")
            poll()
            install.assert_not_called()
            self.assertEqual(w.update_feedback, (1, "job"))
            w.worker_state.setText("Idle")
            poll()
            install.assert_called_once()
            self.assertNotIn("restart_folders", w.machine["managed"])
            self.assertEqual(w.machine["managed"]["checked"], 1)
            install.call_args.args[2]()
            self.assertEqual(w.machine["managed"]["checked"], 0)
            self.assertEqual(w.update_feedback, (1, "failed"))

    def test_machine_preferences_enable_management_explicitly(self):
        w = self.win
        self.accept = False
        w.management.setChecked(True)
        w.prefs_save.click()
        self.assertNotIn("managed", w.machine)
        self.accept = True
        w.management.setChecked(True)
        w.prefs_save.click()
        self.assertTrue(w.machine["managed"]["grants"]["remote_config"])
        self.assertFalse(w.machine["managed"]["grants"]["remote_updates"])
        pending = dict(w.machine["managed"])
        pending["settings"] = dict(pending["settings"], worker=True, timeout=0)
        pending["applied"] = 1
        with patch.object(client, "device_poll", return_value=pending):
            w.sync_device()
            self.wait(lambda: w.running() and self.jobs)
            self.assertEqual(self.jobs[0]["timeout"], 0)
            self.assertEqual(w.machine["managed"]["applied"], 1)
        w.management.setChecked(False)
        w.prefs_save.click()
        self.assertFalse(w.machine["managed"]["grants"]["remote_config"])

    def test_the_logo_is_the_dashboards_and_replaces_the_folder(self):
        web = Path(linux.__file__).with_name("web")
        self.assertEqual(linux.LOGO.strip(), (web / "icon.svg").read_text().strip())
        # The window's own drawing has the colours of the logo where the logo has them.
        image = linux.app_icon().pixmap(128, 128).toImage()
        for (x, y), color in (((64, 44), "#f3fff9"), ((64, 100), "#134d44"), ((36, 58), "#90e5c1"), ((36, 82), "#90e5c1")):
            self.assertEqual(image.pixelColor(x, y).name(), color, (x, y))
        self.assertEqual(image.pixelColor(1, 1).alpha(), 0)
        base = self.root / ".local/share/allmachine"
        entries = [self.root / ".local/share/applications/allmachine.desktop", self.root / ".config/autostart/allmachine.desktop"]
        for path in (base, *(entry.parent for entry in entries)):
            path.mkdir(parents=True, exist_ok=True)
        before = "[Desktop Entry]\nType=Application\nName=Allmachine\nExec=x\nIcon=folder-remote\nTerminal=false\n"
        entries[0].write_text(before)
        linux.install_icon(base)
        self.assertFalse(entries[1].exists())
        self.assertEqual((base / "allmachine.svg").read_text(), linux.LOGO)
        after = before.replace("Icon=folder-remote", f"Icon={base}/allmachine.svg\nStartupWMClass=Allmachine")
        self.assertEqual(entries[0].read_text(), after)
        # KDE only looks again when the folder changed, so the file has to be replaced.
        folder, kept = entries[0].parent, entries[0].stat().st_ino
        self.assertGreaterEqual(folder.stat().st_mtime, entries[0].stat().st_mtime)
        self.assertEqual([path.name for path in folder.iterdir()], ["allmachine.desktop"])
        linux.install_icon(base)
        self.assertEqual(entries[0].stat().st_ino, kept)  # Once is enough.
        # Written in place, by the installer or by 0.26.0: replaced once, as it is.
        os.utime(folder, (1, 1))
        linux.install_icon(base)
        self.assertNotEqual(folder.stat().st_mtime, 1)
        self.assertEqual(entries[0].read_text(), after)
        # One that somebody gave an icon of their own keeps it.
        entries[1].write_text(before.replace("folder-remote", "mine"))
        linux.install_icon(base)
        self.assertEqual((entries[0].read_text(), "Icon=mine" in entries[1].read_text()), (after, True))
        script = (web.parent / "download.py").read_text()
        self.assertNotIn("folder-remote", script)
        self.assertIn("Icon=$d/allmachine.svg", script)

    def test_closing_the_window_leaves_the_client_running_without_a_tray(self):
        w = self.win
        with patch.object(w, "quit") as leave, patch.object(linux, "still_running") as said:
            w.close()
            self.assertFalse(w.isVisible())
            leave.assert_not_called()
            # Once is enough, also where there is no tray to say it.
            w.show()
            w.close()
            said.assert_called_once_with()
            # Who chose that closing ends the client keeps that.
            w.cfg["tray"] = False
            w.show()
            w.close()
            leave.assert_called_once_with()

    def test_saving_preferences_without_a_tray_keeps_the_choice(self):
        w = self.win
        self.assertTrue(w.to_tray.isEnabled())
        w.save_prefs()
        self.assertTrue(json.loads(w.path.read_text())["tray"])

    def test_a_tray_that_comes_after_the_client_gets_the_icon(self):
        w = self.win
        made = []

        def icon(*_):
            made.append(MagicMock())
            return made[-1]

        with patch.object(linux.W, "QSystemTrayIcon", side_effect=icon), patch.object(linux, "tray_ready") as ready:
            ready.return_value = False
            w.find_tray()
            self.assertEqual(made, [])
            self.assertTrue(w.tray_timer.isActive())
            # Qt never registers an icon made before the tray was there, so it takes a new one.
            ready.return_value = True
            w.find_tray()
            made[0].show.assert_called_once_with()
            made[0].setContextMenu.assert_called_once_with(w.menu)
            self.assertIs(w.tray, made[0])
            self.assertFalse(w.tray_timer.isActive())

    def test_an_update_keeps_a_closed_window_closed(self):
        w = self.win
        w.lock = MagicMock()
        for visible in (True, False):
            w.setVisible(visible)
            with patch.object(client, "relaunch") as again, patch.object(linux.updates, "install"):
                w.install_update({}, self.url, lambda: None)
                self.wait(lambda: again.called)  # noqa: B023
                again.assert_called_once_with(self.root, hidden=not visible)

    def test_one_button_saves_all_preferences(self):
        w = self.win
        w.refresh_controls()
        page = w.pref_tabs.parentWidget()
        saving = [b.text() for b in page.findChildren(linux.W.QPushButton) if "references" in b.text()]
        self.assertEqual(saving, ["Save preferences"])
        # What is not changed on the Machine tab is not asked about or touched.
        before = dict(w.machine)
        w.startup_check.setChecked(True)
        w.prefs_save.click()
        self.assertTrue(json.loads(w.path.read_text())["check_updates"])
        self.assertEqual((w.machine, self.questions), (before, []))
        # A no to more access keeps the other changes.
        self.accept = False
        w.startup_check.setChecked(False)
        w.management.setChecked(True)
        w.prefs_save.click()
        self.assertFalse(json.loads(w.path.read_text())["check_updates"])
        self.assertEqual((w.machine, w.management.isChecked(), len(self.questions)), (before, False, 1))
        self.assertIn("without the changes on the Machine tab", w.notice.text())
        # Neither is saved where one of the preferences is wrong.
        self.accept = True
        w.management.setChecked(True)
        w.editor.setText("/no/such/program")
        w.prefs_save.click()
        self.assertEqual(w.machine, before)
        w.editor.setText("")
        w.prefs_save.click()
        self.assertTrue(w.machine["managed"]["grants"]["remote_config"])
        self.assertEqual(w.notice.text(), "Preferences saved.")
        w.machine = {}
        w.refresh_controls()
        self.assertFalse(w.management.isEnabled())
        self.assertTrue(w.prefs_save.isEnabled())

    def test_every_service_has_a_page_a_marker_and_a_tray_switch(self):
        w = self.win
        w.refresh_controls()
        w.refresh_tray()
        self.assertEqual(set(w.indicators), set(linux.SERVICES))
        order = [name for name in w.pages if name in linux.SERVICES]
        self.assertEqual(tuple(order), linux.SERVICES)
        # One group: nothing else stands between them.
        at = [list(w.pages).index(name) for name in order]
        self.assertEqual(at, list(range(at[0], at[0] + len(at))))
        shown = [action.text() for action in w.menu.actions() if action.text() and action.isVisible()]
        self.assertEqual(
            shown[-6:-1],
            ["Disable folders", "Enable agent commands", "Enable remote terminal", "Enable remote desktop", "Enable port tunnels"],
        )

    def folders(self):
        """Two folders of this account and one this PC shares, as they are once connected."""
        w = self.win
        w.profile.update(can_publish=True, locations=[
            dict(name=name, kind="local", share=name, available=True) for name in ("Projects", "Music")
        ])
        shared = dict(name="Mine", kind="local", root=str(self.root / "mine"), publication=dict(
            id="1", directory="", machine="pc", server=self.url, user="alice", desktop=False))
        w.cfg.update(places=[shared], shares=[dict(server=self.url, user="alice", share="Projects")])
        started, stopped = [], []

        class Share:
            origin = self.url

            def __init__(self, url, share, user, title=""):
                self.share = share

            def start(self, *args):
                started.append(self.share)
                return dict(kind="nas", root="/x/" + self.share, mount="/x/" + self.share)

            def stop(self):
                stopped.append(self.share)

        class Publisher:
            def __init__(self, item, machine):
                self.end, self.name = threading.Event(), item["name"]

            def serve(self, *args):
                started.append(self.name)
                self.end.wait(10)

            def stop(self):
                stopped.append(self.name)
                self.end.set()

        for name, stand_in in (("Share", Share), ("FolderPublisher", Publisher)):
            self.enterContext(patch.object(client, name, stand_in))
        self.enterContext(patch.object(client, "requirements", return_value=[]))
        self.enterContext(patch.object(linux, "projects", return_value={}))
        self.enterContext(patch.object(w.mount_links, "add", return_value="/x"))
        self.enterContext(patch.object(w.mount_links, "remove"))
        self.addCleanup(w.close_shares)
        return started, stopped

    def test_folders_are_a_service_that_remembers_what_it_connected(self):
        w = self.win
        started, stopped = self.folders()
        w.auto_mount()
        w.resume_publications()
        self.wait(lambda: "Projects" in w.connections and "Mine" in started)
        w.refresh_controls()
        self.assertEqual(w.indicators["Folders"].text(), "On")
        # No: everything stays as it is, and so does the switch.
        self.accept = False
        w.tray_folders.trigger()
        self.wait(lambda: not w.pausing and self.questions)
        self.assertEqual((w.folders_btn.isChecked(), stopped), (True, []))
        self.accept = True
        w.tray_folders.trigger()
        self.wait(lambda: not w.cfg.get("folders", True) and not w.pausing)
        self.assertEqual((set(stopped), w.connections, w.tunnels, w.publishers), ({"Projects", "Mine"}, {}, {}, {}))
        w.refresh_tray()
        self.assertEqual((w.indicators["Folders"].text(), w.tray_folders.text()), ("Off", "Enable folders"))
        self.assertFalse(json.loads(w.path.read_text())["folders"])
        # Nothing brings a folder back while it is off: a new sign-in, a job, a command, the dashboard.
        started.clear()
        w.auto_mount()
        w.resume_publications()
        w.connect_share(dict(w.profile["locations"][1], remote=True))
        w.start_publication(w.cfg["places"][0])
        self.assertEqual((w.work_shares(), w.tunnels, w.publishers), ([], {}, {}))
        with self.assertRaisesRegex(ValueError, "Folders are off"):
            w.local_command(dict(op="mount", name="Projects"))
        self.assertFalse(w.connect_button.isEnabled())
        # What was connected and shared comes back, without a question.
        asked = len(self.questions)
        w.folders_btn.click()
        self.wait(lambda: "Projects" in w.connections and "Mine" in started)
        self.assertEqual((sorted(started), len(self.questions)), (["Mine", "Projects"], asked))
        self.assertTrue(w.folders_btn.isChecked())
        w.refresh_controls()
        self.assertEqual(w.indicators["Folders"].text(), "On")

    def test_the_dashboard_and_the_command_switch_folders_and_tunnels(self):
        w = self.win
        started, stopped = self.folders()
        w.auto_mount()
        w.resume_publications()
        self.wait(lambda: "Projects" in w.connections and "Mine" in started)
        self.accept = True
        w.management.setChecked(True)
        w.prefs_save.click()
        told = []

        def poll(answer):
            def reply(machine, feedback=None, folders=None):
                told.append(folders)
                return dict(json.loads(json.dumps(machine["managed"])), **answer)

            with patch.object(client, "device_poll", side_effect=reply):
                w.next_device_poll = 0
                w.sync_device()
                self.wait(lambda: not w.device_polling and not w.pausing)

        asked = len(self.questions)
        poll(dict(applied=1, folders=False))
        self.assertEqual((w.folders_btn.isChecked(), w.cfg["folders"], w.tunnels, w.publishers), (False, False, {}, {}))
        self.assertEqual(set(stopped), {"Projects", "Mine"})
        self.assertNotIn("folders", w.machine["managed"])
        started.clear()
        poll(dict(applied=2, folders=True))
        self.wait(lambda: "Projects" in w.connections and "Mine" in started)
        # What it is now is what the dashboard is told, and nobody at this PC was asked.
        poll({})
        self.assertEqual((told, len(self.questions)), ([True, False, True], asked))
        # From a terminal: both services, alone and together with the other settings.
        with patch.object(client.TunnelShare, "serve", autospec=True, return_value=None):
            w.local_command(dict(op="services", folders=False, tunnels=True))
            self.wait(lambda: not w.pausing and w.port_settings["enabled"])
            self.assertEqual((w.folders_btn.isChecked(), w.ports_btn.isChecked()), (False, True))
            before = client.desktop_options(w.machine)
            w.local_command(dict(op="configure", machine="pc", before=before, values=dict(before, timeout=60), services=dict(folders=True, tunnels=False)))
            self.wait(lambda: not w.pausing and w.cfg["folders"])
            self.assertEqual((w.timeout.value(), w.port_settings["enabled"]), (60, False))

    def terminal(self):
        """The menu's side of this window: its requests arrive as from the socket."""
        from allmachine import desktop_cli, headless

        w = self.win
        w.site = dict(url=self.url)
        client.private_json(self.root / "site.json", w.site)
        for name, value in dict(BASE=self.root, CONFIG=self.root, PREFS=w.path, KEY=w.key_path, HOME=self.root).items():
            self.enterContext(patch.object(desktop_cli, name, value))
        self.enterContext(patch.object(headless, "CONFIG", self.root))
        self.enterContext(patch.object(headless, "KEY", w.key_path))
        self.enterContext(
            patch.object(
                desktop_cli,
                "request",
                lambda op, **body: json.loads(json.dumps(w.local_command(json.loads(json.dumps(dict(body, op=op)))) or {})),
            )
        )
        return desktop_cli.Local()

    def test_the_terminal_menu_changes_every_preference_of_the_running_window(self):
        from allmachine import console_menu

        w, local = self.win, self.terminal()
        w.save()
        shown = local.preferences()
        self.assertEqual(list(shown), [key for key, *_ in console_menu.PREFERENCES if key in shown])
        self.assertEqual(set(shown), {key for key, *_ in console_menu.PREFERENCES})
        links = self.root / "Places"
        local.prefer(dict(theme="dark", tray=False, check_updates=True, editor="/bin/sh", route="direct", shortcut_folder=str(links)))
        self.assertEqual(
            (w.theme.currentData(), w.to_tray.isChecked(), w.startup_check.isChecked(), w.editor.text(), w.mode_route.currentData()),
            ("dark", False, True, "/bin/sh", "direct"),
        )
        self.assertEqual((w.mount_links.folder, w.link_name.text()), (links, "Places"))
        self.assertEqual(dict(local.preferences(), server=""), dict(shown, server="", theme="dark", tray=False, check_updates=True, editor="/bin/sh", route="direct", shortcut_folder=str(links)))
        # Saving in the window goes on from there.
        w.save_prefs()
        self.assertEqual(local.preferences()["editor"], "/bin/sh")
        for wrong in (dict(theme="pink"), dict(tray="no"), dict(editor="/nowhere"), dict(shortcut_folder="Places"), dict(token="x"), dict(mode="files")):
            with self.assertRaises(ValueError, msg=wrong):
                local.prefer(wrong)
        w.portal = None
        local.prefer(dict(mode="files", server="other.example.org"))
        self.assertEqual((w.cfg["mode"], w.server.text(), w.cfg["server"]), ("files", "https://other.example.org", "https://other.example.org"))

    def test_the_terminal_menu_sets_ports_folders_and_registration_of_the_window(self):
        w, local = self.win, self.terminal()
        w.save()
        wanted = dict(enabled=True, publish=[dict(port=8080, public=18080, proto="tcp", name="web")], use=[])
        with patch.object(client.TunnelShare, "serve", autospec=True, return_value=None):
            local.save_tunnels(wanted)
        self.assertEqual((w.port_settings, client.tunnel_settings(self.root)), (wanted, wanted))
        w.port_catalog = [dict(machine="box", public=80, proto="tcp", name="")]
        self.assertEqual(local.tunnels(), dict(settings=wanted, catalog=w.port_catalog, uses=w.port_uses))
        with self.assertRaises(ValueError):
            local.save_tunnels(dict(wanted, publish=[dict(port=0)]))
        w.profile["locations"] = [dict(name="Projects", share="a" * 64, kind="nfs", available=True)]
        w.cfg["places"] = [dict(kind="local", root="/srv/a", name="a", publication=dict(desktop=True)), dict(kind="local", root="/srv/b", name="b")]
        w.save()
        found = local.folders()
        self.assertEqual((found["user"], found["offered"], found["shared"], found["parents"]), ("alice", [("Projects", False, "")], [("/srv/a", True)], {}))
        # Forgetting asks for the ID first.
        with patch("builtins.input", return_value="other"), patch("sys.stdout", io.StringIO()):
            local.forget()
        self.assertTrue(w.key_path.exists())
        with self.assertRaises(ValueError):
            w.local_command(dict(op="forget", machine="other"))
        w.local_command(dict(op="forget", machine="pc"))
        self.wait(lambda: not w.machine)
        self.assertFalse(local.registered)

    def test_the_terminal_menu_sets_a_client_that_is_not_running(self):
        from allmachine import desktop_cli

        w, local = self.win, self.terminal()
        w.save()
        with patch.object(desktop_cli, "request", side_effect=FileNotFoundError), patch.object(desktop_cli, "launcher_process", return_value=None):
            self.assertFalse(local.running())
            local.prefer(dict(theme="light", editor="/bin/sh"))
            local.save_tunnels(dict(enabled=True, publish=[], use=[]))
            self.assertTrue(local.tunnels()["settings"]["enabled"])
            self.assertIn("Start the client", local.folders()["reason"])
            with patch("builtins.input", return_value="yes"), patch("sys.stdout", io.StringIO()):
                local.apply(dict(timeout=60, folders=False))
        self.assertEqual((local.values()["timeout"], local.values()["folders"]), (60, False))
        saved = json.loads(w.path.read_text())
        self.assertEqual((saved["theme"], saved["editor"]), ("light", ["/bin/sh"]))

    def test_port_tunnels_are_switched_from_the_tray(self):
        w = self.win
        with patch.object(client.TunnelShare, "serve", autospec=True, side_effect=lambda share, *a: share.stop_event.wait(5) if hasattr(share, "stop_event") else None):
            w.refresh_controls()
            w.refresh_tray()
            self.assertTrue(w.tray_ports.isEnabled())
            w.tray_ports.trigger()
            w.refresh_tray()
            self.assertEqual(w.tray_ports.text(), "Disable port tunnels")
            self.assertTrue(client.tunnel_settings(w.path.parent)["enabled"])
            w.tray_ports.trigger()
            w.refresh_tray()
            self.assertEqual(w.tray_ports.text(), "Enable port tunnels")
            self.assertFalse(client.tunnel_settings(w.path.parent)["enabled"])
        w.machine = {}
        w.refresh_controls()
        w.refresh_tray()
        self.assertFalse(w.tray_ports.isEnabled())
        # Folders of the server need no registration.
        self.assertTrue(w.tray_folders.isEnabled())

    def test_tray_toggle_actions_share_consent_and_status(self):
        w = self.win
        w.hide()
        w.refresh_tray()
        self.assertEqual(w.tray_screen.text(), "Enable remote desktop")
        self.assertEqual(w.tray_commands.text(), "Enable agent commands")
        self.assertTrue(w.tray_commands.isVisible())
        self.accept = False
        w.tray_screen.trigger()
        self.assertFalse(w.screen_btn.isChecked())
        self.assertFalse(w.sharing())
        self.accept = True
        # Presence needs no switch: a registered client connects by itself.
        w.ensure_presence()
        self.wait(lambda: w.running() and self.jobs)
        self.assertFalse(self.jobs[0]["agent_work"])
        w.tray_commands.trigger()
        self.wait(lambda: len(self.jobs) == 2)
        self.assertTrue(self.jobs[-1]["agent_work"])
        w.tray_screen.trigger()
        self.wait(lambda: w.sharing())
        w.refresh_tray()
        self.assertEqual(w.tray_screen.text(), "Disable remote desktop")
        self.assertEqual(w.tray_commands.text(), "Disable agent commands")
        self.assertTrue(w.screen_btn.isChecked())
        w.tray_commands.trigger()
        self.wait(lambda: len(self.jobs) == 3 and w.running())
        self.assertFalse(self.jobs[-1]["agent_work"])
        self.assertTrue(w.sharing())
        w.tray_screen.trigger()
        self.wait(lambda: not w.sharing())
        self.assertTrue(w.running())
        self.assertEqual(w.tray_screen.text(), "Enable remote desktop")
        self.assertNotIn("worker_user", w.machine)
        self.assertNotIn("desktop_user", w.machine)

    def test_presence_and_agent_commands_are_independent(self):
        w = self.win
        self.both()
        screen = w.screen
        self.assertFalse(self.jobs[0]["agent_work"])
        self.assertNotIn("worker_user", json.loads(w.key_path.read_text()))
        self.accept = False
        w.agent_work.click()
        self.wait(lambda: len(self.jobs) == 2)
        self.assertFalse(w.agent_work.isChecked())
        self.assertFalse(self.jobs[-1]["agent_work"])
        self.accept = True
        w.agent_work.click()
        self.wait(lambda: len(self.jobs) == 3)
        self.assertTrue(self.jobs[-1]["agent_work"])
        self.assertEqual(self.questions, [("Allow agent commands?", False, True)] * 2)
        w.metrics.click()
        self.wait(lambda: len(self.jobs) == 4)
        self.assertFalse(self.jobs[-1]["metrics"])
        w.timeout.setValue(111)
        w.timeout.editingFinished.emit()
        self.wait(lambda: len(self.jobs) == 5)
        self.assertEqual(self.jobs[-1]["timeout"], 111)
        w.agent_work.click()
        self.wait(lambda: len(self.jobs) == 6 and w.running())
        self.assertFalse(self.jobs[-1]["agent_work"])
        # Turning the permission off keeps the PC online in the dashboard.
        self.assertTrue(w.running())
        self.assertEqual(w.indicators["Agent commands"].text(), "Off")
        self.assertIs(screen, w.screen)
        self.assertFalse(screen.stop_event.is_set())

    def test_presence_restarts_by_itself_but_not_in_browser_mode(self):
        w = self.win
        self.assertTrue(w.worker_permitted())
        w.cfg["mode"] = "browser"
        w.ensure_presence()
        self.assertFalse(w.running())
        w.cfg["mode"] = "worker"
        w.monitor()
        self.wait(lambda: w.running() and len(self.jobs) == 1)
        w.monitor()
        self.assertEqual(len(self.jobs), 1)
        # A connection that ends by itself is not retried at once.
        self.proceed.set()
        w.stop_event.set()
        self.wait(lambda: not w.running())
        w.presence_retry = time.monotonic() + 30
        w.monitor()
        self.assertFalse(w.running())
        w.presence_retry = 0
        w.set_machine("https://other.example.org", "pc", "PC", "x" * 36)
        self.assertFalse(w.worker_permitted())
        w.ensure_presence()
        self.assertFalse(w.running())

    def test_no_command_limit_can_be_saved_while_running(self):
        w = self.win
        self.both()
        w.timeout.setValue(0)
        w.timeout.editingFinished.emit()
        self.wait(lambda: len(self.jobs) == 2)
        self.assertEqual(w.timeout.text(), "No limit")
        self.assertEqual(self.jobs[-1]["timeout"], 0)
        self.assertEqual(json.loads(w.path.read_text())["timeout"], 0)

    def test_cancel_update_waits_and_resumes_once(self):
        w = self.win
        self.both()
        self.accept = False
        self.proceed.clear()
        old = w.screen
        w.install_btn.click()
        self.assertTrue(w.stop_event.is_set())
        self.assertTrue(old.stop_event.is_set())
        self.wait(lambda: not w.sharing())
        self.assertTrue(w.running())
        self.assertFalse(self.questions)
        w.quit()
        self.proceed.set()
        self.wait(lambda: w.running() and w.sharing() and len(self.jobs) == 2)
        self.assertEqual(self.questions, [("Install update", False, False)])
        self.assertTrue(w.screen_btn.isChecked())
        self.assertFalse(w.installing)
        self.assertIsNot(old, w.screen)

    def test_install_only_after_services_exit_and_confirmation(self):
        from unittest.mock import Mock

        w = self.win
        self.both()
        saved = w.key_path.read_bytes()
        w.lock = Mock()
        observed = []

        def install(origin, info, base):
            observed.append(
                (origin, info, base, list(self.questions), w.running(), w.sharing())
            )

        with (
            patch.object(linux.updates, "install", side_effect=install),
            patch.object(linux.os, "execv") as restart,
        ):
            w.install_btn.click()
            self.wait(lambda: restart.called)
        self.assertEqual(
            observed,
            [
                (
                    self.url,
                    w.info,
                    self.root,
                    [("Install update", False, False)],
                    False,
                    False,
                )
            ],
        )
        self.assertEqual(w.key_path.read_bytes(), saved)
        w.lock.unlock.assert_called_once()
        restart.assert_called_once()

    def test_install_failure_resumes_only_previous_services(self):
        w = self.win
        w.ensure_presence()
        self.wait(lambda: len(self.jobs) == 1)
        with patch.object(
            linux.updates, "install", side_effect=ValueError("Invalid update")
        ) as install:
            w.do_update()
            self.wait(
                lambda: install.called and not w.installing and len(self.jobs) == 2
            )
        self.assertIn("Invalid update", w.notice.text())
        self.assertEqual(self.questions, [("Install update", False, False)])
        self.assertTrue(w.running())
        self.assertFalse(w.sharing())

    def test_signout_and_registration(self):
        w = self.win
        self.both()
        w.sign_out()
        self.wait(lambda: w.portal is None)
        self.assertEqual(self.questions, [("Sign out", False, False)])
        self.assertTrue(w.screen_btn.isChecked())
        w.portal = client.Portal(self.url)
        w.profile = dict(
            me=dict(name="bob", role="admin"), can_share=True, locations=[]
        )
        # Presence belongs to the registration, not to whoever is signed in.
        self.assertTrue(w.worker_permitted())
        w.profile["me"]["name"] = "alice"
        w.ensure_presence()
        w.resume_desktop()
        self.wait(lambda: w.running() and w.sharing())
        w.clear_key.click()
        self.wait(lambda: not w.machine)
        self.assertFalse(w.key_path.exists())
        self.assertFalse(w.worker_permitted())
        self.assertFalse(w.screen_btn.isChecked())
        self.assertEqual(self.questions[-1], ("Forget registration", False, False))

    def test_forget_display_and_folder_pause_only_affected_service(self):
        w = self.win
        folder = self.root / "project"
        folder.mkdir()
        w.save_local(dict(name="local", root=str(folder), kind="local"), adding=True)
        self.both()
        old = w.worker
        choice = client.display_choice(w.machine, create=True)
        choice.touch()
        w.forget_display_btn.click()
        self.wait(lambda: not choice.exists() and w.sharing())
        self.assertIs(w.worker, old)
        self.assertEqual(self.questions[-1], ("Forget display?", True, False))
        screen = w.screen
        w.remove.click()
        self.wait(lambda: not w.cfg["places"] and w.running())
        self.assertIs(w.screen, screen)
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.questions[-1], ("Forget location", False, True))

    def test_a_tunnel_session_ends_with_what_allowed_it(self):
        w = self.win

        def serve(session, machine, cert, notify):
            session.stop_event.wait(10)

        with patch.object(client.TunnelShare, "serve", autospec=True, side_effect=serve):
            self.accept = True
            w.management.setChecked(True)
            w.prefs_save.click()
            session = w.port_share
            self.assertTrue(session.remote)  # Tunnels are off: it waits for the dashboard.
            w.management.setChecked(False)
            w.prefs_save.click()
            self.assertEqual((session.remote, session.stop_event.is_set(), w.port_share), (False, True, None))
            # On, and then the registration goes.
            w.use_ports(dict(enabled=True, publish=[], use=[]))
            session = w.port_share
            self.assertFalse(session.remote)
            w.clear_key.click()
            self.wait(lambda: not w.key_path.exists())
            self.assertEqual((session.stop_event.is_set(), w.port_share), (True, None))

    def test_cancel_during_long_running_command_skips_prompt(self):
        w = self.win
        self.both()
        self.proceed.clear()
        w.clear_key.click()
        self.wait(lambda: w.cancel_pause.isVisible())
        w.cancel_pause.click()
        self.proceed.set()
        self.wait(lambda: len(self.jobs) == 2 and w.sharing())
        self.assertFalse(self.questions)
        self.assertTrue(w.key_path.exists())

    def test_missing_vnc_tools_install_with_worker_running(self):
        w = self.win
        self.both()
        worker = w.worker
        missing = ["cosmic_vnc"]
        with (
            patch.object(client, "screen_requirements", side_effect=lambda: missing),
            patch.object(
                client, "setup_screen", side_effect=lambda origin: missing.clear()
            ) as install,
        ):
            w.vnc_btn.click()
            self.wait(lambda: install.called and not w.setting_up and w.sharing())
        self.assertEqual(self.questions, [("Install VNC tools?", True, False)])
        self.assertIs(w.worker, worker)

    def test_presence_requires_registration_with_the_selected_server(self):
        for server, expected in [
            (self.url, True),
            ("https://other.example.org", False),
        ]:
            with self.subTest(server=server), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                client.private_json(
                    root / "preferences.json",
                    dict(check_updates=False, username="alice", server=server),
                )
                client.private_json(root / "machine.json", self.win.machine)
                w = linux.Window(root, root, dict(url=self.url))
                w.heartbeat.stop()
                self.assertEqual(w.worker_permitted(), expected)
                # It connects on its own at startup, signed in or not.
                self.assertEqual(w.running(), expected)
                self.assertNotIn("worker_user", w.machine)
                w.stop_event.set()
                if w.worker:
                    w.worker.join(3)
                w.closing = True
                w.close()

    def test_quit_waits_and_does_not_restart(self):
        w = self.win
        self.both()
        with patch.object(linux.W.QApplication, "quit") as quit_app:
            w.quit()
            self.wait(lambda: quit_app.called)
        self.assertEqual(self.questions, [("Quit Allmachine", False, False)])
        self.assertTrue(w.closing)
        self.assertEqual(len(self.jobs), 1)

    def test_refresh_does_not_restart_after_session_change(self):
        w = self.win
        self.both()
        w.do_update()
        w.generation += 1
        self.wait(lambda: not w.pausing)
        self.assertFalse(w.running() or w.sharing())
        self.assertFalse(self.questions)


@unittest.skipUnless(
    linux.W and os.environ.get("QT_QPA_PLATFORM") == "offscreen",
    "Run with PySide6 and QT_QPA_PLATFORM=offscreen",
)
class NativeWorkflowTest(unittest.TestCase):
    def test_the_port_tunnels_page_saves_what_it_shows(self):
        gui = linux.W.QApplication.instance() or linux.W.QApplication([])
        self.assertIsNotNone(gui)
        url = "https://example.test"
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
        ):
            root = Path(tmp)
            client.private_json(
                root / "preferences.json", dict(check_updates=False, mode="files")
            )
            # Settings of the first version are shown as published ports.
            client.private_json(root / "tunnels.json", dict(enabled=True, ports="8080"))
            win = linux.Window(root, root, dict(url=url))
            self.addCleanup(win.close)
            win.closing = True  # nothing connects in this test
            self.assertIn("Port tunnels", win.indicators)
            self.assertTrue(win.ports_btn.isChecked())
            self.assertEqual(win.publish_table.rowCount(), 1)
            win.publish_table.item(0, 1).setText("18080")
            win.publish_table.item(0, 3).setText("web")
            win.publish_row(dict(port=53, public=53, proto="udp", name=""))
            # What another computer publishes, and one port taken that is not offered now.
            win.port_catalog = [dict(machine="alpha", public=5432, proto="tcp", name="db")]
            win.port_settings["use"] = [dict(machine="gone", public=9000, proto="tcp", local=9001)]
            win.fill_uses()
            self.assertEqual(win.use_table.rowCount(), 2)
            self.assertEqual(win.use_table.item(0, 2).text(), "5432 · db")
            self.assertEqual(win.use_table.item(1, 4).text(), "Not published right now.")
            win.use_table.item(0, 0).setCheckState(linux.C.Qt.Checked)
            win.use_table.item(0, 3).setText("15432")
            win.save_ports()
            saved = json.loads((root / "tunnels.json").read_text())
            self.assertEqual(
                saved["publish"],
                [
                    dict(port=8080, public=18080, proto="tcp", name="web"),
                    dict(port=53, public=53, proto="udp", name=""),
                ],
            )
            self.assertEqual(
                saved["use"],
                [
                    dict(machine="alpha", public=5432, proto="tcp", local=15432),
                    dict(machine="gone", public=9000, proto="tcp", local=9001),
                ],
            )
            # A port that is no number is refused and nothing is saved.
            win.publish_table.item(0, 0).setText("eighty")
            win.save_ports()
            self.assertEqual(json.loads((root / "tunnels.json").read_text()), saved)
            self.assertIn("Ports are numbers", win.notice.text())

    def test_theme_and_local_sharing_consent(self):
        gui = linux.W.QApplication.instance() or linux.W.QApplication([])
        url = "https://work.example.org"
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
        ):
            root = Path(tmp)
            client.private_json(
                root / "preferences.json", dict(check_updates=False, mode="files")
            )
            win = linux.Window(root, root, dict(url=url))
            self.assertEqual(win.theme.currentData(), "system")
            win.theme.setCurrentText("Dark")
            self.assertIn(linux.DARK_STYLE, win.styleSheet())
            self.assertEqual(json.loads(win.path.read_text())["theme"], "dark")
            win.closing = True
            win.close()
            win = linux.Window(root, root, dict(url=url))
            self.assertEqual(win.theme.currentData(), "dark")
            win.theme.setCurrentText("Light")
            self.assertNotIn(linux.DARK_STYLE, win.styleSheet())
            win.portal = client.Portal(url)
            win.machine = dict(server=url, machine="pc")
            win.profile = dict(
                me=dict(name="alice", role="admin"),
                can_publish=True,
                desktop_mounts=True,
                desktop="/desktop/",
                locations=[],
            )
            win.background = lambda fn, cb, fail=None: cb(fn())

            def local(name):
                (root / name).mkdir()
                return dict(root=str(root / name), kind="local", name=name)

            decisions = iter([2, 1, 1])
            checks = []

            def respond(dialog):
                box = dialog.findChild(linux.W.QCheckBox)
                checks.append((box.isEnabled(), box.isChecked()))
                if len(checks) == 3:
                    box.setChecked(True)
                return next(decisions)

            with (
                patch.object(linux.W.QDialog, "exec", respond),
                patch.object(win, "start_publication") as start,
                patch.object(client, "publisher_python", return_value="/bin/python"),
                patch.object(client, "websocket_client", return_value=True),
            ):
                first, second, third = map(local, ["Private", "Client", "Desktop"])
                win.offer_folder(first, adding=True)
                start.assert_not_called()
                self.assertNotIn("publication", first)
                win.offer_folder(second, adding=True)
                self.assertFalse(second["publication"]["desktop"])
                win.offer_folder(third, adding=True)
                self.assertTrue(third["publication"]["desktop"])
                self.assertEqual(start.call_count, 2)
                self.assertEqual(checks, [(True, False)] * 3)
            win.portal = None
            win.closing = True
            win.close()
            gui.processEvents()

    def test_password_survives_restart_and_can_be_forgotten(self):
        gui = linux.W.QApplication.instance() or linux.W.QApplication([])
        url = "https://work.example.org"
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(client, "login_keyring") as keyring,
            patch.object(client, "Portal") as portal,
        ):
            root = Path(tmp)
            client.private_json(root / "preferences.json", dict(check_updates=False))
            portal.return_value.url = url
            portal.return_value.sign_in.return_value = dict(
                me=dict(name="alice", role="admin"), locations=[]
            )

            def launch():
                win = linux.Window(root, root, dict(url=url))
                win.sync = lambda: None
                win.background = lambda job, ok, fail=None: ok(job())
                win.show()
                gui.processEvents()
                return win

            win = launch()
            win.username.setText("alice")
            win.password.setText("sample value")
            win.remember.setChecked(True)
            win.login.click()
            keyring.assert_called_once_with("store", url, "alice", "sample value")
            self.assertNotIn("sample value", win.path.read_text())
            win.closing = True
            win.close()
            keyring.reset_mock()
            keyring.return_value = "sample value"
            win = launch()
            self.assertEqual(win.password.text(), "")
            self.assertIn("keyring", win.password.placeholderText())
            win.server.setText("other.example.org")
            win.login.click()
            self.assertFalse(win.portal)
            keyring.assert_not_called()
            win.server.setText(url)
            win.username.setText("bob")
            win.login.click()
            keyring.assert_not_called()
            win.username.setText("alice")
            win.login.click()
            keyring.assert_called_once_with("lookup", url, "alice")
            portal.return_value.sign_in.assert_called_with("alice", "sample value")
            keyring.return_value = None
            win.forget_password_btn.click()
            keyring.assert_called_with("clear", url, "alice")
            self.assertEqual(win.cfg["saved_logins"], [])
            self.assertTrue(win.forget_password_btn.isHidden())
            win.sign_out()
            win.remember.setChecked(True)
            win.password.setText("manual password")
            keyring.side_effect = ValueError("unavailable")
            win.login.click()
            self.assertTrue(win.portal)
            self.assertIn("could not be saved", win.notice.text())
            self.assertNotIn("manual password", win.path.read_text())
            win.closing = True
            win.close()

    def test_gui_and_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "allmachine-test" / "Example").mkdir(parents=True)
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
            config = dict(url=url, storage={"nas": str(root / "allmachine-test")})
            app = create_app(config, root / "jobs.sqlite", setup_token=TOKEN)
            mount = dict(
                fstype="nfs4", source=SOURCE, target=str(root / "allmachine-test")
            )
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
            with patch.object(Path, "home", return_value=root):
                win = linux.Window(root, root, dict(url=url))
            shortcut = root / "allmachine-mounts/Shared"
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
                            [],
                            0,
                            json.dumps(
                                {
                                    "filesystems": [
                                        dict(
                                            mount,
                                            fstype="fuse.sshfs",
                                            source="allmachine-test",
                                        )
                                    ]
                                }
                            ),
                        ),
                    ),
                ):
                    wait(lambda: server.started)
                    with (
                        patch.object(
                            client, "screen_requirements", return_value=["wayland_vnc"]
                        ),
                        patch.object(
                            client,
                            "packages",
                            return_value=[
                                "/usr/bin/dnf",
                                "install",
                                "tigervnc-wayland-server",
                            ],
                        ),
                        patch.object(
                            client, "setup_screen", return_value=None
                        ) as install,
                        patch.object(client, "ScreenShare") as share,
                        patch("allmachine.linux.choose", side_effect=[False, True]),
                    ):
                        win.vnc_btn.click()
                        install.assert_not_called()
                        win.vnc_btn.click()
                        wait(lambda: not win.setting_up)
                        install.assert_called_once()
                        share.assert_not_called()
                        self.assertFalse(win.sharing())
                        self.assertIn("ready", win.notice.text())
                    with (
                        patch.object(
                            client, "screen_requirements", return_value=["cosmic_vnc"]
                        ),
                        patch.object(
                            client, "setup_screen", return_value=None
                        ) as install,
                        patch.object(client, "ScreenShare") as share,
                        patch(
                            "allmachine.linux.choose", side_effect=[False, True]
                        ) as choose,
                    ):
                        win.vnc_btn.click()
                        install.assert_not_called()
                        self.assertIn(win.update_origin(), choose.call_args.args[1])
                        self.assertIn("COSMIC", choose.call_args.args[1])
                        win.vnc_btn.click()
                        wait(lambda: not win.setting_up)
                        install.assert_called_once_with(win.update_origin())
                        share.assert_not_called()
                    owner = client.Portal(url)
                    owner.call("setup", {**USER, "token": TOKEN})
                    owner.call(
                        "storage",
                        dict(op="add", storage=dict(name="Shared", kind="nas")),
                    )
                    self.assertEqual(win.stack.currentIndex(), win.pages["Login"])
                    for name, widgets in {
                        "Login": [win.password, win.login],
                        "Preferences": [
                            win.register_btn,
                            win.import_btn,
                            win.clear_key,
                            win.server,
                            win.mode,
                            win.cert_button,
                            win.metrics,
                        ],
                        "Updates": [win.update_btn, win.install_btn, win.change_log],
                        "Remote desktop": [win.screen_btn, win.vnc_btn, win.screen_log],
                        "Agent commands": [win.agent_work, win.timeout],
                        "Folders": [win.folder_tools, win.locations],
                    }.items():
                        for widget in widgets:
                            self.assertTrue(
                                win.stack.widget(win.pages[name]).isAncestorOf(widget)
                            )
                    win.server.setText("https://192.168.10.5:8791")
                    self.assertFalse(win.cert_button.isHidden())
                    win.cert_path.setText("/nonexistent/old.crt")
                    win.server.setText("work.example.org")
                    self.assertTrue(win.cert_path.isHidden())
                    self.assertTrue(win.cert_button.isHidden())
                    win.server.setText(url)
                    win.save_prefs()
                    self.assertEqual(win.cfg["cert_path"], "")
                    self.assertEqual(win.login_server.text(), url)
                    win.username.setText(USER["name"])
                    win.password.setText(USER["password"])
                    win.login.click()
                    wait(lambda: win.portal)
                    self.assertEqual(win.stack.currentIndex(), win.pages["Folders"])
                    self.assertTrue(win.locations.currentData()["remote"])
                    self.assertNotIn("source", win.locations.currentData())
                    self.assertTrue(win.locations.currentData()["share"])
                    self.assertTrue(win.connect_button.isEnabled())
                    self.assertNotIn(USER["password"], win.path.read_text())
                    self.assertEqual(win.password.text(), "")
                    # Pages that need a registered computer are covered and
                    # lead to the registration, which now lives in Preferences.
                    for cover in win.gates.values():
                        self.assertFalse(cover.isHidden())
                    self.assertNotIn("Machines", win.pages)
                    win.go_registration()
                    self.assertEqual(win.stack.currentIndex(), win.pages["Preferences"])
                    self.assertEqual(win.pref_tabs.tabText(win.pref_tabs.currentIndex()), "Registration")
                    win.machine_id.setText("testpc")
                    win.machine_name.setText("Test PC")
                    win.register_btn.click()
                    wait(lambda: win.machine)
                    self.assertEqual(win.key_path.stat().st_mode & 0o777, 0o600)
                    with (
                        patch.object(Path, "home", return_value=root),
                        patch.object(client, "cosmic_session", return_value=True),
                        patch("allmachine.linux.choose", side_effect=[False, True]),
                    ):
                        saved = client.display_choice(win.machine, create=True)
                        saved.touch()
                        win.refresh_controls()
                        self.assertFalse(win.forget_display_btn.isHidden())
                        win.forget_display_btn.click()
                        self.assertTrue(saved.exists())
                        win.forget_display_btn.click()
                        self.assertFalse(saved.exists())
                        self.assertFalse(win.sharing())
                    with (
                        patch.object(client, "screen_requirements", return_value=[]),
                        patch.object(
                            client.ScreenShare, "serve", autospec=True
                        ) as serve,
                    ):

                        def serve_mock(screen, machine, cert, notify):
                            notify("Waiting for viewer")
                            screen.stop_event.wait(6)

                        serve.side_effect = serve_mock
                        win.go("Remote desktop")
                        win.check_btn.click()
                        self.assertIn("TigerVNC ready", win.screen_log.toPlainText())
                        with patch("allmachine.linux.choose", return_value=False):
                            win.screen_btn.click()
                        self.assertFalse(win.screen_btn.isChecked())
                        self.assertFalse(win.sharing())
                        win.screen_btn.click()
                        wait(
                            lambda: "Waiting for viewer" in win.screen_log.toPlainText()
                        )
                        self.assertEqual(win.indicators["Remote desktop"].text(), "On")
                        self.assertEqual(
                            win.indicators["Agent commands"].text(), "Off"
                        )
                        self.assertTrue(win.screen_log.isReadOnly())
                        self.assertIn(
                            "desktop_user", json.loads(win.key_path.read_text())
                        )
                        win.sign_out()
                        wait(lambda: not win.sharing() and win.portal is None)
                        self.assertEqual(win.indicators["Remote desktop"].text(), "Off")
                        win.password.setText(USER["password"])
                        win.login.click()
                        wait(lambda: win.sharing() and serve.call_count == 2)
                        win.screen_btn.click()
                        wait(lambda: not win.sharing())
                        self.assertNotIn(
                            "desktop_user", json.loads(win.key_path.read_text())
                        )
                        self.assertEqual(win.indicators["Remote desktop"].text(), "Off")
                        serve.side_effect = ValueError("Display unavailable")
                        win.screen_btn.click()
                        wait(
                            lambda: (
                                "Display unavailable" in win.screen_log.toPlainText()
                            )
                        )
                        self.assertFalse(win.screen_btn.isChecked())
                        self.assertFalse(win.sharing())
                    win.go("Folders")
                    folder = str(root / "allmachine-test")
                    source = "allmachine-test"
                    tunnel = MagicMock()
                    tunnel.start.return_value = dict(
                        kind="share", source=source, root=folder, mount=folder
                    )
                    with (
                        patch("allmachine.client.Share", return_value=tunnel),
                        patch(
                            "allmachine.client.mount_info",
                            return_value=("fuse.sshfs", source),
                        ),
                        patch("allmachine.client.requirements", return_value=[]),
                    ):
                        win.connect_button.click()
                        wait(lambda: win.connections)
                        self.assertEqual(len(win.cfg["shares"]), 1)
                        self.assertEqual(shortcut.readlink(), Path(folder))
                        win.drop_share("Shared")
                        self.assertFalse(shortcut.is_symlink())
                        win.auto_mount()
                        wait(lambda: win.connections)
                        self.assertEqual(tunnel.start.call_count, 2)
                        self.assertEqual(shortcut.readlink(), Path(folder))
                        self.assertEqual(win.connections["Shared"]["root"], folder)
                        win.forget()
                        # The connection to the dashboard pauses first, so this
                        # is no longer immediate.
                        wait(lambda: not shortcut.is_symlink())
                        self.assertFalse(win.cfg["shares"])
                        mounted = []
                        identity = win.locations.currentData()["share"]
                        win.background(
                            lambda: win.project_mount(identity), mounted.append
                        )
                        wait(lambda: mounted)
                        self.assertEqual(mounted[0]["root"], folder)
                        self.assertEqual(shortcut.readlink(), Path(folder))
                        self.assertFalse(win.cfg["shares"])
                    win.refresh_places()
                    wait(lambda: win.files.count())
                    self.assertIn(str(shortcut), win.source_text.text())
                    win.cfg["tasks"] = {"Example": {"Check": ["false"]}}
                    win.go("Agent commands")
                    win.ensure_presence()

                    def live():
                        return next(
                            m
                            for m in owner.call("state")["machines"]
                            if m["id"] == "testpc"
                        )

                    wait(lambda: live()["online"])
                    self.assertTrue(live()["monitoring"])
                    self.assertFalse(live()["work"])
                    # Online without the agent-command permission.
                    self.assertEqual(win.indicators["Agent commands"].text(), "Off")
                    # Depends on where the tests run, so only the vocabulary is fixed.
                    self.assertIn(
                        live()["system"]["session"], ("wayland", "x11", "headless")
                    )
                    self.assertEqual(win.indicators["Remote desktop"].text(), "Off")
                    self.assertTrue(win.update_btn.isEnabled())
                    with patch(
                        "allmachine.updates.check", return_value=None
                    ) as updates_check:
                        win.update_btn.click()
                        wait(lambda: not win.checking)
                        self.assertTrue(win.update_btn.isEnabled())
                        self.assertIn("Up to date", win.update_text.text())
                        win.update_btn.click()
                        wait(lambda: not win.checking)
                        self.assertEqual(updates_check.call_count, 2)
                    with patch(
                        "allmachine.updates.check", return_value={"version": "10.0.0"}
                    ):
                        win.update_btn.click()
                        wait(lambda: not win.checking)
                        self.assertTrue(win.update_btn.isEnabled())
                        self.assertTrue(win.install_btn.isEnabled())
                        self.assertEqual(
                            win.links[list(win.pages).index("Updates")].text(),
                            "Updates  ●",
                        )
                        win.go("Updates")
                        self.assertTrue(
                            win.links[list(win.pages).index("Updates")].isChecked()
                        )
                        self.assertIn(
                            "Version " + linux.updates.VERSION + " · installed",
                            win.change_log.toPlainText(),
                        )
                    self.assertIn("memory", live()["metrics"])
                    # The home page card shows the client version and platform.
                    self.assertEqual(
                        live()["system"]["version"], linux.updates.VERSION
                    )
                    self.assertNotIn("folder", live()["system"])
                    self.assertEqual(live()["projects"], {})
                    self.assertEqual(owner.call("state")["jobs"], [])
                    wait(lambda: not win.polling)
                    self.assertTrue(win.profile["renew_launcher"])
                    self.assertIn("renews", win.session_note.text())
                    token = next(iter(win.portal.cookies)).value
                    win.portal.renew_after = 0
                    with patch.object(win.portal, "call", wraps=win.portal.call) as api:
                        win.sync()
                        wait(lambda: not win.polling)
                        api.assert_any_call("renew-launcher", {})
                    self.assertEqual(next(iter(win.portal.cookies)).value, token)
                    self.assertGreater(win.portal.renew_after, time.time() + 850)
                    self.assertTrue(shortcut.is_symlink())
                    win.portal.cookies.clear()
                    win.sync()
                    wait(lambda: not win.polling)
                    self.assertNotEqual(next(iter(win.portal.cookies)).value, token)
                    self.assertFalse(win.profile["can_register"])
                    owner.call("revoke-launcher", dict(id=win.portal.saved["id"]))
                    win.sync()
                    wait(lambda: win.portal is None)
                    self.assertTrue(win.running())
                    self.assertFalse(shortcut.is_symlink())
                    self.assertEqual(win.stack.currentIndex(), win.pages["Login"])
                    self.assertTrue(win.login.isEnabled())
                    win.password.setText(USER["password"])
                    win.login.click()
                    wait(lambda: win.portal)
                    self.assertTrue(win.running())
                    with patch("allmachine.linux.choose", return_value=True):
                        win.sign_out()
                        wait(lambda: win.portal is None)
                    self.assertFalse(shortcut.is_symlink())
            finally:
                win.stop_event.set()
                if win.worker:
                    win.worker.join(10)
                win.closing = True
                win.close()
                server.should_exit = True
                thread.join(10)
                sock.close()
