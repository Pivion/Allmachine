"""The client's menu in a terminal: what it offers, and that each step does what the command does."""

import curses
import io
import json
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from allmachine import client, console_menu, headless

URL = "https://work.example.org"
LOCATIONS = [
    dict(name="Projects", share="a" * 64, kind="nfs", available=True),
    dict(name="Media", share="b" * 64, kind="nfs", available=False),
]


class Screen:
    """Takes keys from a script. A name in it moves to that row and chooses it."""

    def __init__(self, script, size=(40, 120)):
        self.script, self.size, self.typed, self.lines, self.seen = list(script), size, "", {}, []

    def getmaxyx(self):
        return self.size

    def erase(self):
        self.lines = {}

    def addnstr(self, y, x, text, count, style=0):
        assert 0 <= y < self.size[0] and x + min(len(text), count) < self.size[1]
        self.lines[y] = (self.lines.get(y, "").ljust(x) + text[:count])[: self.size[1]]

    def keypad(self, on):
        pass

    clear = refresh = lambda self: None

    def text(self):
        return "\n".join(self.lines[y] for y in sorted(self.lines))

    def getch(self):
        self.seen.append(self.text())
        if not self.script:
            return 27
        step = self.script[0]
        if isinstance(step, int):
            return self.script.pop(0)
        marked = next((line[3:] for line in self.lines.values() if line.startswith("  > ")), None)
        self.moves = getattr(self, "moves", 0) + 1
        assert self.moves < 200, f"No row {step!r}\n{self.text()}"
        if marked and marked.strip().startswith(step):
            self.script.pop(0)
            self.moves = 0
            return 10
        return curses.KEY_DOWN

    def get_wch(self):
        """Answers are written as (text,). They replace what the field offers."""
        if not self.typed:
            step = self.script.pop(0)
            assert isinstance(step, tuple), f"Asked for text, but next is {step!r}\n{self.text()}"
            self.typed = "\x15" + step[0] + "\n" if step[0] is not None else "\n"
        key, self.typed = self.typed[0], self.typed[1:]
        return key


class MenuTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.config = self.root / "config"
        self.config.mkdir()
        self.signed_in = True
        test = self

        class Portal:
            def __init__(self, url, cert=None):
                self.url, self.saved = client.address(url), None

            def restore(self, config, record):
                return dict(me=dict(name="owner"), locations=LOCATIONS, can_publish=True, desktop_mounts=True)

            def sign_in(self, user, password):
                return dict(me=dict(name=user), can_register=True, locations=[])

            def logout(self):
                pass

            def call(self, action, body=None):
                test.assertEqual(action, "machine")
                return dict(id=body["id"], key="k" * 48)

        for target, name, value in (
            (headless, "CONFIG", self.config),
            (headless, "KEY", self.config / "machine.json"),
            (headless, "UNIT", self.root / "allmachine.service"),
            (headless, "install_tools", lambda **kind: None),
            (headless, "credentials", lambda machine: dict(user="owner", secret="s" * 64) if self.signed_in else None),
            (client, "Portal", Portal),
            *((curses, name, lambda *a: None) for name in ("curs_set", "def_prog_mode", "endwin", "reset_prog_mode")),
        ):
            self.enterContext(patch.object(target, name, value))
        with redirect_stdout(io.StringIO()):
            headless.register(URL, "Build box", "build-box", "t" * 48)

    def walk(self, *script, answers=(), size=(40, 120)):
        """Go through the menu. Answers are what is typed in the plain terminal."""
        waiting, asked = list(answers), []

        def answer(question=""):
            asked.append(question)
            return "" if question.startswith("\nPress Enter") else waiting.pop(0)

        self.screen = Screen(script, size)
        with redirect_stdout(io.StringIO()) as out, patch("builtins.input", answer), patch(
            "getpass.getpass", return_value="secret"
        ), patch("sys.stdin", types.SimpleNamespace(isatty=lambda: True)):
            console_menu.Menu(self.screen, headless.Local()).show(console_menu.home)
        self.assertEqual((self.screen.script, waiting), ([], []), self.screen.text())
        self.asked = asked
        return out.getvalue()

    def saved(self, name):
        return json.loads((self.config / name).read_text())

    def test_every_setting_has_its_row(self):
        for graphical in (False, True):
            chosen = next(
                a for a in headless.parser(graphical=graphical)._subparsers._group_actions[0].choices["set"]._actions if a.dest == "setting"
            ).choices
            self.assertLessEqual(set(chosen), {key for key, *_ in console_menu.OPTIONS})
        self.walk()
        shown = self.screen.seen[0]
        for key, name, _ in console_menu.OPTIONS:
            self.assertEqual(name in shown.split("More")[0], key in headless.current(headless.key()), key)
        self.assertNotIn("Preferences", shown)
        for page in ("Shared folders", "Tunnel ports", "Sign-in", "Registration", "Tools", "Updates", "Run and stop"):
            self.assertIn(page, shown)

    def test_services_wait_for_save_and_for_a_yes(self):
        before = self.saved("machine.json")
        self.walk("Allow agent commands", "Command time limit", ("600",), 27, 27)
        self.assertIn("Not saved yet", self.screen.seen[-1])
        self.assertEqual(self.saved("machine.json"), before)
        self.walk("Allow agent commands", ord("s"), answers=["no"])
        self.assertEqual(self.saved("machine.json"), before)
        self.walk("Allow agent commands", "Command time limit", ("600",), "Port tunnels", "Save changes", answers=["yes"])
        settings = self.saved("machine.json")["managed"]["settings"]
        self.assertEqual((settings["commands"], settings["timeout"], settings["metrics"]), (True, 600, True))
        self.assertTrue(self.saved("tunnels.json")["enabled"])
        # What the dashboard changed meanwhile stays: only what was chosen here is written.
        machine = headless.key()
        with patch.object(headless, "current", side_effect=[headless.current(machine), dict(headless.current(machine), metrics=False)] + [headless.current(machine)] * 3):
            self.walk("Command time limit", ("0",), ord("s"))
        self.assertEqual({k: self.saved("machine.json")["managed"]["settings"][k] for k in ("timeout", "metrics")}, dict(timeout=0, metrics=False))
        self.walk("Command time limit", ("90000",))
        self.assertTrue(any("from 0 to 86400" in seen for seen in self.screen.seen))

    def test_folders_are_connected_shared_and_approved(self):
        data = self.root / "Data"
        (data / "photos").mkdir(parents=True)
        self.walk(
            "Shared folders", "Projects",
            "Share a folder", (str(data / "photos"),), ("yes",),
            "Approve a parent", (str(data),), ("",),
            answers=["yes", "yes"],
        )  # fmt: skip
        prefs = self.saved("folders.json")
        self.assertEqual(prefs["mounts"], {"a" * 64: "Projects"})
        self.assertIs(prefs["publications"][str(data / "photos")]["publication"]["desktop"], True)
        (parent,) = self.saved("approved-parents.json")["roots"].values()
        self.assertEqual((parent["path"], parent["desktop"]), (str(data), False))
        self.assertIn("offline", self.screen.seen[-2])
        # Without a yes nothing is shared, and nothing is taken back.
        (data / "music").mkdir()
        self.walk("Shared folders", "Share a folder", (str(data / "music"),), ("",), answers=["no"])
        self.assertEqual(list(self.saved("folders.json")["publications"]), [str(data / "photos")])
        local = headless.Local()
        local.unshare(str(data / "photos"))
        local.withdraw(next(iter(self.saved("approved-parents.json")["roots"])))
        self.walk("Shared folders", "Projects")
        self.assertEqual((self.saved("folders.json")["mounts"], self.saved("folders.json")["publications"]), ({}, {}))
        self.assertEqual(self.saved("approved-parents.json")["roots"], {})
        self.signed_in = False
        self.walk("Shared folders")
        self.assertIn("Sign in first", self.screen.seen[-2])

    def test_ports_are_published_changed_and_used(self):
        client.private_json(self.config / "tunnel-state.json", dict(catalog=[dict(machine="box", public=5432, proto="tcp", name="db\x1b[2J")], uses=[]))
        self.walk("Tunnel ports", "Publish a port", ("8080",), ("18080",), ("tcp",), ("web",), "box 5432", ("15432",))
        now = self.saved("tunnels.json")
        self.assertEqual(now["publish"], [dict(port=8080, public=18080, proto="tcp", name="web")])
        self.assertEqual(now["use"], [dict(machine="box", public=5432, proto="tcp", local=15432)])
        self.assertNotIn("\x1b", "".join(self.screen.seen))
        self.walk("Tunnel ports", "18080", ("c",), ("8081",), ("18080",), ("site",), "box 5432")
        now = self.saved("tunnels.json")
        self.assertEqual((now["publish"], now["use"]), ([dict(port=8081, public=18080, proto="tcp", name="site")], []))
        self.walk("Tunnel ports", "Publish a port", ("1",), ("18080",), ("tcp",), ("",))
        self.assertTrue(any("used twice" in seen for seen in self.screen.seen))
        self.walk("Tunnel ports", "18080", ("r",))
        self.assertEqual(self.saved("tunnels.json")["publish"], [])

    def test_a_computer_is_forgotten_and_registered_again(self):
        self.walk("Registration", "Forget", answers=["other"])
        self.assertTrue(headless.KEY.exists())
        self.signed_in = False
        self.walk(
            "Registration", "Forget",
            "Register this", (URL,), ("Box two",), ("box2",), ("",),
            answers=["build-box", "owner"],
        )  # fmt: skip
        machine = self.saved("machine.json")
        self.assertEqual((machine["name"], machine["machine"], machine["server"]), ("Box two", "box2", URL))
        self.assertFalse(machine["managed"]["settings"]["commands"])

    def test_it_fits_any_terminal_and_survives_a_failing_page(self):
        for size in ((5, 20), (10, 36), (24, 80), (200, 300)):
            self.walk("Tools", size=size) if size[0] > 9 else self.walk(size=size)
        with patch.object(headless.Local, "folders", side_effect=PermissionError("Session expired.")):
            self.walk("Shared folders", "Try again")
        self.assertIn("Session expired.", self.screen.seen[-2])

    def test_a_program_step_that_replaces_the_client_closes_the_menu(self):
        with patch.object(headless, "upgrade", return_value=True) as upgrade:
            self.assertIn("closes now", self.walk("Updates", "Update"))
        self.assertEqual(upgrade.call_args.args[1], False)
        with patch.object(headless, "upgrade", return_value=False):
            self.walk("Updates", "Look for", 27, "Tools")


if __name__ == "__main__":
    unittest.main()
