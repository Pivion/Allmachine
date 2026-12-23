"""Which desktop settings apply at once and which recreate the desktop."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from allmachine import graphics
from allmachine.accounts import Accounts
from allmachine.applications import NAMES
from allmachine.desktops import Desktops
from deploy.container.manager import Controller

NODE = "/dev/dri/renderD128"
OPTIONS = dict(cores=2, memory=4, workspace=True, apps=[], software=False, control="off", node="", render=False, encode=False)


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


if __name__ == "__main__":
    unittest.main()
