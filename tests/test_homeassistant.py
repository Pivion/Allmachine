"""Home Assistant: what was chosen of it, and that nothing else can be had."""

import http.server
import importlib.util
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from websockets.sync.server import serve

from allmachine import app_spec, homeassistant
from allmachine.homeassistant import Home, Refused, TooMany
from tests import test_desktops

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "eyJexample.long-lived.token_1"


def entity(device, state, **attributes):
    return dict(entity_id=device, state=state, attributes=attributes)


class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self):
        home = self.server
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        home.seen.append((self.command, self.path, body))
        if home.redirect:
            self.send_response(302)
            self.send_header("Location", home.redirect + self.path)
            self.end_headers()
            return
        code, reply = self.reply(self.path.removeprefix("/api/"), body)
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            code, reply = 401, None
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode() if reply is not None else b"401: Unauthorized")

    do_GET = do_POST = do_DELETE = answer

    def reply(self, path, body):
        home = self.server
        if path == "config":
            return 200, dict(location_name="My home", version="2026.12")
        if path == "states":
            return 200, list(home.devices.values())
        if path.startswith("states/"):
            found = home.devices.get(path[7:])
            return (200, found) if found else (404, dict(message="Entity not found."))
        if path.startswith("services/"):
            # As the real one does: answered at once, and the state follows.
            one = home.devices[body["entity_id"]]
            state = "on" if path.endswith("turn_on") else "off"
            threading.Timer(home.delay, one.update, [dict(state=state)]).start()
            return 200, []
        if path.startswith("config/automation/config/"):
            name = path.rsplit("/", 1)[1]
            if self.command == "GET":
                return (200, home.automations[name]) if name in home.automations else (404, dict(message="Resource not found"))
            if self.command == "DELETE":
                home.automations.pop(name)
            elif "trigger" not in body:
                return 400, dict(message="Message malformed: required key not provided @ data['trigger']")
            else:
                home.automations[name] = body
            return 200, dict(result="ok")
        return 404, dict(message="?")

    def log_message(self, *args):
        pass


def stand_in(case):
    made = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    made.delay = 0
    made.seen, made.redirect, made.automations = [], "", {"1": dict(alias="Old", trigger=[])}
    made.devices = {
        one["entity_id"]: one
        for one in (
            entity("light.desk", "off", friendly_name="Desk lamp", brightness=None, entity_picture="/secret?token=1"),
            entity("sensor.hall", "21.5", friendly_name="Hall", unit_of_measurement="°C"),
            entity("lock.front", "locked", friendly_name="Front door"),
            entity("person.me", "home", friendly_name="Me", latitude=54.1, longitude=25.2),
            entity("automation.night", "on", friendly_name="Night", id="1"),
        )
    }
    made.url = f"http://127.0.0.1:{made.server_port}"
    threading.Thread(target=made.serve_forever, daemon=True).start()
    case.addCleanup(made.server_close)
    case.addCleanup(made.shutdown)
    return made


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ha = stand_in(self)
        self.home = Home(self.folder)

    def connect(self, desktops=None, **devices):
        chosen = {name.replace("__", "."): level for name, level in devices.items()}
        return self.home.configure(
            dict(url=self.ha.url, token=TOKEN, devices=chosen, desktops=desktops or {}), {"main", "other"}
        )

    def desk(self, op, desktop="main", **body):
        return self.home.from_desktop(desktop, dict(body, op=op))


class Connection(Base):
    def test_the_token_is_tried_first_kept_privately_and_goes_to_one_address(self):
        for bad in (dict(token="x" * 30), dict(url="http://127.0.0.1:9")):
            with self.assertRaises(ValueError):
                self.home.configure(dict(dict(url=self.ha.url, token=TOKEN), **bad))
        self.assertFalse(self.home.path.exists())
        shown = self.connect(light__desk="switch")
        self.assertEqual((shown["connected"], shown["name"]), (True, "My home"))
        self.assertNotIn(TOKEN, str(shown))
        self.assertEqual(stat.S_IMODE(os.stat(self.home.path).st_mode), 0o600)
        # Kept over a restart, and choices stay when only the connection is saved.
        self.home = Home(self.folder)
        self.assertEqual(self.home.configure(dict(url=self.ha.url))["devices"], {"light.desk": "switch"})
        other = stand_in(self)
        with self.assertRaisesRegex(ValueError, "access token"):
            self.home.configure(dict(url=other.url))
        self.ha.redirect = other.url
        with self.assertRaisesRegex(ValueError, "302"):
            self.home.everything()
        self.assertEqual(other.seen, [])
        self.home.disconnect()
        self.assertFalse(self.home.path.exists())

    def test_settings_are_read_strictly(self):
        for bad in (
            dict(url="ftp://a.example"), dict(url="http://me:pw@a.example"), dict(url="http://a.example/?x"), dict(url=5),
            dict(token="short"), dict(token="has space in the middle"), dict(devices={"light.desk": "all"}),
            dict(devices={"light.desk": "setup"}), dict(devices={"../x": "read"}), dict(devices=["light.desk"]),
            dict(devices={"sensor.hall": "switch"}), dict(desktops={"stranger": "read"}), dict(desktops={"main": "admin"}),
        ):  # fmt: skip
            with self.subTest(bad), self.assertRaises(ValueError):
                self.home.configure(dict(dict(url=self.ha.url, token=TOKEN, devices={}, desktops={}), **bad), {"main"})

    def test_only_what_gives_more_takes_the_password(self):
        self.assertTrue(self.home.raises(dict(url=self.ha.url)))
        self.connect(dict(main="switch"), light__desk="read", sensor__hall="read")
        same = dict(url=self.ha.url, devices={"light.desk": "read"}, desktops={"main": "read"})
        self.assertFalse(self.home.raises(same))
        for more in (
            dict(token=TOKEN), dict(url="http://b.example"), dict(devices={"light.desk": "switch"}),
            dict(devices={"lock.front": "read"}), dict(desktops={"main": "setup"}), dict(desktops={"other": "read"}),
        ):  # fmt: skip
            self.assertTrue(self.home.raises(dict(same, **more)), more)

    def test_a_person_sees_everything_with_a_word_of_warning(self):
        self.connect()
        found = {one["device"]: one for one in self.home.everything()["devices"]}
        self.assertEqual(len(found), 5)
        self.assertIn("way into", found["lock.front"]["risk"])
        self.assertEqual((found["sensor.hall"]["switch"], found["light.desk"]["risk"]), (False, ""))
        self.assertIn("way into", homeassistant.risky("cover.x", dict(device_class="garage")))
        self.assertEqual(homeassistant.risky("cover.x", dict(device_class="blind")), "")


class Meanwhile(Base):
    def test_a_save_under_way_does_not_undo_what_was_taken_meanwhile(self):
        self.connect(dict(main="switch"), light__desk="switch")
        same = dict(url=self.ha.url, devices={"light.desk": "switch"}, desktops=dict(main="switch"))
        self.assertFalse(self.home.raises(same))
        ask = self.home.ask

        def meanwhile(*args, **more):
            self.home.choose("desktops", "main", "none", {"main"})
            return ask(*args, **more)

        with patch.object(self.home, "ask", meanwhile), self.assertRaises(PermissionError):
            self.home.configure(same, {"main"}, sure=False)
        self.assertEqual(self.home.saved["desktops"], {})
        with patch.object(self.home, "ask", meanwhile):
            self.home.configure(same, {"main"})
        self.assertEqual(self.home.saved["desktops"], dict(main="switch"))

    def test_what_a_device_says_cannot_take_over_a_terminal(self):
        entity = dict(entity_id="light.desk", state="on\x1b[2J", attributes=dict(friendly_name="Desk\x1b]0;x\x07", unit_of_measurement="\x9bW", options=["a\x1b"]))
        self.assertNotRegex(json.dumps(homeassistant.shown(entity), ensure_ascii=False), "[\x00-\x1f\x7f-\x9f]|\\\\u00")
        with patch.object(self.home, "states", return_value=[entity]):
            self.assertEqual(self.home.everything()["devices"][0]["name"], "Desk]0;x")


class Devices(Base):
    def test_only_chosen_devices_exist_and_without_what_is_private(self):
        with self.assertRaisesRegex(Refused, "not use"):
            self.desk("list")
        self.connect(dict(main="switch", other="read"), light__desk="switch", person__me="read")
        found = {one["device"]: one for one in self.desk("list")["devices"]}
        self.assertEqual(set(found), {"light.desk", "person.me"})
        self.assertEqual((found["light.desk"]["may"], found["person.me"]["may"]), ("switch", "read"))
        text = str(found)
        for secret in ("token=1", "54.1", "latitude"):
            self.assertNotIn(secret, text)
        self.assertEqual({one["may"] for one in self.desk("list", "other")["devices"]}, {"read"})
        # One that exists and one that does not are refused alike.
        said = []
        for device in ("lock.front", "lock.nothing"):
            with self.assertRaises(Refused) as caught:
                self.desk("get", device=device)
            said.append(str(caught.exception).replace(device, "X"))
        self.assertEqual(said[0], said[1])
        self.assertFalse(any("lock" in path for _, path, _ in self.ha.seen))

    def test_switching_is_held_to_the_device_the_desktop_and_the_action(self):
        self.connect(dict(main="switch", other="read"), light__desk="switch", person__me="read", lock__front="read")
        done = self.desk("set", device="light.desk", action="on", values=dict(brightness="40", color="#ff8000"))
        self.assertEqual(done["state"], "on")
        self.assertEqual(
            [one for one in self.ha.seen if one[0] == "POST"][-1],
            ("POST", "/api/services/light/turn_on", dict(entity_id="light.desk", brightness_pct=40, rgb_color=[255, 128, 0])),
        )
        count = len([one for one in self.ha.seen if one[0] == "POST"])
        for desktop, device, action, values in (
            ("other", "light.desk", "on", {}), ("main", "lock.front", "unlock", {}), ("main", "switch.none", "on", {}),
        ):  # fmt: skip
            with self.assertRaises(Refused):
                self.desk("set", desktop, device=device, action=action, values=values)
        for action, values in (
            ("explode", {}), ("on", dict(brightness=101)), ("on", dict(brightness="nan")), ("on", dict(entity_id="lock.front")),
            ("on", dict(color="red")), ("off", dict(brightness=1)), ("on", []), ("on", dict(brightness=True)), (None, {}),
        ):  # fmt: skip
            with self.subTest(action=action, values=values), self.assertRaises(ValueError):
                self.desk("set", device="light.desk", action=action, values=values)
        self.assertEqual(len([one for one in self.ha.seen if one[0] == "POST"]), count)

    def test_the_answer_has_the_state_after_the_action(self):
        self.connect(dict(main="switch"), light__desk="switch")
        self.ha.delay = 0.4
        self.assertEqual(self.desk("set", device="light.desk", action="on")["state"], "on")
        # One that changes nothing is not waited for without end.
        waits = []
        self.home.sleep = waits.append
        self.assertEqual(self.desk("set", device="light.desk", action="on")["state"], "on")
        self.assertEqual(len(waits), homeassistant.SETTLE)

    def test_every_action_builds_a_call_and_names_what_it_needs(self):
        good = dict(
            brightness=1, kelvin=3000, color="#000000", temperature="21.5", mode="heat", position=5, speed=5, volume=50,
            value=-3, option="Two words",
        )  # fmt: skip
        for kind, actions in homeassistant.ACTIONS.items():
            for action, (name, needed, possible) in actions.items():
                path, body = homeassistant.service(kind + ".x", action, {k: good[k] for k in (*needed, *possible)})
                self.assertEqual(path, f"services/{kind}/{name}")
                self.assertEqual(len(body), 1 + len(needed) + len(possible))
                if needed:
                    with self.assertRaisesRegex(ValueError, needed[0]):
                        homeassistant.service(kind + ".x", action, {})
        self.assertEqual(homeassistant.service("media_player.x", "volume", dict(volume=100))[1]["volume_level"], 1.0)
        self.assertEqual(homeassistant.service("climate.x", "set", dict(temperature="21.5"))[1]["temperature"], 21.5)

    def test_a_loop_cannot_wear_out_a_relay(self):
        clock = [0.0]
        self.home.now = lambda: clock[0]
        self.home.sleep = lambda seconds: None
        self.connect(dict(main="switch"), light__desk="switch")
        for _ in range(homeassistant.PACE):
            self.desk("set", device="light.desk", action="toggle")
        with self.assertRaises(TooMany):
            self.desk("set", device="light.desk", action="toggle")
        clock[0] = 61
        self.desk("set", device="light.desk", action="toggle")
        self.home.forget("main")
        self.assertIsNone(Home(self.folder).allows("main"))


class Setup(Base):
    def test_only_a_desktop_with_that_level_changes_the_setup(self):
        self.connect(dict(main="switch"), light__desk="switch")
        for op in homeassistant.SETUP_OPS:
            with self.assertRaisesRegex(Refused, "setup"):
                self.desk(op, kind="automation", id="1", method="GET", path="states", message=dict(type="x"))

    def test_an_automation_is_changed_with_a_way_back(self):
        self.connect(dict(main="setup"))
        self.assertEqual([one["id"] for one in self.desk("setup-list", kind="automation")["items"]], ["1"])
        self.assertEqual(self.desk("setup-get", kind="automation", id="1")["config"]["alias"], "Old")
        done = self.desk("setup-save", kind="automation", id="1", config=dict(alias="New", trigger=[]))
        self.assertEqual((done["new"], self.ha.automations["1"]["alias"]), (False, "New"))
        self.desk("setup-restore", number=done["undo"])
        self.assertEqual(self.ha.automations["1"]["alias"], "Old")
        gone = self.desk("setup-remove", kind="automation", id="1")
        self.assertEqual(self.ha.automations, {})
        self.desk("setup-restore", number=gone["undo"])
        self.assertEqual(self.ha.automations["1"]["alias"], "Old")
        # A new one is undone by removing it.
        new = self.desk("setup-save", kind="automation", config=dict(alias="Mine", trigger=[]))
        self.assertTrue(new["new"])
        self.assertTrue(self.desk("setup-restore", number=new["undo"])["removed"])
        self.assertEqual(set(self.ha.automations), {"1"})
        with self.assertRaisesRegex(ValueError, "required key"):
            self.desk("setup-save", kind="automation", id="1", config=dict(alias="Broken"))
        for bad in (dict(kind="user"), dict(id="../../x"), dict(id="1/2")):
            with self.assertRaises(ValueError):
                self.desk("setup-get", **dict(dict(kind="automation", id="1"), **bad))
        self.assertEqual(stat.S_IMODE(os.stat(self.home.past).st_mode), 0o600)

    def test_users_tokens_and_add_ons_stay_out_of_reach(self):
        self.connect(dict(main="setup"))
        self.assertEqual(self.desk("api", method="GET", path="/api/config")["result"]["location_name"], "My home")
        before = len(self.ha.seen)
        for path in ("hassio/addons", "HASSIO/x", "services/hassio/host_shutdown", "auth/x", "onboarding/users"):
            with self.subTest(path), self.assertRaises(Refused):
                self.desk("api", method="POST", path=path)
        for path in ("../auth/token", "states/../hassio/x", "states//x", "%68assio/x", "config#x", "a b", "", None, "hassio%2Fx", "x\\y"):
            with self.subTest(path), self.assertRaises((ValueError, Refused)):
                self.desk("api", method="GET", path=path)
        with self.assertRaises(ValueError):
            self.desk("api", method="PATCH", path="states")
        for message in (
            dict(type="auth/long_lived_access_token"), dict(type="config/auth/create"), dict(type="supervisor/api"),
            dict(type="hassio/update"), dict(type="call_service", domain="Hassio", service="addon_start"),
        ):  # fmt: skip
            with self.subTest(message), self.assertRaises(Refused):
                self.desk("page", message=message)
        for message in (None, [], dict(), dict(type=5), dict(type="subscribe_events"), dict(type="X Y")):
            with self.subTest(message), self.assertRaises(ValueError):
                self.desk("page", message=message)
        self.assertEqual(len(self.ha.seen), before)

    def test_a_command_of_its_pages_goes_over_the_websocket(self):
        seen = []

        def talk(ws):
            ws.send(json.dumps(dict(type="auth_required")))
            good = json.loads(ws.recv()) == dict(type="auth", access_token=TOKEN)
            ws.send(json.dumps(dict(type="auth_ok" if good else "auth_invalid")))
            if good:
                seen.append(json.loads(ws.recv()))
                ws.send(json.dumps(dict(id=9, type="event")))
                bad = seen[-1]["type"] == "bad"
                ws.send(json.dumps(dict(id=1, type="result", success=not bad, result=[1], error=dict(message="Unknown"))))

        with serve(talk, "127.0.0.1", 0) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{server.socket.getsockname()[1]}"
            self.assertEqual(homeassistant.command(url, TOKEN, dict(type="config/area_registry/list", id=7)), [1])
            self.assertEqual(seen[0], dict(type="config/area_registry/list", id=1))
            with self.assertRaisesRegex(ValueError, "Unknown"):
                homeassistant.command(url, TOKEN, dict(type="bad"))
            with self.assertRaisesRegex(ValueError, "token"):
                homeassistant.command(url, "wrong", dict(type="x"))
            server.shutdown()
        with self.assertRaisesRegex(ValueError, "reached"):
            homeassistant.command("http://127.0.0.1:9", TOKEN, dict(type="x"))

    def test_an_answer_that_is_too_long_is_refused_and_not_cut(self):
        self.connect(dict(main="setup"))
        with patch.object(homeassistant, "REPLY", 50), self.assertRaisesRegex(ValueError, "too long"):
            self.desk("api", method="GET", path="states")


class Command(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("home_tool", ROOT / "deploy/container/home.py")
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)

    def run_tool(self, reply, *args):
        asked, said = [], []
        with (
            patch.object(self.tool, "ask", lambda body: asked.append(body) or reply),
            patch("builtins.print", lambda *a, **k: said.append(" ".join(map(str, a)))),
        ):
            self.tool.main(args)
        return asked[0], "\n".join(said)

    def test_what_is_typed_becomes_a_request(self):
        lamp = dict(device="light.desk", name="Desk lamp", state="on", may="switch")
        asked, said = self.run_tool(lamp, "set", "light.desk", "on", "brightness=40")
        self.assertEqual(asked, dict(op="set", device="light.desk", action="on", values=dict(brightness="40")))
        self.assertIn("Desk lamp", said)
        hall = dict(device="sensor.hall", name="Hall", state="21", unit_of_measurement="°C", may="read")
        _, said = self.run_tool(dict(devices=[lamp, hall]), "list", "HALL")
        self.assertNotIn("Desk", said)
        self.assertIn("21 °C", said)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.json"
            path.write_text('{"alias": "x"}')
            asked, said = self.run_tool(dict(id="5", new=True, removed=False, undo=3), "setup", "save", "automation", str(path))
        self.assertEqual((asked["op"], asked["config"], asked["id"]), ("setup-save", dict(alias="x"), None))
        self.assertIn("restore 3", said)
        asked, _ = self.run_tool(dict(result=[]), "api", "GET", "states")
        self.assertEqual(asked, dict(op="api", method="GET", path="states", body=None))
        asked, _ = self.run_tool(dict(result=[]), "page", '{"type": "lovelace/config"}')
        self.assertEqual(asked["message"], dict(type="lovelace/config"))

    def test_choices_are_asked_for_by_name(self):
        asked, _ = self.run_tool({}, "choose", "light.desk", "switch")
        self.assertEqual(asked, dict(op="choose", what="devices", name="light.desk", level="switch"))
        asked, _ = self.run_tool({}, "allow", "main", "setup")
        self.assertEqual((asked["what"], asked["level"]), ("desktops", "setup"))

    def test_its_help_names_every_kind_of_device(self):
        for kind in homeassistant.ACTIONS:
            self.assertIn(kind, self.tool.MORE)


class Dashboard(test_desktops.DesktopIntegration):
    """Through the API and the desktop's own channel."""

    def test_a_person_chooses_and_a_desktop_uses(self):
        ha = stand_in(self)
        values = dict(op="configure", url=ha.url, token=TOKEN, devices={"light.desk": "switch"}, desktops=dict(main="switch"))
        self.post("homeassistant", values, 403, self.op)
        self.post("homeassistant", values, 428)
        shown = self.post("homeassistant", dict(values, authorize=self.creds["password"])).json()
        self.assertTrue(shown["connected"])
        for text in (str(shown), self.c.get("/api/settings").text, self.c.get("/api/state").text):
            self.assertNotIn(TOKEN, text)
        self.assertEqual(len(self.post("homeassistant", dict(op="devices")).json()["devices"]), 5)
        self.assertIn("main", self.app.state.control.changed())
        done = self.control("main", op="home", body=dict(op="set", device="light.desk", action="on"))
        self.assertEqual((done["status"], done["data"]["state"]), (200, "on"), done)
        self.assertEqual(self.control("main", op="home", body=dict(op="get", device="lock.front"))["status"], 403)
        self.assertEqual(self.control("main", op="home", body=dict(op="setup-get", kind="automation", id="1"))["status"], 403)
        self.assertEqual(self.control("main", op="home", body=dict(op="set", device="light.desk", action="x"))["status"], 400)
        self.assertEqual(self.control("main", op="home", body=None)["status"], 400)
        log = [one["action"] for one in self.app.state.control.recent()]
        self.assertIn("home set light.desk on", log)
        self.assertFalse(any("home get" in one for one in log))
        for op in (dict(op="everything"), dict(op="choose", what="devices", name="lock.front", level="switch")):
            self.assertEqual(self.control("main", op="home", body=op)["status"], 403)
        # Taking away needs no password, and full administration of a desktop chooses nothing.
        self.post("homeassistant", dict(op="configure", url=ha.url, devices={}, desktops={}))
        self.assertEqual(self.control("main", op="home", body=dict(op="list"))["status"], 403)
        main = self.d.items["main"]
        self.post("desktops", dict(
            op="edit", id="main", name=main["name"], access=main["access"],
            options=dict(main["options"], control="admin"), authorize=self.creds["password"],
        ))  # fmt: skip
        self.assertEqual(self.control("main", method="POST", action="homeassistant", body=values)["status"], 403)
        choose = dict(op="choose", what="desktops", name="main", level="switch")
        self.assertEqual(self.control("main", op="home", body=choose)["status"], 403)
        # The Development level can do anything, by design: also this, and all of it is in the log.
        self.post("desktops", dict(
            op="edit", id="main", name=main["name"], access=main["access"],
            options=dict(main["options"], control="development"), authorize=self.creds["password"],
        ))  # fmt: skip
        self.assertEqual(len(self.control("main", op="home", body=dict(op="everything"))["data"]["devices"]), 5)
        self.assertEqual(self.control("main", op="home", body=choose)["status"], 200)
        lamp = dict(op="choose", what="devices", name="light.desk", level="switch")
        self.assertEqual(self.control("main", op="home", body=lamp)["status"], 200)
        self.assertEqual(self.control("main", op="home", body=dict(op="set", device="light.desk", action="off"))["data"]["state"], "off")
        shown = self.c.get("/api/settings").json()["homeassistant"]
        self.assertEqual((shown["devices"], shown["desktops"]), ({"light.desk": "switch"}, {"main": "switch"}))
        self.assertIn("home choose light.desk switch", [one["action"] for one in self.app.state.control.recent()])
        for bad in (dict(level="all"), dict(name="../x"), dict(name="sensor.hall"), dict(what="token"), dict(name=None),
                    dict(level="setup"), dict(what="desktops", name="stranger")):  # fmt: skip
            self.assertEqual(self.control("main", op="home", body=dict(lamp, **bad))["status"], 400, bad)
        self.assertEqual(self.control("main", op="home", body=dict(lamp, level="none"))["data"]["chosen"], {})
        # It can move the connection as a person can, and does not learn the token either.
        moved = self.control("main", method="POST", action="homeassistant", body=values)
        self.assertEqual(moved["status"], 200)
        self.assertNotIn(TOKEN, str(moved))


for name in dir(test_desktops.DesktopIntegration):
    if name.startswith("test_"):
        # Only its set-up is wanted here, not its tests again.
        setattr(Dashboard, name, None)


class Manifest(unittest.TestCase):
    def test_an_app_names_each_device(self):
        good = dict(use="home.switch", device="light.desk", reason="Blink")
        self.assertEqual(app_spec.permissions([good])[0]["device"], "light.desk")
        self.assertTrue(app_spec.high_risk(good))
        for bad in ("light", "light.*", "../x", "", None, "Light.desk"):
            with self.subTest(bad), self.assertRaises(ValueError):
                app_spec.permissions([dict(good, device=bad)])


if __name__ == "__main__":
    unittest.main()
