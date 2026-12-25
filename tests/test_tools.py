"""The allmachine command that running desktops take from the server."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from allmachine import tools
from deploy.container import command

ROOT = Path(__file__).resolve().parents[1]


class Published(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "workspace"
        self.folder.mkdir()
        self.root = Path(tmp.name) / "source"
        for name in tools.FILES:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        self.current = self.folder / "tools/current"

    def start(self, version="0.51.0"):
        return tools.start(version, self.folder, self.root)

    def change(self, text):
        (self.root / "deploy/container/nas.py").write_text(text)

    def test_a_server_publishes_its_own_once(self):
        old = os.umask(0o077)  # as the dashboard runs
        self.addCleanup(os.umask, old)
        self.assertTrue(self.start())
        self.assertFalse(self.start())
        for path in self.current.resolve().rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o755 if path.is_dir() else 0o644, path)
        self.assertEqual((self.folder / "tools").stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.current / "deploy/container/nas.py").read_bytes(), (ROOT / "deploy/container/nas.py").read_bytes())
        self.assertTrue(list((self.current / "allmachine/__pycache__").iterdir()))
        self.assertEqual(tools.read(self.folder)["version"], "0.51.0")

    def test_one_from_a_commit_outlives_a_restart_but_not_the_next_server(self):
        self.start()
        files = dict(tools.collect(self.root), **{"deploy/container/nas.py": b"print('commit')"})
        tools.publish(files, dict(commit="c" * 40), self.folder)
        self.assertFalse(self.start())
        self.assertEqual((self.current / "deploy/container/nas.py").read_text(), "print('commit')")
        self.assertEqual(tools.read(self.folder)["about"]["commit"], "c" * 40)
        # Also where the next version of the server has the same commands.
        self.assertTrue(self.start("0.51.5"))
        self.assertEqual((self.current / "deploy/container/nas.py").read_bytes(), (ROOT / "deploy/container/nas.py").read_bytes())
        tools.publish(files, dict(commit="c" * 40), self.folder)
        self.change("print('server')")
        self.assertTrue(self.start("0.52.0"))
        self.assertEqual((self.current / "deploy/container/nas.py").read_text(), "print('server')")
        self.assertIsNone(tools.read(self.folder)["about"])

    def test_going_back_to_the_servers_own(self):
        with self.assertRaises(ValueError):
            tools.back(self.folder)
        self.start()
        own = self.current.resolve()
        for n in range(8):
            tools.publish(dict(tools.collect(self.root), extra=str(n).encode()), {}, self.folder)
        self.assertNotEqual(self.current.resolve(), own)
        kept = [p for p in (self.folder / "tools").iterdir() if p.is_dir() and not p.is_symlink()]
        self.assertEqual(len(kept), tools.KEEP)
        tools.back(self.folder)
        self.assertEqual(self.current.resolve(), own)

    def test_a_version_that_cannot_be_written_changes_nothing(self):
        self.start()
        before = self.current.resolve()
        with patch.object(tools.compileall, "compile_dir", side_effect=OSError), self.assertRaises(OSError):
            tools.publish(dict(tools.collect(self.root), extra=b"x"), {}, self.folder)
        self.assertEqual(self.current.resolve(), before)
        self.assertEqual([p.name for p in (self.folder / "tools").iterdir() if p.name.startswith(".new")], [])
        (self.root / "allmachine/worker.py").unlink()
        with self.assertRaises(OSError):
            self.start()
        self.assertTrue((self.current / "allmachine/worker.py").is_file())

    def test_somebody_who_holds_the_lock_does_not_stop_it_for_ever(self):
        import fcntl

        self.start()
        with open(self.folder / "tools/.lock") as held, patch.object(tools, "WAIT", 0.3):
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.assertRaises(OSError):
                tools.publish(dict(tools.collect(self.root), extra=b"x"), {}, self.folder)

    def test_the_image_has_the_same_files_in_other_places(self):
        image = self.root.parent / "image"
        shutil.copytree(self.root / "allmachine", image / "allmachine")
        shutil.copytree(self.root / "deploy/container", image / "container")
        self.assertEqual(tools.collect(image), tools.collect(self.root))

    @unittest.skipIf(os.name == "nt", "The desktop's commands run on Linux")
    def test_every_published_command_works_with_nothing_else(self):
        self.start()
        # A home of its own: the command keeps the guide there up to date.
        home = self.root.parent / "home"
        home.mkdir()
        where = self.current / "deploy/container"
        for name in tools.COMMANDS:
            done = subprocess.run([sys.executable, "-I", str(where / f"{name}.py"), "--help"], cwd="/", capture_output=True, text=True, timeout=30, env=dict(HOME=str(home)))
            self.assertEqual(done.returncode, 0, name + done.stderr)
            self.assertIn("usage: allmachine", done.stdout, name)
        # This one needs the library too, and prints its own guide.
        done = subprocess.run([sys.executable, "-I", str(where / "agent.py"), "agents", "--help"], capture_output=True, text=True, timeout=30, env=dict(HOME=str(home)))
        self.assertIn("usage: allmachine agents", done.stdout, done.stderr)
        self.assertEqual(json.loads((self.folder / "tools/state.json").read_text())["current"], self.current.resolve().name)


class Guide(unittest.TestCase):
    def test_only_the_guide_the_desktop_put_there_is_renewed(self):
        spec = importlib.util.spec_from_file_location("agent_tool", ROOT / "deploy/container/agent.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for root, managed in ((".agents", True), (".claude", False)):
                folder = home / root / "skills/allmachine"
                folder.mkdir(parents=True)
                (folder / "SKILL.md").write_text("old")
                if managed:
                    (folder / ".allmachine-managed").touch()
            tool.refresh_guide(home)
            self.assertEqual((home / ".agents/skills/allmachine/SKILL.md").read_bytes(), tool.GUIDE.read_bytes())
            self.assertEqual((home / ".claude/skills/allmachine/SKILL.md").read_text(), "old")
            self.assertFalse((home / ".hermes").exists())


class Chosen(unittest.TestCase):
    def test_which_program_runs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(command, "PUBLISHED", Path(tmp)):
            (Path(tmp) / "agent.py").touch()
            (Path(tmp) / "vm.py").touch()
            for called, uid, environment, wanted in (
                ("/usr/local/bin/allmachine", 1000, {}, Path(tmp) / "agent.py"),
                ("/usr/local/bin/allmachine-vm", 1000, {}, Path(tmp) / "vm.py"),
                ("allmachine-nas", 1000, {}, command.OWN / "nas.py"),
                ("allmachine", 0, {}, command.OWN / "agent.py"),
                ("allmachine", 1000, dict(ALLMACHINE_BUILTIN="1"), command.OWN / "agent.py"),
            ):
                self.assertEqual(command.chosen(called, uid, environment), wanted, called)

    def test_the_image_installs_every_command_that_way(self):
        text = (ROOT / "Dockerfile").read_text()
        for name in tools.COMMANDS:
            self.assertRegex(text, r'for name in [^;]*' + ('""' if name == "agent" else f"-{name}[ ;]"))
            self.assertNotIn(f"container/{name}.py /usr/local/bin", text)
