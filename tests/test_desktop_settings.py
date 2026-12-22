"""Which desktop settings apply at once and which recreate the desktop, and chat responders."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import HTTPException

from allmachine import control, graphics
from allmachine.accounts import Accounts
from allmachine.applications import NAMES
from allmachine.desktops import Desktops
from deploy.container.manager import Controller

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chat_responders", ROOT / "deploy/container/chat_responders.py")
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)

NODE = "/dev/dri/renderD128"
OPTIONS = dict(cores=2, memory=4, workspace=True, apps=[], software=False, control="off", node="", render=False, encode=False)
RESPONDER = dict(name="claude", run="claude -p", groups=["website"], allow=["machine:pc"], max_per_hour=10, enabled=True)


class Settings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.gpu = graphics.Graphics(base / "gpu", dict(node=NODE, render=True, encode=True), [NODE], lambda: None)
        self.calls, self.running, self.limits = [], {}, True

        def fake(request):
            if request["op"] == "list":
                return dict(self.running)
            if request["op"] == "abilities":
                return dict(update=False, deploy=False, **({"limits": True} if self.limits else {}))
            self.calls.append(request["op"])
            if request["op"] != "limits":
                self.running[request["id"]] = dict(state="running", health="healthy", outdated=False)
            return {}

        Accounts(base / "state.sqlite", setup_token="example-token")
        self.d = Desktops(base / "state.sqlite", self.gpu, fake)
        # Whether jobs are running in the workspace is the job queue's matter.
        self.d.check_jobs = lambda: None
        self.key = self.d.change(dict(op="create", name="Work", access="admin", options=OPTIONS))["id"]
        self.calls.clear()

    def edit(self, **changes):
        body = dict(op="edit", id=self.key, name="Work", access="admin", options=dict(OPTIONS, **changes.pop("options", {})))
        self.d.change(dict(body, **changes))
        calls, self.calls[:] = list(self.calls), []
        return calls

    def test_name_access_and_the_control_level_need_nothing_from_the_manager(self):
        self.assertEqual(self.edit(name="Renamed", access="shared"), [])
        self.assertEqual(self.edit(options=dict(control="read")), [])
        self.assertEqual(self.d.items[self.key]["options"]["control"], "read")

    def test_a_limit_changes_in_place_while_it_stays_a_limit(self):
        self.assertEqual(self.edit(options=dict(cores=4, memory=8)), ["limits"])
        self.assertEqual(self.d.items[self.key]["options"]["cores"], 4)
        # Taking a limit away cannot be done on a running container.
        self.assertEqual(self.edit(options=dict(cores=0, memory=8)), ["apply"])
        # And giving one to a desktop that had none can.
        self.assertEqual(self.edit(options=dict(cores=6, memory=8)), ["limits"])
        # With the control level in the same change, still in place.
        self.assertEqual(self.edit(options=dict(cores=6, memory=16, control="desktops")), ["limits"])

    def test_an_older_manager_still_recreates_for_a_limit(self):
        self.limits = False
        self.assertFalse(self.d.describe(None)["live_limits"])
        self.assertEqual(self.edit(options=dict(cores=4)), ["apply"])

    def test_everything_else_still_recreates(self):
        for change in (dict(workspace=False), dict(software=True), dict(apps=[next(iter(NAMES))]), dict(node=NODE, render=True)):
            self.setUp()
            self.assertEqual(self.edit(options=change), ["apply"], change)
        self.setUp()
        self.d.change(dict(op="recreate", id=self.key, name="Work", access="admin", options=OPTIONS))
        self.assertEqual(self.calls, ["apply"])

    def test_chat_responders_are_saved_without_touching_the_desktop(self):
        off = dict(RESPONDER, name="codex", run="codex exec", enabled=False)
        self.assertEqual(self.edit(responders=[RESPONDER, off]), [])
        self.assertEqual(self.d.responders_of(self.key), [RESPONDER])
        self.assertEqual(self.d.visible(dict(name="owner", role="admin"), admin=True)[-1]["responders"], [RESPONDER, off])
        # An edit that says nothing about them keeps them, also across a recreate.
        self.assertEqual(self.edit(options=dict(software=True)), ["apply"])
        self.assertEqual(len(self.d.items[self.key]["responders"]), 2)
        self.assertEqual(self.edit(responders=[], options=dict(software=True)), [])
        self.assertEqual(self.d.responders_of(self.key), [])
        self.assertEqual(self.d.responders_of("../x"), [])
        for bad in (
            [dict(RESPONDER, name="two words")], [dict(RESPONDER, run="")], [dict(RESPONDER, run="a\nb")],
            [dict(RESPONDER, allow=["everyone"])], [dict(RESPONDER, allow=["person:x"])],
            [dict(RESPONDER, groups=["../x"])], [dict(RESPONDER, max_per_hour=0)],
            [RESPONDER, dict(RESPONDER, name="CLAUDE")], [RESPONDER] * 9, "claude",
        ):
            with self.assertRaises(HTTPException, msg=bad):
                self.edit(responders=bad)

    def test_a_cloud_desktop_cannot_set_responders(self):
        body = dict(op="edit", id=self.key, name="Work", access="admin", options=OPTIONS, responders=[RESPONDER])
        limited = control.guard(body, self.d.items, "admin")
        self.assertNotIn("responders", limited)


class Manager(unittest.TestCase):
    def perform(self, options, old):
        controller = Controller.__new__(Controller)
        controller.project = "test"
        with (
            patch.object(controller, "owned", return_value=old),
            patch("deploy.container.manager.engine") as engine,
        ):
            controller.perform(dict(op="limits", id="d0123456789abcdef", options=dict(OPTIONS, packages=[], **options)))
        return engine.call_args_list

    def test_limits_are_changed_on_the_container_and_nothing_else_is(self):
        old = {"d0123456789abcdef": dict(Id="abc", State="running")}
        (call,) = self.perform(dict(cores=4, memory=8), old)
        self.assertEqual(
            call.args,
            ("POST", "/containers/abc/update", dict(NanoCpus=4 * 10**9, Memory=8 * 1024**3, MemorySwap=16 * 1024**3)),
        )
        (call,) = self.perform(dict(cores=3, memory=0), old)
        self.assertEqual(call.args[2], dict(NanoCpus=3 * 10**9))
        # Nothing to do without limits, or without a container.
        self.assertEqual(self.perform(dict(cores=0, memory=0), old), [])
        self.assertEqual(self.perform(dict(cores=4, memory=8), {}), [])


class Service(unittest.TestCase):
    """The service inside a desktop that keeps its responders running."""

    def test_the_command_is_built_from_the_settings_only(self):
        self.assertEqual(
            service.command(RESPONDER, "tool"),
            ["tool", "respond", "--as", "claude", "--run", "claude -p", "--max-per-hour", "10",
             "--group", "website", "--allow", "machine:pc"],
        )

    def test_responders_are_started_restarted_and_stopped_to_match(self):
        class Process:
            def __init__(self):
                self.alive, self.pid = True, 0

            def poll(self):
                return None if self.alive else 1

            def terminate(self):
                self.alive = False

            def wait(self, timeout=None):
                return 1

        started = []

        def start(item):
            started.append(item["name"])
            return Process()

        running = {}
        with patch.object(service.os, "killpg", side_effect=OSError):
            service.reconcile(running, {"claude": RESPONDER}, start, 100)
            self.assertEqual(started, ["claude"])
            first = running["claude"][0]
            # Unchanged: left alone.
            service.reconcile(running, {"claude": RESPONDER}, start, 110)
            self.assertEqual(started, ["claude"])
            # Changed: the old one ends, a new one starts.
            changed = dict(RESPONDER, groups=[])
            service.reconcile(running, {"claude": changed}, start, 120)
            self.assertFalse(first.alive)
            self.assertEqual(started, ["claude", "claude"])
            # One that ended by itself comes back, but not at once.
            running["claude"][0].alive = False
            service.reconcile(running, {"claude": changed}, start, 130)
            self.assertEqual(len(started), 2)
            service.reconcile(running, {"claude": changed}, start, 120 + service.RETRY)
            self.assertEqual(len(started), 3)
            # Taken out of the settings: stopped.
            last = running["claude"][0]
            service.reconcile(running, {}, start, 200)
            self.assertEqual(running, {})
            self.assertFalse(last.alive)

    def test_a_server_that_cannot_be_asked_changes_nothing(self):
        self.assertIsNone(service.wanted("/nonexistent/agent.sock"))


if __name__ == "__main__":
    unittest.main()
