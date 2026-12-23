"""The Windows installer that the dashboard puts together, and the temporary machine there."""

import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from allmachine import download, headless, windows_setup
from tests import test_integrations

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("windows_files", ROOT / "deploy/container/windows_files.py")
windows_files = importlib.util.module_from_spec(spec)
spec.loader.exec_module(windows_files)

SETUP, RUNTIME = b"MZ the setup program", b"PK the runtime" * 9


def sha(data):
    return hashlib.sha256(data).hexdigest()


RECORD = dict(
    runtime=dict(url="https://example.test/runtime.zip", sha256=sha(RUNTIME)),
    setup=dict(url="https://example.test/setup.exe", sha256=sha(SETUP)),
)


def files(case):
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    folder = Path(folder.name)
    (folder / "setup.exe").write_bytes(SETUP)
    (folder / "runtime.zip").write_bytes(RUNTIME)
    case.enterContext(patch.object(windows_setup, "FOLDER", folder))
    case.enterContext(patch.object(windows_setup, "published", lambda: RECORD))
    return folder


def parts(data):
    """Read it from its end, as Setup.cs does."""
    assert data[-8:] == b"ALLMSET1"
    size = int.from_bytes(data[-12:-8], "little")
    said, rest = json.loads(data[-12 - size : -12]), data[: -12 - size]
    client, rest = rest[-said["client_size"] :], rest[: -said["client_size"]]
    runtime, setup = rest[-said["runtime_size"] :], rest[: -said["runtime_size"]]
    assert (sha(runtime), sha(client)) == (said["runtime_sha256"], said["client_sha256"])
    return setup, runtime, client, said


class Joined(unittest.TestCase):
    def test_one_file_holds_all_and_says_whose_server_it_is_for(self):
        files(self)
        size, pieces = windows_setup.installer(b"PK client", "https://a.example")
        data = b"".join(pieces)
        self.assertEqual(len(data), size)
        setup, runtime, client, said = parts(data)
        self.assertEqual((setup, runtime, client), (SETUP, RUNTIME, b"PK client"))
        self.assertEqual((said["server"], said["version"]), ("https://a.example", download.VERSION))

    def test_it_is_offered_only_where_both_parts_are_there(self):
        folder = files(self)
        self.assertEqual(windows_setup.size(), len(SETUP) + len(RUNTIME))
        (folder / "runtime.zip").unlink()
        self.assertEqual(windows_setup.size(), 0)
        with patch.object(windows_setup, "published", lambda: dict(runtime=None, setup=None)):
            self.assertFalse(windows_setup.available())

    def test_the_record_is_well_formed(self):
        record = json.loads(windows_setup.RECORD.read_text())
        self.assertEqual(set(record), {"runtime", "setup"})
        self.assertEqual(record["runtime"] is None, record["setup"] is None)
        for one in filter(None, record.values()):
            self.assertTrue(one["url"].startswith("https://github.com/"))
            self.assertRegex(one["sha256"], "^[0-9a-f]{64}$")

    def test_the_setup_program_reads_what_is_written(self):
        source = (ROOT / "deploy/windows/setup/Setup.cs").read_text()
        self.assertIn(f'Mark = "{windows_setup.MARK.decode()}"', source)
        for name in ("server", "version", "runtime_size", "runtime_sha256", "client_size", "client_sha256"):
            self.assertIn(f'said["{name}"]', source)
        # The compiler of Windows knows C# 5 only.
        self.assertNotRegex(source, r'\$"|\?\.|nameof\(')


class Image(unittest.TestCase):
    def fetch(self, record, answers):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        target = Path(folder.name) / "windows"
        windows_files.fetch(record, target, lambda url, timeout: io.BytesIO(answers[url]))
        return {path.name: path.read_bytes() for path in target.iterdir()}

    def test_only_the_recorded_bytes_get_into_the_image(self):
        good = {RECORD["runtime"]["url"]: RUNTIME, RECORD["setup"]["url"]: SETUP}
        self.assertEqual(self.fetch(RECORD, good), {"runtime.zip": RUNTIME, "setup.exe": SETUP})
        self.assertEqual(self.fetch(dict(runtime=None, setup=None), {}), {})
        with self.assertRaisesRegex(SystemExit, "not the published"):
            self.fetch(RECORD, dict(good, **{RECORD["setup"]["url"]: b"other"}))
        with self.assertRaisesRegex(SystemExit, "HTTPS"):
            self.fetch(dict(RECORD, setup=dict(url="http://a.test/x", sha256=sha(SETUP))), good)


class Dashboard(test_integrations.IntegrationTests):
    def test_people_who_may_download_clients_get_the_exe(self):
        self.assertEqual(self.admin.get("/api/state").json()["windows_setup"], 0)
        self.assertEqual(self.admin.get("/api/windows-setup").status_code, 404)
        files(self)
        self.assertEqual(self.admin.get("/api/state").json()["windows_setup"], len(SETUP) + len(RUNTIME))
        self.assertEqual(self.browser.get("/api/windows-setup").status_code, 401)
        reply = self.admin.get("/api/windows-setup")
        self.assertIn("Allmachine-Setup.exe", reply.headers["content-disposition"])
        self.assertEqual(int(reply.headers["content-length"]), len(reply.content))
        _, _, client, said = parts(reply.content)
        self.assertEqual(said["server"], test_integrations.URL)
        site = json.loads(ZipFile(io.BytesIO(client)).read("Allmachine/site.json"))
        self.assertEqual(site["url"], test_integrations.URL)
        with patch("allmachine.sites.Sites.permits", return_value=False):
            self.assertEqual(self.admin.get("/api/windows-setup").status_code, 403)

    def test_a_temporary_windows_machine_is_a_temporary_machine(self):
        wanted = dict(self.temporary(), kind="temporary-windows")
        self.operator()
        self.post("install-link", wanted, 403, self.browser)
        self.post("install-link", dict(kind="temporary-windows"), 400)
        text = self.browser.get("/api/install", headers=self.download(wanted)).text
        self.assertIn("function Start-TemporaryMachine", text)
        for never in ("winget", "Start Menu", "CurrentVersion", "#!/bin/sh"):
            self.assertNotIn(never, text)
        payload = base64.b64decode(text.split("$payload = @'\n")[1].split("'@")[0])
        self.assertIn(f"-ne '{sha(payload)}'", text)
        self.assertLess(text.index("Incomplete Allmachine download"), text.index("WriteAllBytes"))
        self.assertIn("allmachine/headless.py", ZipFile(io.BytesIO(payload)).namelist())
        data = json.loads(base64.b64decode(re.search(r"setup\.json\", \[Convert\]::FromBase64String\('([^']+)'", text)[1]))
        self.assertEqual((data["kind"], data.pop("server")), ("temporary", test_integrations.URL))
        before = time.time()
        made = self.post("device-enroll", dict(code=data.pop("code"), setup=data), who=self.browser)
        self.assertTrue(made["id"].startswith("temp-"))
        self.assertAlmostEqual(made["expires"], before + 7200, delta=30)

    def test_its_runtime_is_checked_before_it_is_unpacked(self):
        config = dict(settings=dict(desktop=False))
        text = download.windows_temporary_script(b"zip", config, RECORD["runtime"])
        self.assertIn(f"$url = '{RECORD['runtime']['url']}'", text)
        self.assertLess(text.index(RECORD["runtime"]["sha256"]), text.index("Expand-Archive"))
        self.assertNotIn("PySide6", text)
        self.assertIn("PySide6", download.windows_temporary_script(b"zip", dict(settings=dict(desktop=True))))
        with self.assertRaises(ValueError):
            download.windows_temporary_script(b"zip", config, dict(url="https://a.test/'; x", sha256="0" * 64))


for name in dir(test_integrations.IntegrationTests):
    if name.startswith("test_"):
        # Only its set-up is wanted here, not its tests again.
        setattr(Dashboard, name, None)


class Session(unittest.TestCase):
    def test_what_is_missing_on_windows_is_left_out_and_nothing_is_fetched(self):
        with (
            patch.object(headless, "WINDOWS", True),
            patch.object(headless.client, "terminal_requirements", lambda: ["terminado"]),
            patch.object(headless.client, "screen_requirements", lambda: []),
            patch.object(headless.subprocess, "run") as run,
        ):
            left = headless.temporary_tools(dict(terminal=True, desktop=True), "https://a.example")
        self.assertEqual(list(left), ["terminal"])
        run.assert_not_called()

    def test_a_session_that_cannot_begin_does_not_stay_registered(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(headless, "WINDOWS", True),
            patch.object(headless, "windows_session", side_effect=OSError("no")),
            patch.object(headless.client, "console", lambda: (io.StringIO(), io.StringIO("yes\n"))),
            patch.object(headless.client, "Portal") as portal,
            patch.object(headless.client, "STATE", None),
            patch.object(headless, "administrator", return_value=False),
            patch("builtins.print"),
        ):
            here = os.getcwd()
            os.chdir(folder)
            try:
                profile = Path(folder) / "setup.json"
                settings = dict(headless.DEFAULTS, commands=True)
                profile.write_text(json.dumps(dict(
                    server="https://a.example", code="c", kind="temporary", id="temp-1", name="A", hours=1, settings=settings,
                )))  # fmt: skip
                portal.return_value.call.return_value = dict(id="temp-1", url="https://a.example", key="k" * 48, expires=time.time() + 60)
                with self.assertRaises(OSError):
                    headless.temporary(profile)
            finally:
                os.chdir(here)
        self.assertEqual(portal.return_value.call.call_args.args[1]["op"], "end")

    @unittest.skipUnless(os.name == "nt", "needs Windows")
    def test_windows_accepts_how_a_session_is_set_up(self):
        import subprocess
        import sys

        code = "from allmachine import headless\nwith headless.windows_session(lambda: None): print('inside')"
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "inside"), done.stderr)


if __name__ == "__main__":
    unittest.main()
