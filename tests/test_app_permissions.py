"""What a cloud app may use of Allmachine: nothing, until a person allows it."""

import base64
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from allmachine import app_spec
from tests import test_apps
from tests.test_desktops import OPTIONS

WANTS = [
    dict(use="machines.read", reason="Show which machines are online"),
    dict(use="files.read", project="photos", reason="List the pictures"),
    dict(use="files.write", project="photos", reason="Rename them"),
    dict(use="commands.run", machine="pc", project="", reason="Start the build", optional=True),
    dict(use="desktops.control", desktop="Other", reason="Restart it at night"),
    dict(use="internet", host="api.example.com", reason="Weather"),
    dict(use="notify", reason="Say when it rains"),
    dict(use="nas.read", reason="Show the space left"),
    dict(use="nas.snapshot", dataset="tank/photos", reason="Before an import"),
    dict(use="home.read", device="sensor.hall", reason="Show it"),
    dict(use="home.switch", device="light.desk", reason="Blink when it rains"),
]


def key_of(use):
    found = next(w for w in app_spec.permissions(WANTS) if w["use"] == use)
    return app_spec.permission_key(found)


class Declared(unittest.TestCase):
    def test_every_permission_is_described_by_allmachine(self):
        for item in app_spec.permissions(WANTS):
            said = app_spec.describe_permission(item)
            self.assertTrue(said.endswith("."), said)
            self.assertNotIn(item["reason"], said)
        self.assertEqual({w["use"] for w in WANTS} | {"viewer.read"}, set(app_spec.PERMISSIONS))

    def test_a_wrong_request_is_refused_when_publishing(self):
        good = dict(use="files.read", project="photos", reason="x")
        for bad in (
            "files.read", [good, good], [dict(good, use="files.delete")], [dict(good, reason="")],
            [dict(good, reason="a\nb")], [dict(use="files.read", reason="x")], [dict(good, project="")],
            [dict(good, machine="pc")], [dict(good, optional="yes")], [dict(good, project="a/b")],
            [dict(use="machines.read", project="photos", reason="x")],
            *(
                [dict(use="internet", host=host, reason="x")]
                for host in ("10.0.0.1", "[::1]", "localhost", "*.example.com", "a.example.com:22",
                             "https://a.example.com", "example.com/x", "a..com", "")
            ),
            [dict(good, project=f"p{i}") for i in range(31)],
        ):  # fmt: skip
            with self.assertRaises(ValueError, msg=str(bad)[:120]):
                app_spec.permissions(bad)


    def test_an_app_that_still_asks_for_the_removed_chat_goes_on_without(self):
        # Its manifest is read again at every start, also by the program inside its container.
        old = [dict(use=use, group="general", reason="x") for use in ("chat.read", "chat.post", "chat.mention")]
        asked = app_spec.permissions([*old, dict(use="machines.read", reason="x")])
        self.assertEqual([item["use"] for item in asked], ["machines.read"])


class Permissions(test_apps.Functions):
    WEATHER = dict(test_apps.Functions.WEATHER, permissions=WANTS)

    def setUp(self):
        super().setUp()
        folder = Path(self.path).parent / "projects/photos/sub"
        folder.mkdir(parents=True)
        self.photos = folder.parent
        (self.photos / "a.txt").write_text("hello")
        self.post("storage", dict(storage=dict(kind="local", folder="projects")))
        self.app.state.sites.general.update(
            agent_commands=True, desktop_access="admin", command_access="admin"
        )
        self.queue = self.app.state.queue
        self.register()
        self.other = self.post(
            "desktops", dict(op="create", name="Other", access="admin", options=OPTIONS)
        ).json()["id"]

    def register(self):
        made = self.post("machine", dict(op="create", id="pc", name="Work PC")).json()
        self.token = "Bearer " + made["key"]
        self.tick()

    def tick(self, **more):
        return self.queue.tick(
            dict(machine="pc", projects={}, work_session="s" * 48, **more), self.token
        )

    def card(self):
        return next(a for a in self.shown() if a["id"] == self.key)

    def permit(self, *uses, code=200, password=True, **more):
        body = dict(
            op="permissions", id=self.key, version=self.card()["version"],
            allowed=[key_of(use) for use in uses], **more,
        )  # fmt: skip
        if password:
            body["authorize"] = self.creds["password"]
        return self.post("apps", body, code)

    def use(self, function, body=None, status=200):
        reply = self.apps.from_app(self.key, dict(function=function, body=body or {}))
        self.assertEqual(reply["status"], status, reply)
        return reply["data"]

    # Who decides

    def test_nothing_is_allowed_by_default_or_by_starting(self):
        self.assertFalse(any(p["allowed"] for p in self.card()["permissions"]))
        for function in app_spec.PERMISSIONS:
            data = self.use(function, status=403)
            self.assertEqual(data["error"], "permission_needed")
        # What was never asked for cannot be had by naming it.
        self.permit("files.read")
        self.use("files.read", dict(project="other", op="list"), 403)

    def test_a_high_risk_permission_takes_the_password(self):
        self.permit("machines.read", "files.read", password=False)
        self.permit("files.write", code=428, password=False)
        reply = dict(op="permissions", id=self.key, version=1, allowed=[key_of("files.write")])
        self.post("apps", dict(reply, authorize="wrong"), 403)
        self.assertFalse(any(p["allowed"] for p in self.card()["permissions"] if p["high"]))
        self.permit("files.write")
        # Keeping it or taking it back takes none.
        self.permit("files.write", "machines.read", password=False)
        self.permit(password=False)

    def test_no_desktop_allows_anything(self):
        token = self.app.state.control.accounts.service_session("desktop:main", 600)
        client = self.browser()
        client.cookies.set(next(iter(self.c.cookies.keys())), token)
        for op in ("permissions", "approve", "trust"):
            body = dict(op=op, id=self.key, version=1, allowed=[key_of("machines.read")], trusted=True)
            self.post("apps", body, 403, client=client)
            self.desk(op, code=400, **{k: v for k, v in body.items() if k != "op"})
        self.assertFalse(any(p["allowed"] for p in self.card()["permissions"]))

    def test_only_what_the_seen_version_asks_for_can_be_allowed(self):
        self.post("apps", dict(op="permissions", id=self.key, version=2, allowed=[]), 400)
        for bad in (["x"], [["x"]], None, [key_of("files.read")] * 2, ['["files.read", "other"]']):
            self.post("apps", dict(op="permissions", id=self.key, version=1, allowed=bad), 400)

    def test_taking_back_works_at_once(self):
        self.permit("files.read", "machines.read")
        self.use("machines.read")
        self.permit("files.read")
        self.use("machines.read", status=403)
        self.use("files.read", dict(op="list"))

    def test_permissions_survive_a_restart_and_end_with_the_feature(self):
        from allmachine.apps import Apps

        self.permit("machines.read")
        again = Apps(self.path, self.d, lambda: True)
        self.assertEqual(list(again.items[self.key]["grants"]), [key_of("machines.read")])
        self.allow("main", enabled=False)
        self.settle()
        self.use("machines.read", status=403)

    def test_the_card_says_when_something_is_wanted(self):
        self.assertTrue(self.card()["wants"])
        self.permit()
        # Refused: it does not keep asking.
        self.assertFalse(self.card()["wants"])
        self.use("files.read", status=403)
        self.assertFalse(self.card()["wants"])

    def test_an_optional_one_is_wanted_once_it_was_tried(self):
        only = dict(self.WEATHER, name="Later", permissions=[WANTS[3]])
        self.key = self.publish(manifest=only)["id"]
        self.post("apps", dict(op="start", id=self.key))
        self.settle()
        self.assertFalse(self.card()["wants"])
        self.use("commands.run", dict(argv=["true"]), 403)
        self.assertTrue(self.card()["wants"])

    def test_the_app_can_see_what_it_holds(self):
        self.permit("machines.read")
        held = self.use("permissions")["permissions"]
        self.assertEqual([p["use"] for p in held if p["allowed"]], ["machines.read"])
        self.assertEqual(held[1]["project"], "photos")

    # A name that is given to something else later

    def test_a_permission_does_not_pass_to_a_new_machine_or_desktop(self):
        self.permit("commands.run", "desktops.control")
        self.post("machine", dict(op="delete", id="pc"))
        self.use("commands.run", dict(argv=["true"]), 409)
        self.register()
        self.use("commands.run", dict(argv=["true"]), 403)
        self.post("desktops", dict(op="delete", id=self.other, confirm="Other"))
        self.post("desktops", dict(op="restore", id=self.other))
        self.use("desktops.control", dict(op="status"), 403)

    def test_a_permission_does_not_pass_to_another_storage_folder(self):
        self.permit("files.read")
        base = Path(self.path).parent
        (base / "elsewhere/photos").mkdir(parents=True)
        self.post("storage", dict(storage=dict(kind="local", folder="elsewhere")))
        self.use("files.read", dict(op="list"), 403)

    # Updates

    def update(self, wants, **more):
        manifest = dict(self.WEATHER, permissions=wants, **more)
        return self.publish(manifest=manifest)

    def test_a_version_that_asks_for_more_waits(self):
        self.update(WANTS)
        self.assertEqual((self.card()["version"], self.card()["waiting"]), (2, None))
        self.permit("machines.read")
        self.update([*WANTS, dict(use="viewer.read", reason="Greet")], description="New words.")
        card = self.card()
        self.assertEqual((card["version"], card["waiting"]["version"]), (2, 3))
        self.assertEqual(self.running[self.key]["version"], 2)
        self.assertNotEqual(card["description"], "New words.")
        self.assertEqual([p["use"] for p in card["waiting"]["permissions"] if p["new"]], ["viewer.read"])
        # The old version keeps what it had, and no more.
        self.use("machines.read")
        approve = dict(op="approve", id=self.key, version=3, allowed=[key_of("files.read")])
        self.post("apps", dict(approve, version=2), 400)
        self.post("apps", approve)
        self.settle()
        card = self.card()
        self.assertEqual((card["version"], card["waiting"], card["description"]), (3, None, "New words."))
        self.assertEqual([p["use"] for p in card["permissions"] if p["allowed"]], ["files.read"])

    def test_new_code_does_not_inherit_a_high_risk_permission(self):
        self.permit("files.write")
        self.update(WANTS)
        card = self.card()
        self.assertEqual((card["version"], card["waiting"]["version"]), (1, 2))
        approve = dict(op="approve", id=self.key, version=2, allowed=[key_of("files.write")])
        self.post("apps", approve, 428)
        self.assertEqual(self.card()["version"], 1)
        self.post("apps", dict(approve, authorize=self.creds["password"]))
        self.settle()
        self.assertEqual(self.card()["version"], 2)
        self.use("files.write", dict(op="mkdir", path="made"))

    def test_a_person_can_let_an_app_update_itself(self):
        self.permit("files.write")
        trust = dict(op="trust", id=self.key, trusted=True)
        self.post("apps", trust, 428)
        self.post("apps", dict(trust, authorize=self.creds["password"]))
        self.update(WANTS)
        self.assertEqual((self.card()["version"], self.card()["waiting"]), (2, None))
        # Asking for more waits all the same.
        self.update([*WANTS, dict(use="viewer.read", reason="Greet")])
        self.assertEqual(self.card()["waiting"]["version"], 3)
        self.post("apps", dict(trust, trusted=False))

    def test_a_waiting_version_can_be_discarded_or_replaced(self):
        self.permit("files.write")
        self.update(WANTS)
        self.update(WANTS)
        self.assertEqual(self.card()["waiting"]["version"], 3)
        self.post("apps", dict(op="approve", id=self.key, version=2, allowed=[]), 400)
        self.post("apps", dict(op="discard", id=self.key, version=3))
        self.settle()
        self.assertIsNone(self.card()["waiting"])
        self.assertEqual(self.asked[-1], dict(op="app-prune", id=self.key, keep=[1]))
        self.use("files.write", dict(op="mkdir", path="still"))

    def test_an_approved_version_that_does_not_start_changes_nothing(self):
        self.permit("files.write", "files.read")
        self.update(WANTS)
        self.broken.add(2)
        self.post("apps", dict(op="approve", id=self.key, version=2, allowed=[key_of("files.read")]))
        self.settle()
        card = self.card()
        self.assertEqual((card["version"], card["waiting"]), (1, None))
        self.assertIn("did not answer", card["error"])
        # What the person left out is gone all the same.
        self.use("files.write", dict(op="mkdir", path="x"), 403)

    def test_a_permission_that_is_no_longer_asked_for_is_gone(self):
        self.permit("machines.read")
        self.update([])
        self.update(WANTS)
        self.assertEqual(self.card()["waiting"]["version"], 3)
        self.assertFalse(any(p["allowed"] for p in self.card()["waiting"]["permissions"]))

    def test_a_new_app_starts_with_what_was_ticked_for_the_version_seen(self):
        self.key = self.publish(manifest=dict(self.WEATHER, name="Second"))["id"]
        approve = dict(op="approve", id=self.key, version=1, allowed=[key_of("machines.read")])
        self.publish(manifest=dict(self.WEATHER, name="Second"))
        self.post("apps", approve, 400)
        self.assertEqual(self.card()["status"], "new")
        self.post("apps", dict(approve, version=2))
        self.settle()
        self.assertEqual(self.card()["status"], "healthy")
        self.use("machines.read")

    # What each one does

    def test_machines_are_listed_with_little(self):
        self.permit("machines.read")
        self.tick(metrics=dict(cpu=7, memory=8, disk=9))
        found = next(m for m in self.use("machines.read")["machines"] if m["id"] == "pc")
        self.assertEqual(found, dict(id="pc", name="Work PC", online=True, cpu=7, memory=8, disk=9))

    def test_files_are_read_inside_the_project_only(self):
        self.permit("files.read")
        listed = self.use("files.read", dict(op="list"))["entries"]
        self.assertEqual([(e["name"], e["type"]) for e in listed], [("a.txt", "file"), ("sub", "folder")])
        self.assertEqual(self.use("files.read", dict(op="read", path="a.txt"))["text"], "hello")
        (self.photos / "b.bin").write_bytes(b"\xff\x00" * 700000)
        first = self.use("files.read", dict(op="read", path="b.bin"))
        rest = self.use("files.read", dict(op="read", path="b.bin", offset=first["next"]))
        whole = base64.b64decode(first["data"]) + base64.b64decode(rest["data"])
        self.assertEqual((whole, rest["next"]), (b"\xff\x00" * 700000, None))
        secret = Path(self.path).parent / "secret"
        secret.write_text("no")
        os.symlink(secret, self.photos / "link")
        os.symlink(secret.parent, self.photos / "up")
        for path in ("../../secret", "link", "up/secret", "/etc/passwd", "sub/../../x", "a\0b", 5, "sub"):
            self.use("files.read", dict(op="read", path=path), 400)
        self.assertNotIn("link", [e["name"] for e in self.use("files.read", dict(op="list"))["entries"]])
        for op in ("write", "remove", "mkdir", None, []):
            self.use("files.read", dict(op=op, path="a.txt"), 400)
        self.assertEqual((self.photos / "a.txt").read_text(), "hello")

    def test_a_project_that_became_a_link_is_not_followed(self):
        self.permit("files.read")
        self.photos.rename(self.photos.with_name("moved"))
        os.symlink(Path(self.path).parent, self.photos)
        self.use("files.read", dict(op="list"), 409)

    def test_files_are_written_inside_the_project_only(self):
        self.permit("files.write")

        def write(status=200, **body):
            return self.use("files.write", body, status)

        write(op="write", path="sub/new.txt", text="žodis")
        self.assertEqual((self.photos / "sub/new.txt").read_text(), "žodis")
        write(op="write", path="a.txt", text="he")
        write(op="write", path="a.txt", offset=2, data=base64.b64encode(b"y").decode())
        self.assertEqual((self.photos / "a.txt").read_text(), "hey")
        write(400, op="write", path="a.txt", offset=10**9, text="x")
        write(op="rename", path="a.txt", to="sub/b.txt")
        write(400, op="rename", path="sub/b.txt", to="../../x")
        write(400, op="rename", path="sub/b.txt", to="sub/new.txt")
        write(op="remove", path="sub/b.txt")
        write(400, op="remove", path="sub")
        os.symlink(self.path, self.photos / "link")
        size = Path(self.path).stat().st_size
        write(400, op="write", path="link", text="x")
        self.assertGreaterEqual(Path(self.path).stat().st_size, size)
        for bad in (dict(text=5), dict(data="!"), dict(), dict(text="a", data="YQ=="), dict(text="a", offset=-1)):
            write(400, op="write", path="c.txt", **bad)
        # Writing does not say what is there.
        self.use("files.read", dict(op="read", path="sub/new.txt"), 403)

    def test_a_command_goes_to_the_named_machine_and_its_result_to_this_app(self):
        self.permit("commands.run")
        job = self.use("commands.run", dict(argv=["make", "secret-word"]))["id"]
        given = self.tick()["job"]
        self.assertEqual((given["argv"], given["project"]), (["make", "secret-word"], ""))
        self.tick(report=dict(id=job, status="success", log="built", exit_code=0))
        done = self.use("commands.run", dict(op="status", id=job))
        self.assertEqual((done["status"], done["log"], done["exit_code"]), ("success", "built", 0))
        title = self.c.get("/api/state").json()["jobs"][0]["title"]
        self.assertEqual(title, "Weather Station (app) · make")
        for machine in ("vm", "other"):
            self.use("commands.run", dict(argv=["true"], machine=machine), 403)
        self.use("commands.run", dict(argv="make"), 400)
        # The switch for agent commands still wins.
        self.app.state.sites.general["agent_commands"] = False
        self.use("commands.run", dict(argv=["true"]), 403)

    def test_a_command_takes_a_file_along_and_brings_one_back(self):
        self.permit("commands.run")
        data = base64.b64encode(b"a page").decode()
        key = self.use("commands.run", dict(op="put", data=data))["file"]
        run = dict(argv=["lp", "{files}/a.pdf"], files={"a.pdf": key}, returns=["b.jpg"])
        self.use("commands.run", run, 409)  # The client there is too old.
        self.tick(carries=True)
        job = self.use("commands.run", run)["id"]
        given = self.tick(carries=True)["job"]
        self.assertEqual((given["files"], given["returns"]), ([dict(name="a.pdf", size=6)], ["b.jpg"]))
        self.queue.agents.files.taken(job, "pc", 0, 0, b"a scan", True)
        self.tick(carries=True, report=dict(id=job, status="success", log=""))
        self.assertEqual(self.use("commands.run", dict(op="status", id=job))["files"], {"b.jpg": 6})
        piece = self.use("commands.run", dict(op="get", id=job, name="b.jpg"))
        self.assertEqual((base64.b64decode(piece["data"]), piece["next"]), (b"a scan", None))
        self.use("commands.run", dict(op="get", id=job, name="c.jpg"), 400)
        self.use("commands.run", dict(op="get", id=job + 1, name="b.jpg"), 400)
        self.assertNotIn("a page", str(self.apps.calls.history(self.key)))
        # A long file has many pieces, which do not count as calls.
        self.apps.recent.clear()
        long = self.use("commands.run", dict(op="put", data=data))["file"]
        with patch("allmachine.apps.CALLS", 3), patch("allmachine.apps.STARTS", 3):
            for _ in range(8):
                long = self.use("commands.run", dict(op="put", data=data, file=long))["file"]
        self.use("commands.run", dict(op="status", id=job))
        # What desktops handed in is not for an app.
        theirs = self.queue.agents.request(self.queue, dict(action="put", data=data))["file"]
        self.use("commands.run", dict(run, files={"a.pdf": theirs}), 400)

    def test_an_app_reaches_no_job_of_others(self):
        self.permit("commands.run")
        job = self.queue.agents.request(self.queue, dict(action="run", machine="pc", argv=["true"]))["id"]
        for op in ("status", "stop"):
            for number in (job, 999, "1", None):
                self.use("commands.run", dict(op=op, id=number), 400)

    def test_taking_commands_back_stops_what_the_app_started(self):
        self.permit("commands.run")
        job = self.use("commands.run", dict(argv=["sleep", "99"]))["id"]
        self.permit()
        self.assertEqual(
            next(j for j in self.queue.snapshot()["jobs"] if j["id"] == job)["status"], "interrupted"
        )

    def test_a_desktop_is_started_and_stopped_and_nothing_else(self):
        self.permit("desktops.control")
        self.use("desktops.control", dict(op="stop"))
        self.assertEqual((self.asked[-1]["op"], self.asked[-1]["id"]), ("stop", self.other))
        for op in ("delete", "edit", "recreate", "create", "purge", "restore", None):
            self.use("desktops.control", dict(op=op, id="main", permanent=True, confirm="Other"), 400)
        self.use("desktops.control", dict(op="stop", desktop="Agent desktop"), 403)

    def test_the_address_says_which_host_is_meant(self):
        hosts = [dict(use="internet", host=f"{n}.example.com", reason="x") for n in ("a", "b")]
        self.key = self.publish(manifest=dict(self.WEATHER, name="Two", permissions=hosts))["id"]
        self.post("apps", dict(op="start", id=self.key))
        self.settle()
        keys = [p["key"] for p in self.card()["permissions"]]
        body = dict(op="permissions", id=self.key, version=1, authorize=self.creds["password"])
        self.post("apps", dict(body, allowed=keys))
        with patch("allmachine.app_calls.fetch", return_value={}) as fetch:
            self.use("internet", dict(url="https://b.example.com/x"))
            self.assertEqual(fetch.call_args[0][0], "b.example.com")
            self.use("internet", dict(url="https://c.example.com/"), 403)
            for url in (None, 5, "https://[", "x"):
                self.use("internet", dict(url=url), 400)
            # One that was taken back is refused, and not sent to the other.
            self.post("apps", dict(body, allowed=keys[:1]))
            self.use("internet", dict(url="https://b.example.com/x"), 403)
            self.assertEqual(fetch.call_count, 1)

    def test_a_message_goes_to_the_phone_under_the_name_of_the_app(self):
        sent = []
        told = self.app.state.notify
        told.send = lambda url, token, payload: sent.append(payload)
        self.use("notify", dict(text="Rain"), 403)
        self.assertIn("not connected", next(p for p in self.card()["permissions"] if p["use"] == "notify")["problem"])
        self.permit("notify", password=False)
        self.assertIn("not connected", self.use("notify", dict(text="Rain"), 409)["error"])
        self.post("gotify", dict(
            op="configure", url="https://gotify.example", token="Aexample.token-1",
            events=[], machines=[], desktops=[], minutes=5, long=10,
        ))  # fmt: skip
        self.assertEqual(next(p for p in self.card()["permissions"] if p["use"] == "notify")["problem"], "")
        self.assertEqual(self.use("notify", dict(text="Rain soon", title="Agent desktop"))["left"], 19)
        until = time.monotonic() + 5
        while not sent and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(sent, [dict(title=f"Agent desktop · {self.card()['name']} (app)", message="Rain soon", priority=5)])
        self.use("notify", dict(text="x" * 1001), 400)
        for _ in range(19):
            self.use("notify", dict(text="more"))
        self.assertIn("within an hour", self.use("notify", dict(text="too much"), 429)["error"])
        done = json.dumps(self.post("apps", dict(op="history", id=self.key)).json())
        self.assertIn('"notify"', done)
        self.assertNotIn("Rain", done)
        # Taken back, it ends at once.
        self.permit(password=False)
        self.use("notify", dict(text="again"), 403)

    def test_an_app_sees_the_storage_and_takes_snapshots_of_one_dataset(self):
        from tests import test_truenas

        nas, stand = self.app.state.nas, test_truenas.Stand()
        nas.ask = stand
        self.permit("nas.read", "nas.snapshot")
        self.use("nas.read", None, 409)
        nas.configure(dict(url="https://nas.example", user="app", key=test_truenas.KEY))
        seen = self.use("nas.read")
        self.assertEqual(set(seen), {"name", "pools", "datasets", "alerts", "tasks"})
        self.assertNotIn("SECRET", json.dumps(seen))
        made = self.use("nas.snapshot")["id"]
        self.assertTrue(made.startswith("tank/photos@allmachine-"))
        self.use("nas.snapshot", dict(dataset="tank"), 403)
        # Not even a desktop with that level deletes what an app took, nor the app itself.
        nas.choose("main", "snapshot", {"main"})
        with self.assertRaises(Exception):  # noqa: B017
            nas.from_desktop("main", dict(op="drop", id=made))
        done = [d["action"] for d in self.post("apps", dict(op="history", id=self.key)).json()["history"]]
        self.assertIn("nas.snapshot tank/photos", done)

    def test_a_device_needs_the_choice_in_settings_and_the_permission(self):
        home, calls = self.app.state.home, []

        def ask(url, token, path, body=None, method=None):
            calls.append(path)
            if path == "config":
                return dict(location_name="Home")
            device = body["entity_id"] if body else path.removeprefix("states/")
            one = dict(entity_id=device, state="on", attributes={})
            return [one] if body else one

        home.ask = ask
        self.permit("home.read", "home.switch")
        self.use("home.read", dict(device="sensor.hall"), 409)
        home.configure(dict(url="http://a.example", token="t" * 30, devices={"sensor.hall": "read", "light.desk": "read"}))
        self.assertEqual(self.use("home.read")["state"], "on")
        problem = next(p["problem"] for p in self.card()["permissions"] if p["use"] == "home.switch")
        self.assertIn("not chosen", problem)
        self.use("home.switch", dict(action="on"), 409)
        self.assertFalse(any("services" in path for path in calls))
        home.configure(dict(url="http://a.example", devices={"light.desk": "switch", "lock.front": "switch"}))
        self.assertEqual(self.use("home.switch", dict(action="on", values=dict(brightness=5)))["state"], "on")
        self.use("home.switch", dict(action="explode"), 400)
        # Another device than the one allowed is not reached by naming it.
        self.use("home.switch", dict(device="lock.front", action="unlock"), 403)
        self.use("home.read", None, 409)
        done = [d["action"] for d in self.post("apps", dict(op="history", id=self.key)).json()["history"]]
        self.assertIn("home.switch on light.desk", done)

    def test_what_an_app_did_is_recorded_without_contents(self):
        self.permit("files.write", "commands.run", "files.read")
        for _ in range(3):
            self.use("files.write", dict(op="write", path="s.txt", text="private words"))
        self.use("commands.run", dict(argv=["/usr/bin/make", "private words"]))
        self.use("files.read", dict(op="list"))
        done = self.post("apps", dict(op="history", id=self.key)).json()["history"]
        self.assertNotIn("private", json.dumps(done))
        self.assertEqual([(d["action"], d["count"]) for d in done][-1], ("files.write write in photos", 3))
        self.assertEqual(done[0]["action"], "files.read list in photos")
        self.assertEqual(len(done), 3)

    def test_reading_does_not_push_out_what_an_app_changed(self):
        self.permit("files.write", "files.read", "machines.read")
        self.use("files.write", dict(op="write", path="s.txt", text="x"))
        with patch("allmachine.app_calls.KEEP", 3):
            for _ in range(4):
                self.use("files.read", dict(op="list"))
                self.use("machines.read")
        done = [d["action"] for d in self.post("apps", dict(op="history", id=self.key)).json()["history"]]
        self.assertEqual(done, ["machines.read", "files.read list in photos", "machines.read", "files.write write in photos"])

    def test_each_permission_has_a_short_description_that_names_its_target(self):
        for one in self.card()["permissions"]:
            self.assertLessEqual(len(one["brief"]), 80, one)
            for limit in app_spec.PERMISSIONS[one["use"]][0]:
                self.assertIn(one[limit], one["brief"])

    def test_calls_are_limited(self):
        self.permit("machines.read")
        with patch("allmachine.apps.CALLS", 3):
            for _ in range(3):
                self.use("machines.read")
            self.use("machines.read", status=429)

    def test_the_visitor_is_told_only_where_allowed(self):
        self.key = self.publish(
            manifest=dict(self.WEATHER, name="Greeter", permissions=[dict(use="viewer.read", reason="Greet")])
        )["id"]
        self.post("apps", dict(op="start", id=self.key))
        self.settle()
        self.assertFalse(self.apps.holds(self.key, "viewer.read"))
        body = dict(op="permissions", id=self.key, version=1, allowed=['["viewer.read"]'])
        self.post("apps", body)
        self.assertTrue(self.apps.holds(self.key, "viewer.read"))

    def test_an_agent_learns_what_exists_and_what_waits(self):
        said = []
        with patch("builtins.print", lambda *a, **k: said.append(" ".join(map(str, a)))):
            from deploy.container import app

            app.main(["permissions"], ask=lambda body: self.desk(**body))
        text = "\n".join(said)
        for use in app_spec.PERMISSIONS:
            self.assertIn(use, text)


class Internet(unittest.TestCase):
    """The dashboard's own way out, which must not become a way in."""

    def test_only_public_addresses_are_reached(self):
        from allmachine.app_calls import public

        for good in ("1.1.1.1", "2606:4700:4700::1111"):
            self.assertTrue(public(good), good)
        for bad in (
            "127.0.0.1", "10.1.2.3", "172.17.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1",
            "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fd00::1", "ff02::1",
            "::ffff:10.0.0.1", "::ffff:1.1.1.1", "64:ff9b::a00:1", "2002:a00:1::", "2001:0:1::",
        ):  # fmt: skip
            self.assertFalse(public(bad), bad)

    def test_one_private_address_among_the_answers_is_enough_to_refuse(self):
        from allmachine import app_calls

        answers = [(2, 1, 6, "", ("1.1.1.1", 443)), (2, 1, 6, "", ("192.168.1.1", 443))]
        with (
            patch("socket.getaddrinfo", return_value=answers),
            patch("socket.create_connection") as connect,
            self.assertRaises(ValueError),
        ):
            app_calls.fetch("api.example.com", dict(url="https://api.example.com/"))
        connect.assert_not_called()

    def test_the_address_that_was_checked_is_the_one_connected_to(self):
        from allmachine import app_calls

        answers = [(2, 1, 6, "", ("1.1.1.1", 443))]
        with (
            patch("socket.getaddrinfo", return_value=answers),
            patch("socket.create_connection", side_effect=OSError) as connect,
            self.assertRaises(ValueError),
        ):
            app_calls.fetch("api.example.com", dict(url="https://api.example.com/"))
        self.assertEqual(connect.call_args[0][0], ("1.1.1.1", 443))

    def test_a_wrong_request_goes_nowhere(self):
        from allmachine import app_calls

        good = "https://api.example.com/x"
        with patch("socket.getaddrinfo", side_effect=AssertionError):
            for bad in (
                dict(), dict(url=5), dict(url="http://api.example.com/"), dict(url="https://evil.com/"),
                dict(url="https://api.example.com:22/"), dict(url="https://a@api.example.com/"),
                dict(url="https://api.example.com/a b"), dict(url="https://api.example.com/\r\nX: y"),
                dict(url="https://api.example.com:x/"), dict(url="https://["),
                dict(url=good, method="CONNECT"), dict(url=good, headers=[]), dict(url=good, headers={"Host": "x"}),
                dict(url=good, headers={"X": "a\r\nb: c"}), dict(url=good, headers={"X y": "a"}),
                dict(url=good, headers={"Transfer-Encoding": "chunked"}), dict(url=good, text=5),
            ):  # fmt: skip
                with self.assertRaises(ValueError, msg=str(bad)):
                    app_calls.fetch("api.example.com", bad)

    def test_a_server_that_never_finishes_is_left(self):
        import socket
        import threading

        from allmachine import app_calls

        near, far = socket.socketpair()
        self.addCleanup(far.close)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def trickle():
            far.sendall(b"HTTP/1.1 200 OK\r\n")
            while not stop.wait(0.05):
                try:
                    far.sendall(b"X-Slow: 1\r\n")
                except OSError:
                    return

        threading.Thread(target=trickle, daemon=True).start()

        class Plain:
            def wrap_socket(self, sock, **_):
                sock.do_handshake = lambda: None
                return sock

        class Open(socket.socket):
            pass

        conn = Open(fileno=near.detach())
        began = time.monotonic()
        with (
            patch("allmachine.app_calls.reach", return_value=conn),
            patch("ssl.create_default_context", return_value=Plain()),
            patch("allmachine.app_calls.DEADLINE", 1),
            self.assertRaises(ValueError),
        ):
            app_calls.fetch("api.example.com", dict(url="https://api.example.com/"))
        self.assertLess(time.monotonic() - began, 5)


def load_tests(loader, standard, pattern):
    """Permissions inherits the fixtures of the other apps' tests, not the tests."""
    suite = unittest.TestSuite()
    for case in (Declared, Permissions, Internet):
        for name in loader.getTestCaseNames(case):
            if not any(name in dir(base) for base in case.__mro__[1:]):
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
