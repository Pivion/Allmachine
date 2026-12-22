"""The parts of the client that differ on Windows, checked from Linux where possible."""

import subprocess
import sys
import unittest
from collections import deque
from unittest.mock import patch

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
                ["C:\\Windows\\cmd.exe", "/d", "/c", "C:\\node\\npm.CMD", "test", "a b"],
            )
            self.assertEqual(
                worker.command_line(["python", "-V"], found.get), ["C:\\Python\\python.exe", "-V"]
            )
            # Something that is not found is left for Windows to report.
            self.assertEqual(worker.command_line(["nothere"], found.get), ["nothere"])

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
            self.assertEqual(plain, f'"{python}" "{base / "run.py"}"')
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
            self.assertEqual(terminal_host.shell()[0], "powershell.exe")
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

    def test_there_is_no_keyring_on_windows(self):
        from allmachine import client

        with patch.object(client, "WINDOWS", True), patch.object(client.subprocess, "run") as run:
            self.assertIsNone(client.login_keyring("lookup", "https://work.example.org", "me"))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
