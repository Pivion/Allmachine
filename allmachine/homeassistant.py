"""Home Assistant for agents and cloud apps: what a person chose of it, and no more.

An administrator connects one Home Assistant with an access token and says of
each device whether it may be read or switched. Such a token can do everything
its user can, and Home Assistant has no way to limit it, so the limits are
here: a device nobody chose does not exist for a desktop or an app, only the
actions in ACTIONS can be asked for, and only the details in SHOWN are passed
on. The one exception is a desktop that may change the setup: automations,
dashboards and the like reach every device, so for it these limits do not
hold. Users, tokens and add-ons stay out of its reach. The token stays in the dashboard's data folder and is in no reply, log or
desktop.

A cloud desktop asks over its own control channel, a cloud app over its own
as well, so whose request it is is known.
"""

import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .common import printable

LEVELS = ("read", "switch", "setup")
# What the setup level changes with a copy of the version before.
KINDS = ("automation", "script", "scene")
KEPT = 100  # earlier versions
REPLY = 3_500_000  # characters one answer to a desktop may have
# Users and their tokens, and add-ons, which run programs on that computer.
CLOSED = ("auth", "config/auth", "hassio", "supervisor", "onboarding", "services/hassio")
DEVICE = re.compile(r"[a-z0-9_]{1,64}\.[a-z0-9_]{1,190}")
CHOSEN = 2000  # devices that can be chosen
SETTLE = 8  # looks for the new state, a quarter of a second apart
PACE = 30  # actions one desktop or app may take in a minute
ANSWER = 32 * 1024 * 1024

# What each value is called at Home Assistant, and what it may be.
VALUES = dict(
    brightness=("brightness_pct", 0, 100),
    kelvin=("color_temp_kelvin", 1000, 12000),
    color=("rgb_color", "#rrggbb"),
    temperature=("temperature", -50, 300),
    mode=("hvac_mode", r"[a-z_]{1,32}"),
    position=("position", 0, 100),
    speed=("percentage", 0, 100),
    volume=("volume_level", 0, 100),
    value=("value", -1e9, 1e9),
    option=("option", r"[^\x00-\x1f\x7f]{1,255}"),
)
PLAIN = dict(on=("turn_on", (), ()), off=("turn_off", (), ()), toggle=("toggle", (), ()))
# For each kind of device its actions: the service, the values it needs and
# the ones it can have. Nothing else of Home Assistant can be called.
ACTIONS = dict(
    light=dict(PLAIN, on=("turn_on", (), ("brightness", "kelvin", "color"))),
    switch=PLAIN,
    input_boolean=PLAIN,
    siren=PLAIN,
    humidifier=PLAIN,
    fan=dict(PLAIN, on=("turn_on", (), ("speed",))),
    automation=dict(on=PLAIN["on"], off=PLAIN["off"], run=("trigger", (), ())),
    script=dict(run=("turn_on", (), ()), stop=("turn_off", (), ())),
    scene=dict(run=("turn_on", (), ())),
    button=dict(press=("press", (), ())),
    input_button=dict(press=("press", (), ())),
    cover=dict(
        open=("open_cover", (), ()), close=("close_cover", (), ()), stop=("stop_cover", (), ()),
        move=("set_cover_position", ("position",), ()),
    ),
    valve=dict(open=("open_valve", (), ()), close=("close_valve", (), ())),
    lock=dict(lock=("lock", (), ()), unlock=("unlock", (), ())),
    climate=dict(
        on=PLAIN["on"], off=PLAIN["off"], set=("set_temperature", ("temperature",), ("mode",)),
        mode=("set_hvac_mode", ("mode",), ()),
    ),
    media_player=dict(
        on=PLAIN["on"], off=PLAIN["off"], play=("media_play", (), ()), pause=("media_pause", (), ()),
        next=("media_next_track", (), ()), volume=("volume_set", ("volume",), ()),
    ),
    number=dict(set=("set_value", ("value",), ())),
    input_number=dict(set=("set_value", ("value",), ())),
    select=dict(choose=("select_option", ("option",), ())),
    input_select=dict(choose=("select_option", ("option",), ())),
    vacuum=dict(start=("start", (), ()), stop=("stop", (), ()), home=("return_to_base", (), ())),
    alarm_control_panel={
        "arm-home": ("alarm_arm_home", (), ()), "arm-away": ("alarm_arm_away", (), ()),
        "disarm": ("alarm_disarm", (), ()),
    },
)  # fmt: skip
# Details beside the state. Others can hold addresses, places or keys: a camera
# has the token to its picture there.
SHOWN = (
    "unit_of_measurement device_class brightness color_temp_kelvin rgb_color temperature current_temperature "
    "current_humidity humidity hvac_modes hvac_action percentage current_position volume_level media_title "
    "options min max step battery_level"
).split()


SETUP_OPS = frozenset("setup-list setup-get setup-save setup-remove setup-history setup-restore api page".split())


class Refused(Exception):
    """Not allowed, with a reason a person understands."""


class TooMany(ValueError):
    pass


class Stay(HTTPRedirectHandler):
    """A redirect would carry the token to an address nobody chose."""

    def redirect_request(self, *args):
        return None


def ask(url, token, path, body=None, method=None):
    """One request to Home Assistant. Raises ValueError with a reason, KeyError for 404."""
    request = Request(
        url + "/api/" + path,
        None if body is None else json.dumps(body).encode(),
        {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method=method,
    )
    try:
        with build_opener(Stay).open(request, timeout=10) as answer:
            raw = answer.read(ANSWER + 1)
        if len(raw) > ANSWER:
            raise ValueError("Home Assistant answered with too much.")
        return json.loads(raw)
    except HTTPError as exc:
        if exc.code == 404:
            raise KeyError(path) from None
        try:
            said = str(json.loads(exc.read(65536))["message"])[:600]
        except (OSError, ValueError, KeyError, TypeError):
            said = "The device may not support it."
        reason = {
            400: "Home Assistant did not accept this. " + said,
            401: "Home Assistant does not know this token.",
            403: "Home Assistant refuses this server. Look at its IP bans.",
        }.get(exc.code, f"Home Assistant answered {exc.code}.")
        raise ValueError(reason) from None
    except json.JSONDecodeError:
        raise ValueError("The address answered, but not like Home Assistant.") from None
    except (URLError, OSError) as exc:
        why = getattr(exc, "reason", exc)
        raise ValueError(f"Home Assistant cannot be reached: {str(why)[:120]}") from None


def command(url, token, message):
    """One command over Home Assistant's WebSocket, which has what its pages use."""
    from websockets.exceptions import WebSocketException

    from .wire import dial

    try:
        with dial("ws" + url[4:] + "/api/websocket", max_size=ANSWER, proxy=None) as ws:
            if json.loads(ws.recv(timeout=10)).get("type") != "auth_required":
                raise ValueError("The address answered, but not like Home Assistant.")
            ws.send(json.dumps(dict(type="auth", access_token=token)))
            if json.loads(ws.recv(timeout=10)).get("type") != "auth_ok":
                raise ValueError("Home Assistant does not know this token.")
            ws.send(json.dumps(dict(message, id=1)))
            until = time.monotonic() + 20
            while time.monotonic() < until:
                answer = json.loads(ws.recv(timeout=20))
                if answer.get("id") == 1 and answer.get("type") == "result":
                    if answer.get("success"):
                        return answer.get("result")
                    said = (answer.get("error") or {}).get("message")
                    raise ValueError("Home Assistant did not accept this. " + str(said or "")[:600])
    except (OSError, WebSocketException) as exc:
        raise ValueError(f"Home Assistant cannot be reached: {str(exc)[:120]}") from None
    raise ValueError("Home Assistant did not answer in time.")


def closed(name):
    """Whether a path or a command leads to users, tokens or add-ons."""
    return any(name == one or re.match(re.escape(one) + r"[/_?]", name) for one in CLOSED)


def address(value):
    """The address of a Home Assistant, as an administrator writes it."""
    wrong = "Give the address of your Home Assistant, such as http://192.168.1.20:8123."
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{8,300}", value.strip()):
        raise ValueError(wrong)
    value = value.strip().rstrip("/")
    try:
        parts = urlsplit(value)
        good = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:
        good = False
    if not good or parts.username is not None or parts.query or parts.fragment:
        raise ValueError(wrong)
    return value


def risky(device, details=None):
    """Why switching this one deserves a second thought, or an empty text."""
    kind = device.split(".")[0]
    door = (details or {}).get("device_class") in ("garage", "door", "gate")
    if kind == "lock" or kind == "cover" and door:
        return "Opens the way into your home."
    if kind == "alarm_control_panel":
        return "Can switch your alarm off."
    if kind == "valve":
        return "Can turn water or gas on."
    if kind in ("script", "automation", "scene"):
        return "Does whatever it was made to do, with devices that are not chosen here too."
    return ""


def shown(entity):
    """One device as a desktop or an app sees it."""
    details = entity.get("attributes") or {}
    result = dict(
        device=entity["entity_id"],
        name=printable(str(details.get("friendly_name") or entity["entity_id"]))[:200],
        state=printable(str(entity.get("state")))[:255],
    )
    kept = {name: printable(details[name]) for name in SHOWN if details.get(name) is not None}
    if len(json.dumps(kept)) <= 8000:
        result.update(kept)
    return result


def service(device, action, values):
    """What to call for an action, with its values checked: (path, body)."""
    kind = device.split(".")[0]
    known = ACTIONS.get(kind)
    if not known:
        raise ValueError(f"A {kind} can only be read.")
    if action not in known:
        raise ValueError(f"A {kind} can: {', '.join(known)}.")
    if not isinstance(values, dict):
        raise ValueError("Give values as NAME=VALUE.")
    name, needed, possible = known[action]
    body = {"entity_id": device}
    for key in needed:
        if key not in values:
            raise ValueError(f"{action} needs {key}=VALUE.")
    for key, value in values.items():
        if key not in (*needed, *possible):
            allowed = ", ".join((*needed, *possible)) or "no values"
            raise ValueError(f"{action} of a {kind} takes {allowed}.")
        field, *limits = VALUES[key]
        if key == "color":
            if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise ValueError("color is written like #ff8800.")
            body[field] = [int(value[i : i + 2], 16) for i in (1, 3, 5)]
        elif len(limits) == 1:
            if not isinstance(value, str) or not re.fullmatch(limits[0], value):
                raise ValueError(f"That is no {key}.")
            body[field] = value
        else:
            low, high = limits
            try:
                number = float(value) if type(value) in (int, float, str) else None
            except ValueError:
                number = None
            if number is None or not low <= number <= high:
                raise ValueError(f"{key} is a number from {low:g} to {high:g}.")
            number = number / 100 if key == "volume" else number
            body[field] = int(number) if number == int(number) and key != "volume" else number
    return f"services/{kind}/{name}", body


class Home:
    def __init__(self, folder, ask=ask, command=command, now=time.monotonic, sleep=time.sleep):
        self.path = Path(folder) / "homeassistant.json"
        self.past = Path(folder) / "homeassistant-history.json"
        self.ask, self.command, self.now, self.sleep = ask, command, now, sleep
        self.lock = threading.Lock()
        self.error = ""
        self.recent = {}
        try:
            self.saved = json.loads(self.path.read_text())
            self.saved["url"], self.saved["token"], self.saved["devices"], self.saved["desktops"]
        except (OSError, ValueError, KeyError, TypeError):
            self.saved = {}

    # Settings, for administrators on the dashboard.

    @staticmethod
    def write(path, value):
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(value, out)
        tmp.replace(path)

    def save(self, saved):
        self.write(self.path, saved)
        self.saved = saved

    def public(self):
        """Everything except the token."""
        saved = self.saved
        return dict(
            connected=bool(saved),
            url=saved.get("url", ""),
            name=saved.get("name", ""),
            devices=saved.get("devices", {}),
            desktops=saved.get("desktops", {}),
            error=self.error,
        )

    @staticmethod
    def levels(value, known, levels=LEVELS):
        if (
            not isinstance(value, dict)
            or len(value) > CHOSEN
            or not all(isinstance(key, str) and known(key) and level in levels for key, level in value.items())
        ):
            raise ValueError("Choose from what is listed.")
        return dict(value)

    def raises(self, body):
        """Whether a change lets somebody do more, which takes the password."""
        if not self.saved or body.get("token") or body.get("url") != self.saved["url"]:
            return True
        for name in ("devices", "desktops"):
            before, after = self.saved[name], body.get(name)
            if not isinstance(after, dict):
                continue
            for key, level in after.items():
                if key not in before or level in LEVELS and LEVELS.index(level) > LEVELS.index(before[key]):
                    return True
        return False

    def configure(self, body, desktops=(), sure=True):
        """Save the settings. sure: a person confirmed that somebody may do more."""
        url, token = address(body.get("url")), body.get("token") or ""
        if not token:
            # The stored one was given for the stored address, and goes to no other.
            token = self.saved.get("token", "") if url == self.saved.get("url") else ""
            if not token:
                raise ValueError("Give a long-lived access token of Home Assistant.")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._-]{20,2048}", token):
            raise ValueError("That is not an access token of Home Assistant.")
        devices = self.levels(body.get("devices", self.saved.get("devices", {})), DEVICE.fullmatch, LEVELS[:2])
        for device, level in devices.items():
            if level == "switch" and device.split(".")[0] not in ACTIONS:
                raise ValueError(f"{device} can only be read.")
        chosen = self.levels(body.get("desktops", self.saved.get("desktops", {})), lambda key: key in desktops)
        # Asked before it is kept, so that a wrong address or token is never stored.
        try:
            about = self.ask(url, token, "config")
            name = str(about["location_name"])[:100]
        except (KeyError, TypeError):
            raise ValueError("The address answered, but not like Home Assistant.") from None
        with self.lock:
            if not sure and self.raises(body):
                # While it was asked, somebody took back what this would give again.
                raise PermissionError()
            if "devices" not in body:
                devices = self.saved.get("devices", {})
            if "desktops" not in body:
                chosen = self.saved.get("desktops", {})
            self.save(dict(url=url, token=token, name=name, devices=devices, desktops=chosen))
            self.error = ""
        return self.public()

    def choose(self, what, name, level, desktops):
        """Change one choice, for a desktop at the Development level, which may do anything."""
        if what not in ("devices", "desktops") or not isinstance(name, str):
            raise ValueError("Choose a device or a desktop.")
        with self.lock:
            if not self.saved:
                raise Refused("Home Assistant is not connected.")
            chosen = dict(self.saved[what])
            if level == "none":
                chosen.pop(name, None)
            else:
                chosen[name] = level
                if what == "devices":
                    chosen = self.levels(chosen, DEVICE.fullmatch, LEVELS[:2])
                    if level == "switch" and name.split(".")[0] not in ACTIONS:
                        raise ValueError(f"{name} can only be read.")
                else:
                    chosen = self.levels(chosen, lambda key: key in desktops or key in self.saved[what])
            self.save(dict(self.saved, **{what: chosen}))
        return dict(chosen=chosen)

    def disconnect(self):
        with self.lock:
            self.path.unlink(missing_ok=True)
            self.past.unlink(missing_ok=True)
            self.saved, self.error = {}, ""
        return self.public()

    def forget(self, desktop):
        """Take from a deleted desktop what it was allowed."""
        with self.lock:
            if desktop in self.saved.get("desktops", {}):
                left = {k: v for k, v in self.saved["desktops"].items() if k != desktop}
                self.save(dict(self.saved, desktops=left))

    def everything(self):
        """All devices, for the page where a person chooses."""
        found = [
            dict(
                device=entity["entity_id"],
                name=printable(str((entity.get("attributes") or {}).get("friendly_name") or entity["entity_id"]))[:200],
                state=printable(str(entity.get("state")))[:60],
                switch=entity["entity_id"].split(".")[0] in ACTIONS,
                risk=risky(entity["entity_id"], entity.get("attributes")),
            )
            for entity in self.states()
        ]
        return dict(devices=sorted(found, key=lambda item: (item["device"].split(".")[0], item["name"].lower())))

    # Use

    def call(self, path, body=None, method=None, ws=None):
        saved = self.saved
        if not saved:
            raise Refused("Home Assistant is not connected.")
        try:
            if ws:
                result = self.command(saved["url"], saved["token"], ws)
            else:
                result = self.ask(saved["url"], saved["token"], path, body, method)
        except ValueError as exc:
            self.error = str(exc)
            raise
        self.error = ""
        return result

    def states(self):
        found = self.call("states")
        if not isinstance(found, list):
            raise ValueError("The address answered, but not like Home Assistant.")
        return [
            entity for entity in found
            if isinstance(entity, dict) and DEVICE.fullmatch(str(entity.get("entity_id")))
        ]  # fmt: skip

    def level(self, device):
        """What was chosen for a device: None, read or switch."""
        return self.saved.get("devices", {}).get(device) if self.saved and isinstance(device, str) else None

    def allows(self, desktop):
        """What a desktop may do: None, read or switch the chosen devices, or change the setup."""
        return self.saved.get("desktops", {}).get(desktop) if self.saved else None

    def read(self, device):
        if not self.level(device):
            # The same whether it exists or not: what was not chosen is not told.
            raise Refused(f"No device {str(device)[:100]} was chosen for use here.")
        try:
            return shown(self.call("states/" + device))
        except KeyError:
            raise ValueError(f"Home Assistant has no {device} any more.") from None

    def switch(self, sender, device, action, values):
        if self.level(device) != "switch":
            self.read(device)  # Says so when it cannot even be read.
            raise Refused(f"{device} may be read here, not switched.")
        path, body = service(device, action, values if values is not None else {})
        before = self.read(device)
        self.pace(sender)
        try:
            self.call(path, body)
        except KeyError:
            raise ValueError("Home Assistant does not know this action.") from None
        # It answers when the action was sent. The device reports a moment later.
        for _ in range(SETTLE):
            after = self.read(device)
            if after != before:
                break
            self.sleep(0.25)
        return after

    def pace(self, sender):
        with self.lock:
            now, done = self.now(), self.recent.setdefault(sender, deque())
            while done and now - done[0] > 60:
                done.popleft()
            if len(done) >= PACE:
                raise TooMany(f"{PACE} actions were taken within a minute. Wait a little.")
            done.append(now)

    # The setup, for desktops with that level

    def history(self):
        try:
            return json.loads(self.past.read_text())
        except (OSError, ValueError):
            return []

    def keep(self, desktop, kind, name, before):
        """Remember a version before it is changed. before is None for a new one."""
        with self.lock:
            past = self.history()
            number = past[-1]["number"] + 1 if past else 1
            past.append(dict(number=number, time=int(time.time()), desktop=desktop, kind=kind, id=name, before=before))
            self.write(self.past, past[-KEPT:])
        return number

    def current(self, kind, name):
        if kind not in KINDS:
            raise ValueError("Choose automation, script or scene.")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", name):
            raise ValueError("Give its ID, as list shows it.")
        try:
            return self.call(f"config/{kind}/config/{name}")
        except KeyError:
            return None

    def change(self, desktop, kind, name, config):
        """Write or, with None, remove one automation, script or scene."""
        before = self.current(kind, name)
        if config is None and before is None:
            raise ValueError(f"There is no {kind} with the ID {name} that can be changed here.")
        if config is not None and (not isinstance(config, dict) or len(json.dumps(config)) > 262144):
            raise ValueError("Give its configuration as one JSON object.")
        self.pace("desktop " + desktop)
        number = self.keep(desktop, kind, name, before)
        self.call(f"config/{kind}/config/{name}", config, "DELETE" if config is None else "POST")
        return dict(id=name, new=before is None, removed=config is None, undo=number)

    def setup(self, desktop, op, body):
        kind, name = body.get("kind"), body.get("id")
        if op == "setup-list":
            if kind not in KINDS:
                raise ValueError("Choose automation, script or scene.")
            return dict(
                items=[
                    dict(
                        # Without an ID it was written in a file by hand, and is out of reach.
                        id=entity["entity_id"].split(".")[1]
                        if kind == "script"
                        else (entity.get("attributes") or {}).get("id"),
                        device=entity["entity_id"],
                        name=(entity.get("attributes") or {}).get("friendly_name"),
                        state=entity.get("state"),
                    )
                    for entity in self.states()
                    if entity["entity_id"].startswith(kind + ".")
                ]
            )
        if op == "setup-get":
            found = self.current(kind, name)
            if found is None:
                raise ValueError(f"There is no {kind} with the ID {name} that can be changed here.")
            return dict(config=found)
        if op == "setup-save":
            return self.change(desktop, kind, name or str(int(time.time() * 1000)), body.get("config") or {})
        if op == "setup-remove":
            return self.change(desktop, kind, name, None)
        if op == "setup-history":
            return dict(items=[dict(one, before=None, new=one["before"] is None) for one in self.history()])
        if op == "setup-restore":
            one = next((one for one in self.history() if one["number"] == body.get("number")), None)
            if not one:
                raise ValueError("There is no such version. See history.")
            return self.change(desktop, one["kind"], one["id"], one["before"])
        if op == "api":
            return self.raw(desktop, body.get("method"), body.get("path"), body.get("body"))
        return self.page(desktop, body.get("message"))

    def raw(self, desktop, method, path, body):
        """A call of the REST API, except where it leads to users, tokens or add-ons."""
        if method not in ("GET", "POST", "DELETE"):
            raise ValueError("The method is GET, POST or DELETE.")
        path = path.strip("/").removeprefix("api/") if isinstance(path, str) else ""
        if (
            not re.fullmatch(r"[!-~]{1,1000}", path)
            or "\\" in path
            or "//" in path
            or "#" in path
            or "%" in path.split("?")[0]
            or any(part in (".", "..") for part in path.split("?")[0].split("/"))
        ):
            raise ValueError("Give a path of the API, such as states or services/light/turn_on.")
        if closed(unquote(path).lower()):
            raise Refused("Users, tokens and add-ons of Home Assistant cannot be reached from a desktop.")
        if method != "GET":
            self.pace("desktop " + desktop)
        try:
            return dict(result=self.call(path, {} if method == "POST" and body is None else body, method))
        except KeyError:
            raise ValueError("Home Assistant has nothing at this path.") from None

    def page(self, desktop, message):
        """A command that Home Assistant's own pages use: dashboards, helpers, areas, names."""
        kind = message.get("type") if isinstance(message, dict) else None
        if not isinstance(kind, str) or not re.fullmatch(r"[a-z0-9_/]{1,100}", kind) or len(json.dumps(message)) > 1048576:
            raise ValueError("Give one JSON object with a type, such as config/area_registry/list.")
        if closed(kind) or kind == "call_service" and str(message.get("domain")).strip().lower() == "hassio":
            raise Refused("Users, tokens and add-ons of Home Assistant cannot be reached from a desktop.")
        if kind.startswith("subscribe") or kind in ("render_template", "ping"):
            raise ValueError("Only commands with one answer can be used here.")
        self.pace("desktop " + desktop)
        return dict(result=self.call(None, ws=message))

    def from_desktop(self, desktop, body):
        result = self.answer(desktop, body)
        if len(json.dumps(result)) > REPLY:
            raise ValueError("The answer is too long. Ask for less.")
        return result

    def answer(self, desktop, body):
        level = self.allows(desktop)
        if not level:
            raise Refused(
                "This desktop may not use Home Assistant. An administrator allows it in the dashboard: Settings, Integrations, Home Assistant."
            )
        body = body if isinstance(body, dict) else {}
        op = body.get("op")
        if op == "list":
            return dict(
                devices=[
                    dict(shown(entity), may=min(self.level(entity["entity_id"]), level, key=LEVELS.index))
                    for entity in self.states()
                    if self.level(entity["entity_id"])
                ]
            )
        if op == "get":
            return self.read(body.get("device"))
        if op == "set":
            if level == "read":
                raise Refused("This desktop may read devices, not switch them.")
            return self.switch("desktop " + desktop, body.get("device"), body.get("action"), body.get("values"))
        if op in SETUP_OPS:
            if level != "setup":
                raise Refused("This desktop may not change the setup of Home Assistant.")
            return self.setup(desktop, op, body)
        raise ValueError("Choose list, get, set, or an action for the setup.")
