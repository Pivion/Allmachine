"""The parts of the client that differ on Windows, checked from Linux where possible."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from allmachine import worker


class PortableWorker(unittest.TestCase):
    def test_a_command_gets_only_the_systems_own_variables(self):
        given = dict(PATH="/bin", HOME="/home/a", SECRET_TOKEN="x", DISPLAY=":1", SystemRoot="C:\\Windows")
        with patch.object(worker, "WINDOWS", False):
            self.assertEqual(set(worker.command_environment(given)), {"PATH", "HOME", "DISPLAY"})
        with patch.object(worker, "WINDOWS", True):
            kept = worker.command_environment(
                dict(Path="C:\\bin", SystemRoot="C:\\Windows", SECRET_TOKEN="x", UserProfile="C:\\Users\\a", HOME="/x")
            )
        # Windows spells its variables in mixed case; the name decides, not the case.
        self.assertEqual(set(kept), {"Path", "SystemRoot", "UserProfile"})

    def test_windows_starts_scripts_through_the_command_interpreter(self):
        with patch.object(worker, "WINDOWS", False):
            self.assertEqual(worker.command_line(["npm", "test"]), ["npm", "test"])
        found = {"npm": "C:\\node\\npm.CMD", "python": "C:\\Python\\python.exe"}
        with patch.object(worker, "WINDOWS", True), patch.dict("os.environ", {"COMSPEC": "C:\\Windows\\cmd.exe"}):
            self.assertEqual(
                worker.command_line(["npm", "test", "a b"], found.get),
                'C:\\Windows\\cmd.exe /d /s /c ""C:\\node\\npm.CMD" test "a b""',
            )
            self.assertEqual(
                worker.command_line(["python", "-V"], found.get), ["C:\\Python\\python.exe", "-V"]
            )
            # Something that is not found is left for Windows to report.
            self.assertEqual(worker.command_line(["nothere"], found.get), ["nothere"])

    def test_the_command_interpreter_keeps_every_word_together(self):
        # With /s it takes away the first and the last quote and leaves the rest alone.
        program = "C:\\Users\\John R&D\\npm\\claude.cmd"
        with patch.object(worker, "WINDOWS", True), patch.dict("os.environ", {"COMSPEC": "C:\\My Windows\\cmd.exe"}):
            for args, rest in (
                ([], ""), (["-p"], " -p"), (["--tools", "", "-p"], ' --tools "" -p'), (["a b"], ' "a b"'),
                (["", "a b", 'x="y"'], ' "" "a b" x=\\"y\\"'),
            ):  # fmt: skip
                line = worker.command_line(["claude", *args], {"claude": program}.get)
                self.assertEqual(line, f'"C:\\My Windows\\cmd.exe" /d /s /c ""{program}"{rest}"')
            # A program is started as it is, with a list that Python puts into quotes.
            self.assertEqual(
                worker.command_line(["claude", "", "a b"], {"claude": "C:\\My\\claude.exe"}.get), ["C:\\My\\claude.exe", "", "a b"]
            )

    def test_windows_own_programs_are_named_in_full(self):
        # Windows looks for a bare name in the current directory first.
        from allmachine import client, terminal_host

        with tempfile.TemporaryDirectory() as folder:
            system = Path(folder).resolve() / "System32"
            names = ("taskkill.exe",), ("cmd.exe",), ("WindowsPowerShell", "v1.0", "powershell.exe"), ("tasklist.exe",)
            for name in names:
                system.joinpath(*name).parent.mkdir(parents=True, exist_ok=True)
                system.joinpath(*name).touch()
            taskkill, cmd, powershell, tasklist = (str(system.joinpath(*name)) for name in names)
            run = patch.object(worker.subprocess, "run")
            flag = patch.object(worker.subprocess, "CREATE_NO_WINDOW", 0, create=True)
            environment = patch.dict("os.environ", {"SYSTEMROOT": str(system.parent)})
            with patch.object(worker, "WINDOWS", True), flag, environment, run as started:
                os.environ.pop("COMSPEC", None)
                worker.stop_tree(Mock(pid=7), force=True)
                self.assertEqual(started.call_args.args[0][:3], [taskkill, "/PID", "7"])
                url = "https://system-programs.example.com"
                with patch.object(worker, "primed", set()):
                    worker.prime_certificates(url, OSError("CERTIFICATE_VERIFY_FAILED"))
                self.assertEqual(started.call_args.args[0][0], powershell)
                line = worker.command_line(["npm"], {"npm": "C:\\npm.cmd"}.get)
                self.assertEqual(line, subprocess.list2cmdline([cmd]) + ' /d /s /c ""C:\\npm.cmd""')
                with patch.object(client, "WINDOWS", True):
                    started.return_value.stdout = '"python.exe","7"'
                    (Path(folder) / "launcher.lock").write_text("7")
                    self.assertTrue(client.launcher_running(Path(folder), None))
                self.assertEqual(started.call_args.args[0][0], tasklist)
                with patch.object(terminal_host, "WINDOWS", True):
                    self.assertEqual(terminal_host.shell(), [powershell, "-NoLogo"])
                    self.assertEqual(terminal_host.system_program("taskkill.exe"), taskkill)
                # What is not there, or not said where, is left for Windows to look for.
                self.assertEqual(worker.system_program("nothere.exe"), "nothere.exe")
                for root in ("", "."):
                    os.environ["SYSTEMROOT"] = root
                    self.assertEqual(worker.system_program("cmd.exe"), "cmd.exe")

    @unittest.skipUnless(worker.WINDOWS, "the real command interpreter")
    def test_a_script_gets_its_words_wherever_it_lies(self):
        with tempfile.TemporaryDirectory(prefix="a b & c ") as folder:
            script = Path(folder) / "show.cmd"
            show = "import sys; print(sys.argv[1:])"
            script.write_text(f'@"{sys.executable}" -c "{show}" %*\n')
            for args in ([], ["-p"], ["--tools", "", "-p"], ["a b"], ["a b", "", "c d"]):
                proc = worker.start([str(script), *args], None)
                out, _ = proc.communicate(timeout=20)
                self.assertEqual(out.decode().strip(), str(args))

    def test_a_windows_client_says_so(self):
        with patch.object(worker, "WINDOWS", True):
            self.assertEqual(worker.session_type(), "windows")
        with patch.object(worker, "WINDOWS", False):
            self.assertIn(worker.session_type(), ("wayland", "x11", "headless"))

    def test_a_command_and_what_it_started_are_stopped_together(self):
        proc = worker.start(
            [sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print('up', flush=True); time.sleep(60)"],
            None,
        )
        self.assertEqual(proc.stdout.readline().strip(), b"up")
        worker.stop_tree(proc, force=True)
        self.assertNotEqual(proc.wait(10), 0)
        if not worker.WINDOWS:
            # Nothing of its process group is left behind.
            left = subprocess.run(["pgrep", "-g", str(proc.pid)], capture_output=True).stdout
            self.assertEqual(left, b"")
        proc.stdout.close()

    def test_windows_is_asked_once_to_fetch_a_missing_root_certificate(self):
        failed = OSError("[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate")
        url = "https://work.example.org"
        worker.primed.clear()
        # Never on Linux, and never for anything but a failed verification.
        with patch.object(worker, "WINDOWS", False):
            self.assertFalse(worker.prime_certificates(url, failed))
        with patch.object(worker, "WINDOWS", True), patch.object(worker.subprocess, "run") as run, patch.object(
            worker.subprocess, "CREATE_NO_WINDOW", 0, create=True
        ):
            self.assertFalse(worker.prime_certificates(url, OSError("timed out")))
            self.assertFalse(worker.prime_certificates("http://127.0.0.1:8790", failed))
            self.assertTrue(worker.prime_certificates(url, failed))
            # The address is handed over in the environment, never as command text.
            command = run.call_args.args[0]
            self.assertFalse(any(url in part for part in command))
            self.assertEqual(run.call_args.kwargs["env"]["ALLMACHINE_PRIME"], url)
            self.assertFalse(worker.prime_certificates(url, failed))
            self.assertEqual(run.call_count, 1)
        worker.primed.clear()

    def test_usage_figures_are_whole_percentages(self):
        meter = worker.Resources()
        first = meter.read()
        self.assertTrue(0 <= first["memory"] <= 100 and 0 <= first["disk"] <= 100)
        meter.last = 0
        second = meter.read()
        if "cpu" in second:
            self.assertTrue(0 <= second["cpu"] <= 100)

    def test_a_job_runs_and_reports_its_exit_code(self):
        output, codes = deque(maxlen=32), []
        config = dict(work_session="s" * 48, timeout=20)
        job = dict(work_session="s" * 48, project="", argv=[sys.executable, "-c", "print('hello'); raise SystemExit(3)"])
        self.assertFalse(worker.run_job(config, job, output, exit_codes=codes))
        self.assertEqual(codes, [3])
        self.assertIn(b"hello", b"".join(output))


class PortableClient(unittest.TestCase):
    def test_settings_files_are_replaced_after_they_are_closed(self):
        import json
        import tempfile
        from pathlib import Path

        from allmachine import client

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sub" / "preferences.json"
            client.private_json(path, dict(a=1))
            client.private_json(path, dict(a=2))
            self.assertEqual(json.loads(path.read_text()), dict(a=2))
            self.assertEqual([p.name for p in path.parent.iterdir()], ["preferences.json"])

    def test_windows_starts_the_client_without_a_console(self):
        import tempfile
        from pathlib import Path

        from allmachine import client

        with tempfile.TemporaryDirectory() as folder:
            python = Path(folder) / "python.exe"
            python.touch()
            base = Path(folder) / "app"
            plain = client.windows_start_command(base, python)
            # At sign-in the client starts without its window.
            self.assertEqual(plain, f'"{python}" "{base / "run.py"}" --hidden')
            python.with_name("pythonw.exe").touch()
            self.assertIn("pythonw.exe", client.windows_start_command(base, python))

    def test_texts_name_the_system_the_client_runs_on(self):
        from allmachine import client, linux

        said = "any command as your Linux user"
        with patch.object(client, "WINDOWS", False):
            self.assertEqual(linux.wording(said), said)
        with patch.object(client, "WINDOWS", True):
            self.assertEqual(linux.wording(said), "any command as your Windows user")
            # The cloud desktops are Linux whatever this PC runs.
            kept = "Linux desktops that run on your server and open in the browser."
            self.assertEqual(linux.wording(kept), kept)
            self.assertIsNone(linux.wording(None))

    def test_the_terminal_host_finds_the_rest_of_the_client(self):
        # It is started as a file of its own, which knows of no package.
        from allmachine import client, download

        show = "import runpy, sys; print(runpy.run_path(sys.argv[1], run_name='helper')['system_program']('nothere.exe'))"
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "allmachine"
            package.mkdir()
            for name in download.MODULES:
                (package / name).write_bytes(download.launcher_source(name))
            alone = (Path(client.__file__).with_name("terminal_host.py")).read_text()
            (package / "terminal_host.py").write_text(alone)
            done = subprocess.run([sys.executable, "-I", "-c", show, str(package / "terminal_host.py")],
                                  cwd=folder, capture_output=True, text=True)  # fmt: skip
            self.assertEqual(done.stdout.strip(), "nothere.exe", done.stderr)

    @unittest.skipUnless(importlib.util.find_spec("websockets"), "the client's terminal needs websockets")
    def test_a_terminal_is_ended_with_windows_own_program(self):
        from allmachine import client

        with tempfile.TemporaryDirectory() as folder:
            taskkill = Path(folder).resolve() / "System32/taskkill.exe"
            taskkill.parent.mkdir()
            taskkill.touch()
            # No connection to the helper: what was started is ended all the same.
            with (
                patch.dict("os.environ", {"SYSTEMROOT": folder}),
                patch.object(client.socket, "socketpair", return_value=(MagicMock(), MagicMock())),
                patch.object(client.subprocess, "CREATE_NO_WINDOW", 0, create=True),
                patch.object(client.subprocess, "Popen", return_value=MagicMock(pid=7)),
                patch.object(client.subprocess, "run") as run,
                patch("websockets.sync.client.connect", side_effect=OSError("gone")),
                self.assertRaisesRegex(OSError, "gone"),
            ):
                client.TerminalShare.windows_session(Mock(), Mock(), "python")
            self.assertEqual(run.call_args.args[0][:3], [os.path.join(folder, "System32", "taskkill.exe"), "/PID", "7"])

    def test_settings_and_program_folders_follow_the_system(self):
        from pathlib import Path

        from allmachine import client

        with patch.object(client, "WINDOWS", False):
            self.assertEqual(client.config_dir(), Path.home() / ".config/allmachine")
            self.assertEqual(client.app_dir(), Path.home() / ".local/share/allmachine")
        roaming, local = str(Path("/tmp/r")), str(Path("/tmp/l"))
        with patch.object(client, "WINDOWS", True), patch.dict(
            "os.environ", {"APPDATA": roaming, "LOCALAPPDATA": local}
        ):
            self.assertEqual(client.config_dir(), Path(roaming) / "Allmachine")
            self.assertEqual(client.app_dir(), Path(local) / "Allmachine")
            self.assertEqual(client.data_dir(), Path(local) / "Allmachine")
            self.assertEqual(client.tools_dir(), Path(local) / "Allmachine" / "transport")

    def test_a_windowless_client_runs_helpers_with_the_plain_interpreter(self):
        import tempfile
        from pathlib import Path

        from allmachine import client

        with tempfile.TemporaryDirectory() as folder:
            windowed = Path(folder) / "pythonw.exe"
            windowed.touch()
            with patch.object(client, "WINDOWS", True), patch.object(client.sys, "executable", str(windowed)):
                # Without the plain one beside it there is nothing better to use.
                self.assertEqual(client.own_python(), windowed)
                windowed.with_name("python.exe").touch()
                self.assertEqual(client.own_python().name, "python.exe")
            with patch.object(client, "WINDOWS", False), patch.object(client.sys, "executable", str(windowed)):
                self.assertEqual(client.own_python(), windowed)

    def test_the_terminal_host_takes_its_socket_the_way_the_system_allows(self):
        import socket

        from allmachine import terminal_host

        with patch.object(terminal_host, "WINDOWS", True):
            self.assertEqual(Path(terminal_host.shell()[0]).name, "powershell.exe")
            shared = object()
            with patch.object(terminal_host.socket, "fromshare", create=True, return_value=shared) as take, patch.object(
                terminal_host.sys, "stdin"
            ) as stdin:
                stdin.buffer.read.return_value = b"handle"
                self.assertIs(terminal_host.inherited("share"), shared)
                take.assert_called_once_with(b"handle")
        if not terminal_host.WINDOWS:
            with patch.object(terminal_host, "WINDOWS", False):
                # On Linux only a local socket is served, never a network one.
                other = socket.socket(socket.AF_INET)
                try:
                    with self.assertRaises(ValueError):
                        terminal_host.inherited(str(other.detach()))
                except OSError:
                    pass
                self.assertTrue(terminal_host.shell()[0].startswith("/"))

    def test_folder_tools_on_windows_are_winfsp_and_sshfs_win(self):
        import tempfile
        from pathlib import Path

        from allmachine import client

        with tempfile.TemporaryDirectory() as folder, patch.object(client, "WINDOWS", True), patch.dict(
            "os.environ", {"PROGRAMFILES": folder}
        ), patch.object(client, "websocket_client", return_value=object()):
            self.assertEqual(client.requirements(), ["winfsp"])
            program = Path(folder) / "SSHFS-Win/bin/sshfs.exe"
            program.parent.mkdir(parents=True)
            program.touch()
            self.assertEqual(client.requirements(), [])
            self.assertEqual(client.sshfs_windows(), program)

    def test_a_connected_folder_on_windows_is_a_drive_and_needs_no_shortcut(self):
        from pathlib import Path

        from allmachine import client

        with patch.object(client, "WINDOWS", True):
            share = client.Share("https://work.example.org", "a" * 64, "me", title='Pro/jects: "x"')
            # The drive's name is kept to characters Explorer and sshfs accept.
            self.assertEqual(share.title, "Projects x")
            self.assertIsNone(share.target)
            self.assertFalse(share.alive())
            self.assertIsNone(client.mount_info(Path("Z:/")))
            links = client.MountLinks(Path("/nowhere"), Path("/home/none"))
            links.prepare()
            links.remove()
            self.assertEqual(links.add("Projects", dict(root="Z:/", mount="Z:/")), Path("Z:/"))
            self.assertEqual(client.Share("https://work.example.org", "a" * 64, "me").title, "Allmachine")

    def test_a_saved_sign_in_is_written_and_read_back(self):
        import tempfile
        from pathlib import Path

        from allmachine import client

        url = "https://work.example.org"
        record = dict(id="k1", secret="s" * 64, server=url, user="me")
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)
            self.assertIsNone(client.saved_login(config, url))
            client.private_json(client.login_path(config), record)
            # Read on the system this runs on, by whatever rules it has for a private file.
            self.assertEqual(client.saved_login(config, url, "me")["secret"], "s" * 64)
            self.assertIsNone(client.saved_login(config, "https://other.example.org"))
            self.assertIsNone(client.saved_login(config, url, "someone-else"))
            client.forget_saved(config, record)
            self.assertFalse(client.login_path(config).exists())

    def test_an_update_replaces_the_six_files_and_keeps_nothing_half_done(self):
        import hashlib
        import io
        import tempfile
        from pathlib import Path
        from zipfile import ZipFile

        from allmachine import updates

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "site.json").write_text("{}")
            (base / "allmachine").mkdir()
            for name in updates.MODULES:
                (base / "allmachine" / name).write_text("OLD = 1\n")
            packed = io.BytesIO()
            with ZipFile(packed, "w") as archive:
                for name in updates.MODULES:
                    archive.writestr(name, "NEW = 2\n")
            data = packed.getvalue()
            info = dict(version="999.0.0", sha256=hashlib.sha256(data).hexdigest())
            with patch.object(updates, "read", return_value=data):
                updates.install("https://work.example.org", info, base)
            self.assertEqual(sorted(p.name for p in (base / "allmachine").iterdir()), sorted(updates.MODULES))
            self.assertEqual((base / "allmachine" / "client.py").read_text(), "NEW = 2\n")
            self.assertEqual(sorted(p.name for p in base.iterdir()), ["allmachine", "site.json"])
            # A package that is not the announced one changes nothing.
            with patch.object(updates, "read", return_value=data + b"x"), self.assertRaises(ValueError):
                updates.install("https://work.example.org", info, base)
            self.assertEqual((base / "allmachine" / "client.py").read_text(), "NEW = 2\n")

    def test_the_windows_command_explains_itself_and_reports_a_stopped_client(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path

        from allmachine import linux

        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)
            for argv, code, text in (
                (["help"], 0, "Usage: allmachine COMMAND"),
                (["nonsense"], 2, "Usage: allmachine COMMAND"),
                (["status", "extra"], 2, "Usage"),
                (["status"], 1, "not running"),
                (["quit"], 1, "not running"),
            ):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(linux.windows_cli(argv, config, config), code, argv)
                self.assertIn(text, out.getvalue())
            self.assertIsNone(linux.windows_ask(config, "status"))
            # Asking for the window only leaves a note the client looks for.
            with contextlib.redirect_stdout(io.StringIO()):
                linux.windows_cli(["show"], config, config)
            self.assertTrue((config / "show-window").exists())

    def test_the_local_command_channel_needs_the_accounts_token(self):
        import json
        import socket
        import threading
        import types

        from allmachine import linux

        server = socket.socket(socket.AF_INET)
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        asked = []

        class Pending:
            def put(self, item):
                run, request = item
                asked.append(request)
                run(request)

        window = types.SimpleNamespace(
            closing=False, pending=Pending(), local_command=lambda request: dict(answer=request["op"])
        )
        threading.Thread(target=linux.listen_local, args=(window, server, "t" * 64), daemon=True).start()
        self.addCleanup(server.close)

        def ask(**message):
            with socket.create_connection(server.getsockname(), 5) as sock:
                sock.settimeout(5)
                sock.sendall(json.dumps(message).encode())
                sock.shutdown(socket.SHUT_WR)
                return sock.makefile("rb").read()

        self.assertEqual(ask(op="status"), b"")
        self.assertEqual(ask(op="status", token="wrong"), b"")
        # Any account of the computer reaches the port. None of this may end the listener.
        for odd in ("é" * 64, "\ud800", 5, None, ["t"]):
            self.assertEqual(ask(op="status", token=odd), b"")
        self.assertEqual(asked, [])
        self.assertEqual(json.loads(ask(op="status", token="t" * 64)), dict(answer="status"))
        # The token is taken out before the command reaches the client.
        self.assertEqual(asked, [dict(op="status")])

    def test_port_tunnel_ends_carry_tcp_and_udp_on_this_system(self):
        """Two tunnel ends joined directly, standing in for the server between them."""
        import socket
        import threading
        import time

        from allmachine import worker

        ends = {}

        def relay(source, target, shift):
            def send(frame):
                kind, sid, content = worker.tunnel_parse(frame)
                if kind == worker.TUNNEL_CONTROL:
                    return
                if kind == worker.TUNNEL_OPEN:
                    content = json.dumps(dict(proto=protos[json.loads(content)["tunnel"]], port=ports[json.loads(content)["tunnel"]])).encode()
                ends[target].feed(bytes([kind]) + (sid + shift).to_bytes(4, "big") + content)

            return send

        ends["listen"] = worker.TunnelEnd(relay("listen", "serve", 1), lambda proto, port: proto == "listen")
        ends["serve"] = worker.TunnelEnd(relay("serve", "listen", -1), lambda proto, port: port in ports.values())
        self.addCleanup(ends["listen"].close)
        self.addCleanup(ends["serve"].close)

        tcp = socket.create_server(("127.0.0.1", 0))
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        self.addCleanup(tcp.close)
        self.addCleanup(udp.close)

        def serve_tcp():
            conn, _ = tcp.accept()
            with conn:
                while data := conn.recv(65536):
                    conn.sendall(data)

        def serve_udp():
            try:
                while True:
                    data, peer = udp.recvfrom(65535)
                    udp.sendto(b"echo:" + data, peer)
            except OSError:
                pass

        threading.Thread(target=serve_tcp, daemon=True).start()
        threading.Thread(target=serve_udp, daemon=True).start()
        protos = dict(a="tcp", b="udp")
        ports = dict(a=tcp.getsockname()[1], b=udp.getsockname()[1])
        here_tcp = ends["listen"].listen("a", "tcp", 0)
        here_udp = ends["listen"].listen("b", "udp", 0)

        big = os.urandom(2 * 1024 * 1024 + 17)
        with socket.create_connection(("127.0.0.1", here_tcp), 5) as conn:
            conn.settimeout(20)
            threading.Thread(target=conn.sendall, args=(big,), daemon=True).start()
            got = bytearray()
            while len(got) < len(big):
                got += conn.recv(65536)
            self.assertEqual(bytes(got), big)
            conn.shutdown(socket.SHUT_WR)
            self.assertEqual(conn.recv(10), b"")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(5)
            for word in (b"one", b"two"):
                sock.sendto(word, ("127.0.0.1", here_udp))
                self.assertEqual(sock.recv(100), b"echo:" + word)
        # A port nothing answers on is reported, not left hanging.
        ports["c"], protos["c"] = 1, "tcp"
        here = ends["listen"].listen("c", "tcp", 0)
        with socket.create_connection(("127.0.0.1", here), 5) as conn:
            conn.settimeout(10)
            try:
                self.assertEqual(conn.recv(10), b"")
            except ConnectionError:
                pass
        until = time.monotonic() + 5
        def left():
            return [s for s in list(ends["serve"].streams.values()) if s.proto == "tcp"]

        while left() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertFalse(left())

    def test_there_is_no_keyring_on_windows(self):
        from allmachine import client

        with patch.object(client, "WINDOWS", True), patch.object(client.subprocess, "run") as run:
            self.assertIsNone(client.login_keyring("lookup", "https://work.example.org", "me"))
            run.assert_not_called()


class Picture:
    """A stand-in desktop: a picture that can change, and a record of input."""

    def __init__(self, width=64, height=96):
        self.width, self.height = width, height
        self.pixels = bytearray(bytes([10, 20, 30, 0]) * (width * height))
        self.events, self.looks, self.ended = [], 0, 0
        self.shape = None

    def size(self):
        return self.width, self.height

    def grab(self, own=False):
        self.looks += 1
        self.own = own
        return bytes(self.pixels)

    def step(self):
        """A picture unlike the ones just before it."""
        self.pixels[0] = (self.pixels[0] + 1) % 256

    def cursor(self):
        shape, self.shape = self.shape, None
        return shape

    def done(self):
        self.ended += 1

    def key(self, down, keysym):
        self.events.append(("key", down, keysym))

    def pointer(self, mask, x, y):
        self.events.append(("pointer", mask, x, y))


class ScreenProtocol(unittest.TestCase):
    """The viewer's side of the conversation, played by the test."""

    def setUp(self):
        import queue
        import threading
        import zlib

        from allmachine import client

        self.client = client
        self.screen = Picture()
        self.inbox, self.sent = queue.Queue(), bytearray()
        self.stop = threading.Event()
        self.zlib = zlib
        self.lock = threading.Lock()

        def receive(wait):
            try:
                return self.inbox.get(timeout=wait)
            except queue.Empty:
                return None

        def send(data):
            with self.lock:
                self.sent += data

        self.session = client.RfbSession(self.screen, receive, send, self.stop.is_set)
        self.error = []

        def run():
            try:
                self.session.run()
            except Exception as exc:
                self.error.append(exc)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.addCleanup(self.finish)

    def finish(self):
        self.stop.set()
        self.thread.join(5)

    def read(self, count, wait=5):
        import time

        end = time.monotonic() + wait
        while time.monotonic() < end:
            with self.lock:
                if len(self.sent) >= count:
                    data = bytes(self.sent[:count])
                    del self.sent[:count]
                    return data
            time.sleep(0.01)
        self.fail(f"The screen server sent {len(self.sent)} of {count} bytes. {self.error}")

    def connect(self, *more, red_first=True, tight=True):
        self.assertEqual(self.read(12), b"RFB 003.008\n")
        self.inbox.put(b"RFB 003.008\n")
        self.assertEqual(self.read(2), b"\x01\x01")  # One way in: no password.
        self.inbox.put(b"\x01")
        self.assertEqual(self.read(4), bytes(4))
        self.inbox.put(b"\x01")
        head = self.read(24)
        self.assertEqual((int.from_bytes(head[:2], "big"), int.from_bytes(head[2:4], "big")), (64, 96))
        self.assertEqual(self.read(int.from_bytes(head[20:24], "big")), b"Windows desktop")
        shifts = (0, 8, 16) if red_first else (16, 8, 0)
        self.inbox.put(bytes([0, 0, 0, 0, 32, 24, 0, 1, 0, 255, 0, 255, 0, 255, *shifts, 0, 0, 0]))
        wanted = ([7] if tight else []) + [0, -223, *more]
        self.inbox.put(
            bytes([2, 0]) + len(wanted).to_bytes(2, "big")
            + b"".join(w.to_bytes(4, "big", signed=True) for w in wanted)
        )  # fmt: skip

    def ask(self, incremental):
        self.inbox.put(bytes([3, incremental]) + bytes(4) + (64).to_bytes(2, "big") + (96).to_bytes(2, "big"))

    def rects(self):
        head = self.read(4)
        self.assertEqual(head[0], 0)
        found = []
        for _ in range(int.from_bytes(head[2:4], "big")):
            box = self.read(12)
            x, y, w, h = (int.from_bytes(box[i : i + 2], "big") for i in (0, 2, 4, 6))
            kind = int.from_bytes(box[8:12], "big", signed=True)
            data = b""
            if kind == 7:
                control, length = self.read(1)[0], 0
                for part in range(3):
                    byte = self.read(1)[0]
                    length |= (byte if part == 2 else byte & 127) << (7 * part)
                    if not byte & 128:
                        break
                data = self.read(length)
                self.assertIn(control, (0x01, 0x90))
                if control == 0x90:
                    kind = "jpeg"
                else:
                    data = self.zlib.decompressobj().decompress(data)
                    self.assertEqual(len(data), w * h * 3)
            elif kind == 0x574D5664:
                self.assertEqual(self.read(2), b"\x01\x00")
                data = self.read(w * h * 4)
            elif kind == 0:
                data = self.read(w * h * 4)
            found.append((x, y, w, h, kind, data))
        return found

    def test_the_whole_screen_then_only_what_changed(self):
        self.connect()
        self.ask(0)
        (x, y, w, h, kind, data), = self.rects()
        self.assertEqual((x, y, w, h, kind), (0, 0, 64, 96, 7))
        # This format is red, green, blue; the desktop gives blue first.
        self.assertEqual(data, bytes([30, 20, 10]) * (64 * 96))
        # Nothing changed: an incremental request waits and is not answered.
        self.ask(1)
        import time

        time.sleep(0.4)
        self.assertEqual(len(self.sent), 0)
        # One pixel in the second row of tiles changes.
        offset = (70 * 64 + 5) * 4
        self.screen.pixels[offset : offset + 4] = bytes([1, 2, 3, 0])
        (x, y, w, h, kind, data), = self.rects()
        self.assertEqual((x, y, w, h), (0, 64, 64, 32))
        self.assertEqual(data[(6 * 64 + 5) * 3 :][:3], bytes([3, 2, 1]))

    def test_keys_and_pointer_reach_the_desktop(self):
        self.connect()
        self.inbox.put(bytes([4, 1, 0, 0]) + (0xFF0D).to_bytes(4, "big"))
        self.inbox.put(bytes([5, 1]) + (300).to_bytes(2, "big") + (40).to_bytes(2, "big"))
        self.inbox.put(bytes([6, 0, 0, 0]) + (5).to_bytes(4, "big") + b"hello")
        self.inbox.put(bytes([4, 0, 0, 0]) + (0x61).to_bytes(4, "big"))
        import time

        end = time.monotonic() + 5
        while len(self.screen.events) < 3 and time.monotonic() < end:
            time.sleep(0.01)
        # Text copied in the viewer is skipped, not typed or stored.
        self.assertEqual(
            self.screen.events, [("key", True, 0xFF0D), ("pointer", 1, 300, 40), ("key", False, 0x61)]
        )

    def test_without_compression_and_blue_first_the_picture_goes_as_it_is(self):
        self.connect(red_first=False, tight=False)
        self.ask(0)
        (x, y, w, h, kind, data), = self.rects()
        self.assertEqual((kind, data[:4]), (0, bytes([10, 20, 30, 0])))

    def test_a_new_screen_size_is_announced_before_the_new_picture(self):
        self.connect()
        self.ask(0)
        self.rects()
        self.screen.width, self.screen.height = 32, 64
        self.screen.pixels = bytearray(bytes([9, 9, 9, 0]) * (32 * 64))
        self.ask(1)
        resize, picture = self.rects()
        self.assertEqual((resize[2], resize[3], resize[4]), (32, 64, -223))
        self.assertEqual((picture[2], picture[3], len(picture[5])), (32, 64, 32 * 64 * 3))

    def confirm(self):
        """Read the question that follows a picture and say that it was drawn."""
        asked = self.read(13)
        self.assertEqual((asked[0], asked[4], asked[8]), (248, 0x80, 4))
        self.inbox.put(b"\xf8" + bytes(6) + b"\x01\x04" + asked[9:])

    def move(self, x):
        self.inbox.put(bytes([5, 0]) + x.to_bytes(2, "big") + (9).to_bytes(2, "big"))

    def test_pictures_keep_coming_while_the_mouse_moves(self):
        import threading
        import time

        self.connect()
        self.ask(0)
        self.rects()
        stop, seen = threading.Event(), 0

        def mouse():
            while not stop.wait(0.01):
                self.move(5)

        thread = threading.Thread(target=mouse)
        thread.start()
        try:
            until = time.monotonic() + 1.5
            while time.monotonic() < until:
                self.screen.pixels[0] ^= 1
                self.ask(1)
                self.rects()
                seen += 1
        finally:
            stop.set()
            thread.join()
        self.assertGreater(seen, 15)

    def test_a_request_during_a_picture_is_not_lost(self):
        # The viewer asks for the next one the moment it has this one, while
        # the sending side is still returning from the call.
        self.connect()
        send = self.session.send

        def eager(data):
            send(data)
            if data[:2] == bytes(2):
                self.screen.pixels[0] ^= 1
                self.ask(1)
                import time

                time.sleep(0.05)

        self.session.send = eager
        self.ask(0)
        for _ in range(5):
            self.assertEqual(len(self.rects()), 1)

    def test_a_photo_goes_as_jpeg_and_text_stays_exact(self):
        try:
            from PySide6.QtGui import QImage
        except ImportError:
            self.skipTest("Qt is not installed")
        import random

        chance = random.Random(4)
        self.screen.pixels[64 * 64 * 4 :] = b"".join(
            bytes([x * 4, y * 7, chance.randrange(40), 0]) for y in range(32) for x in range(64)
        )
        self.connect()
        self.ask(0)
        flat, photo = self.rects()
        self.assertEqual((flat[1], flat[3], flat[4]), (0, 64, 7))
        self.assertEqual((photo[1], photo[3], photo[4]), (64, 32, "jpeg"))
        image = QImage.fromData(photo[5])
        colour = image.pixelColor(32, 16)
        self.assertEqual((image.width(), image.height()), (64, 32))
        self.assertLess(abs(colour.blue() - 128) + abs(colour.green() - 112), 40)
        self.assertLess(len(photo[5]), 64 * 32 * 3 // 3)

    def test_the_viewer_draws_the_pointer_where_it_can(self):
        self.screen.shape = (2, 1, 1, 0, bytes(range(8)))
        self.connect(0x574D5664)
        self.ask(0)
        pointer, picture = self.rects()
        self.assertEqual(pointer, (1, 0, 2, 1, 0x574D5664, bytes(range(8))))
        self.assertTrue(self.screen.own)
        # Only its shape changed: that alone is sent.
        self.screen.shape = (0, 0, 0, 0, b"")
        self.ask(1)
        self.assertEqual(self.rects(), [(0, 0, 0, 0, 0x574D5664, b"")])

    def test_pictures_come_without_asking_until_the_viewer_falls_behind(self):
        import time

        self.connect(-312, -313)
        self.assertEqual(self.read(1), b"\x96")
        self.inbox.put(b"\x96\x01" + bytes(8))
        self.ask(0)
        self.rects()
        self.confirm()
        for _ in range(4):
            self.screen.step()
            self.rects()
            self.confirm()
        # Nothing is confirmed any more: soon nothing more is sent.
        until = time.monotonic() + 1
        while time.monotonic() < until:
            self.screen.step()
            time.sleep(0.005)
        self.assertLessEqual(len(self.session.flying), 4)
        waiting = len(self.sent)
        self.screen.step()
        time.sleep(0.2)
        self.assertEqual(len(self.sent), waiting)
        for _ in range(len(self.session.flying)):
            self.rects()
            self.confirm()
        self.screen.step()
        self.assertTrue(self.rects())

    def test_a_slow_connection_gets_fewer_pictures_at_a_time(self):
        import time

        session = self.session
        for number, took in enumerate((0.01, 0.01, 0.01, 0.5, 0.5, 0.5), 1):
            session.flying.append((number, time.monotonic() - took))
            session.arrived(number)
            if number == 3:
                self.assertGreater(session.window, 2)
        self.assertEqual(session.window, 1)
        # Far away and steady is not slow.
        session.quickest = None
        for number in range(7, 40):
            session.flying.append((number, time.monotonic() - 0.3))
            session.arrived(number)
        self.assertEqual(session.window, 8)

    def test_a_screen_that_cannot_be_read_is_not_asked_without_pause(self):
        import time

        self.connect()
        self.screen.pixels = b""
        self.ask(0)
        time.sleep(1)
        self.assertLess(self.screen.looks, 15)
        self.screen.pixels = bytearray(64 * 96 * 4)
        self.assertEqual(len(self.rects()), 1)

    def test_the_session_ends_with_its_picture_thread(self):
        self.connect()
        self.ask(0)
        self.rects()
        self.finish()
        self.assertFalse(self.thread.is_alive())
        self.assertEqual((self.error, self.screen.ended), ([], 1))

    def test_a_connection_that_breaks_while_sending_ends_the_session(self):
        self.connect()

        def broken(data):
            raise OSError("gone")

        self.session.send = broken
        self.ask(0)
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(str(self.error[0]), "gone")

    def test_a_viewer_that_asks_for_something_else_is_let_go(self):
        self.connect()
        self.inbox.put(bytes([0, 0, 0, 0, 16, 16, 0, 1, 0, 31, 0, 63, 0, 31, 11, 5, 0, 0, 0, 0]))
        self.thread.join(5)
        self.assertEqual(len(self.error), 1)
        self.assertIn("picture format", str(self.error[0]))

    def test_changed_tiles_are_found_and_joined(self):
        width, height = 200, 130
        old = bytes(width * height * 4)
        new = bytearray(old)
        for x, y in ((0, 0), (70, 10), (199, 129)):
            new[(y * width + x) * 4] = 1
        found = self.client.rfb_changes(old, bytes(new), width, height)
        self.assertEqual(found, [(0, 0, 64, 64), (64, 0, 64, 64), (192, 128, 8, 2)])
        self.assertEqual(self.client.rfb_changes(old, old, width, height), [])
        tiles = self.client.rfb_changes(None, old, width, height)
        self.assertEqual(self.client.rfb_join([(*t, False) for t in tiles]), [(0, 0, 200, 130, False)])
        # Every pixel once, whatever the kinds, and no wider than the format allows.
        width, height = 5000, 300
        tiles = [
            (*t, (t[0] // 64 + t[1] // 64) % 5 == 0)
            for t in self.client.rfb_changes(None, bytes(width * height * 4), width, height)
        ]
        joined = self.client.rfb_join(tiles)
        self.assertEqual(sum(w * h for _, _, w, h, _ in joined), width * height)
        self.assertLess(len(joined), len(tiles))
        plain = self.client.rfb_join([(*t[:4], False) for t in tiles])
        self.assertEqual({(x, w) for x, _, w, _, _ in plain}, {(0, 2048), (2048, 2048), (4096, 904)})
        self.assertEqual({(y, h) for _, y, _, h, _ in plain}, {(0, 256), (256, 44)})

    def test_a_pointer_keeps_its_colours_and_its_transparency(self):
        # Blue, green, red: a red pixel, a clear one, a half-dark shadow, one that inverts.
        black = bytes([0, 0, 200, 0, 0, 0, 0, 0, 0, 0, 0, 0, 255, 255, 255, 0])
        white = bytes([0, 0, 200, 0, 255, 255, 255, 0, 127, 127, 127, 0, 0, 0, 0, 0])
        made = self.client.pointer_pixels(black, white, 4)
        self.assertEqual(made[:8], bytes([200, 0, 0, 255, 0, 0, 0, 0]))
        self.assertEqual(made[8:], bytes([0, 0, 0, 128, 0, 0, 0, 255]))
        # An inverting one gets a white edge.
        made = self.client.pointer_pixels(bytes([255] * 4 + [0] * 4), bytes([0] * 4 + [255] * 4), 2)
        self.assertEqual(made, bytes([0, 0, 0, 255, 255, 255, 255, 255]))

    def test_special_keys_map_to_windows_keys(self):
        keys = self.client.RFB_KEYS
        self.assertEqual((keys[0xFF0D], keys[0xFF1B], keys[0xFFBE], keys[0xFFC9]), (0x0D, 0x1B, 0x70, 0x7B))
        self.assertEqual((keys[0xFFE3], keys[0xFFE9], keys[0xFF51]), (0xA2, 0xA4, 0x25))
        self.assertTrue(self.client.RFB_MODIFIERS <= set(keys.values()))


class BlockedInput(unittest.TestCase):
    def notice(self, states, helper=False):
        from allmachine import client

        # Not what the computer that runs the tests has.
        ready = patch.object(client, "admin_input_ready", return_value=helper)
        ready.start()
        self.addCleanup(ready.stop)

        class Screen:
            shown = 0

            def blocked(self):
                state = states.pop(0) if len(states) > 1 else states[0]
                if isinstance(state, Exception):
                    raise state
                return state

            def show_desktop(self):
                self.shown += 1

        self.sent, self.screen = [], Screen()
        made = client.InputNotice(self.screen, self.sent.append, 0.01)
        self.addCleanup(made.close)
        return made

    def until(self, count):
        import time

        for _ in range(200):
            if len(self.sent) >= count:
                break
            time.sleep(0.01)
        return self.sent

    def test_each_change_is_told_once(self):
        notice = self.notice(["", "", "window", "window", "prompt", ""])
        notice.hear("notices")
        self.assertEqual(self.until(3), ["input-window", "input-prompt", "input-free"])
        thread = notice.thread
        notice.hear("notices")
        self.assertIs(notice.thread, thread)
        notice.close()
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(self.sent), 3)

    def test_the_helper_for_such_windows_is_told_too(self):
        notice = self.notice(["window", "prompt", ""], helper=True)
        notice.hear("notices")
        self.assertEqual(self.until(3), ["input-window-admin", "input-prompt", "input-free"])

    def test_an_older_dashboard_hears_nothing(self):
        import time

        notice = self.notice(["window"])
        notice.hear("something else")
        time.sleep(0.05)
        self.assertEqual((self.sent, self.screen.shown), ([], 0))
        notice.hear("show-desktop")
        self.assertEqual(self.screen.shown, 1)

    def test_an_error_ends_only_the_notices(self):
        notice = self.notice(["window", OSError("gone")])
        notice.hear("notices")
        notice.thread.join(3)
        self.assertFalse(notice.thread.is_alive())
        self.assertEqual(self.sent, ["input-window"])


@unittest.skipUnless(os.name == "nt", "needs a Windows desktop")
class RealScreen(unittest.TestCase):
    def test_what_windows_says_about_rights(self):
        from allmachine import client

        screen = client.WindowsScreen()
        own = screen.rights(os.getpid())
        self.assertIn(own, (0x2000, 0x2100, 0x3000, 0x4000))
        # The system's own processes have more, or may not be asked.
        self.assertGreater(screen.rights(4) or 0xFFFF, own)
        self.assertIsNone(screen.rights(0x7FFFFFF0))
        self.assertIn(screen.blocked(), ("", "window", "prompt"))

    def test_the_picture_and_the_pointer_of_this_desktop(self):
        from allmachine import client

        screen = client.WindowsScreen()
        try:
            width, height = screen.size()
            for own in (False, True, True):
                self.assertEqual(len(screen.grab(own)), width * height * 4)
            shape = screen.cursor()
            self.assertEqual(len(shape[4]), shape[0] * shape[1] * 4)
            self.assertIsNone(screen.cursor())
            x, y = screen.position()
            screen.asleep = True
            screen.pointer(0, 300, 200)
            self.assertEqual((screen.position(), screen.at), ((300, 200), (300, 200)))
            screen.pointer(0, x, y)
        finally:
            screen.done()
        self.assertIsNone(screen.canvas)


if __name__ == "__main__":
    unittest.main()
