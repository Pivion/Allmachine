"""The bundled Windows runtime's entry program, and the installer's use of it.

The entry program stands where python.exe would: it is plain Python and is
tried here with this interpreter. The built bundle itself is checked by the
workflow that builds it, on Windows.
"""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from allmachine import download

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "deploy/windows/runtime/entry.py"


def run(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(ENTRY), *args], capture_output=True, text=True, cwd=cwd, timeout=60
    )


class Entry(unittest.TestCase):
    def test_runs_a_script_with_its_arguments_and_its_folder_first(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "beside.py").write_text("WORD = 'beside'\n")
            script = Path(folder, "main.py")
            script.write_text(
                "import sys, beside\n"
                "print(__name__, beside.WORD, sys.argv[1:], sys.argv[0] == __file__)\n"
            )
            for switches in ((), ("-I",), ("-I", "-u")):
                done = run(*switches, str(script), "one", "-c")
                self.assertEqual(done.stdout.strip(), "__main__ beside ['one', '-c'] True", done.stderr)

    def test_runs_code_and_modules_from_the_folder_it_was_started_in(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "pack").mkdir()
            Path(folder, "pack/__init__.py").write_text("WORD = 'here'\n")
            Path(folder, "pack/__main__.py").write_text("import sys\nprint('module', sys.argv[1:])\n")
            done = run("-c", "import sys, pack; print(pack.WORD, sys.argv)", "x", cwd=folder)
            self.assertEqual(done.stdout.strip(), "here ['-c', 'x']", done.stderr)
            done = run("-m", "pack", "y", cwd=folder)
            self.assertEqual(done.stdout.strip(), "module ['y']", done.stderr)

    def test_passes_on_how_the_program_ended(self):
        self.assertEqual(run("-c", "raise SystemExit(3)").returncode, 3)
        self.assertNotEqual(run().returncode, 0)

    def test_the_build_checks_what_the_client_needs(self):
        spec = importlib.util.spec_from_file_location("check", ROOT / "deploy/windows/runtime/check.py")
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        wanted = check.wanted()
        for name in ("tomllib", "concurrent.futures", "PySide6.QtGui", "websockets.sync.client", "terminado"):
            self.assertIn(name, wanted)
        self.assertNotIn("fcntl", wanted)
        workflow = (ROOT / ".github/workflows/windows-runtime.yml").read_text()
        self.assertIn("runtime/check.py", workflow)
        # Every file that a Windows PC can get is read.
        from allmachine import updates

        self.assertLessEqual({Path(name).stem for name in updates.MODULES}, set(check.FILES))

    def test_the_client_is_never_built_into_the_bundle(self):
        spec = (ROOT / "deploy/windows/runtime/allmachine.spec").read_text()
        self.assertIn('not item[0].startswith("allmachine")', spec)


class Installer(unittest.TestCase):
    RUNTIME = dict(url="https://example.test/releases/runtime-1.zip", sha256="ab" * 32)

    def test_without_a_runtime_the_installer_sets_up_python(self):
        script = download.windows_install_script(b"zip")
        self.assertIn("$url = ''", script)
        self.assertIn("pip install", script)

    def test_a_runtime_is_fetched_by_its_sha_and_python_stays_the_fallback(self):
        script = download.windows_install_script(b"zip", None, self.RUNTIME)
        self.assertIn(f"$url = '{self.RUNTIME['url']}'", script)
        self.assertIn(f"$want = '{self.RUNTIME['sha256']}'", script)
        check, unpack = script.index("Get-FileHash $zip"), script.index("Expand-Archive -Path $zip")
        self.assertLess(check, unpack)
        # Paths reach PowerShell with their backslashes, not as Python escapes.
        self.assertIn("Join-Path $app 'venv\\Scripts'", script)
        self.assertIn("Join-Path $app 'venv\\runtime.txt'", script)
        self.assertNotIn("\r", script)
        self.assertIn("pip install", script)

    def test_only_an_https_address_and_a_whole_sha_are_accepted(self):
        for bad in (
            dict(self.RUNTIME, url="http://example.test/runtime.zip"),
            dict(self.RUNTIME, url="https://example.test/a'; calc; '"),
            dict(self.RUNTIME, sha256="ab"),
            dict(self.RUNTIME, sha256="AB" * 32),
        ):
            with self.assertRaises(ValueError, msg=bad):
                download.windows_install_script(b"zip", None, bad)

    def test_the_recorded_runtime_is_well_formed(self):
        if download.WINDOWS_RUNTIME is not None:
            download.windows_install_script(b"zip", None, download.WINDOWS_RUNTIME)
            self.assertTrue(download.WINDOWS_RUNTIME["url"].startswith("https://github.com/"))


if __name__ == "__main__":
    unittest.main()
