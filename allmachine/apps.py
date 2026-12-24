"""Cloud apps: made by agents in cloud desktops, let run by people.

A desktop that may publish sends a folder over its own private channel, which
is what proves which desktop it is. The folder is checked and written anew
(app_spec.py) and goes to the manager, which keeps it in a volume and runs it
in a container of its own. A new app does not run until a person has started
it once. Nothing a desktop sends, through its channel or a web session, can do
that for the person.

What an app may use of Allmachine works the same way. Its manifest asks, a
person allows, and every call is checked here against what is allowed at that
moment. app_calls.py then does what was asked.
"""

import asyncio
import base64
import binascii
import hashlib
import http.client
import json
import re
import secrets
import socket
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

from starlette.exceptions import HTTPException

from .accounts import CONFIRM, transaction
from .app_calls import Refused, asked_host
from .app_spec import (
    LIMIT,
    MEANS,
    PACKED,
    PERMISSIONS,
    arguments,
    brief_permission,
    describe_permission,
    fits,
    high_risk,
    image_type,
    permission_key,
    repack,
    slug,
    text,
    valid_app,
)
from .control import converse
from .desktop_spec import BUS, bridge_socket

PIECE = 2 * 1024 * 1024  # bytes of an archive in one request
UPLOAD = 600  # seconds an upload that does not go on is kept
VERSIONS = 3
ANSWER = 1024 * 1024  # bytes of what a function of an app answers
PATIENCE = 30  # seconds
CALLS = 600  # calls of one app in a minute
STARTS = 20  # commands and desktop changes of one app in a minute
PIECES = 1200  # of files that go with commands, in a minute: enough for the largest file
# Not called by itself: it is told with a visit.
TOLD = ("viewer.read",)


class Line(http.client.HTTPConnection):
    """HTTP over the private socket of one app."""

    def __init__(self, path):
        super().__init__("app", timeout=PATIENCE)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        with bridge_socket(self.path) as own:
            self.sock.connect(own)


def tell(key, path, body, caller, patience=PATIENCE):
    """Send an app something from Allmachine itself. Returns the status and the answer.

    Paths below /_allmachine/ are what an app can trust to come from here.
    """
    conn = Line(BUS / key / "web.sock")
    conn.timeout = patience
    until = time.monotonic() + patience
    try:
        conn.request(
            "POST",
            "/_allmachine/" + path,
            json.dumps(body),
            {"Content-Type": "application/json", "X-Allmachine-Caller": caller},
        )
        response = conn.getresponse()
        answer = b""
        while piece := response.read1(65536):
            answer += piece
            if len(answer) > ANSWER:
                raise ValueError("The app's answer is too long.")
            if time.monotonic() > until:
                raise TimeoutError()
        return response.status, answer
    except TimeoutError:
        raise ValueError(f"The app did not answer within {patience} seconds.") from None
    except (OSError, http.client.HTTPException):
        raise ValueError("The app did not answer.") from None
    finally:
        conn.close()


def plain(data):
    """Text without control characters, as it can end up in a terminal."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", data.decode("utf-8", "replace"))


def one_line(data):
    return " ".join(plain(data).split())[:300]


def checked_card(body):
    """What an app may show on its card: a few short lines of plain text."""
    if not isinstance(body, dict) or not set(body) <= {"info", "status", "progress"}:
        raise ValueError("A card takes info, status and progress.")
    info, status, progress = body.get("info", []), body.get("status", ""), body.get("progress")
    if (
        not isinstance(info, list)
        or len(info) > 6
        or not all(
            isinstance(row, dict)
            and set(row) == {"label", "value"}
            and text(row["label"], 40)
            and text(row["value"], 80)
            for row in info
        )
    ):
        raise ValueError(
            "info is a list of up to 6 rows with a label of 40 and a value of 80 characters."
        )
    if not text(status, 120):
        raise ValueError("status is one line of up to 120 characters.")
    if progress is not None and (
        type(progress) not in (int, float) or not 0 <= progress <= 100
    ):
        raise ValueError("progress is a number from 0 to 100.")
    return dict(info=info, status=status, progress=progress)


def facts(manifest):
    """What is kept of a version's manifest."""
    return {
        key: manifest[key]
        for key in ("description", "apis", "actions", "settings", "permissions")
    }


def refusal(use, detail):
    return Refused(403, error="permission_needed", use=use, detail=detail)


class Apps:
    def __init__(self, path, desktops, supported):
        self.path = path
        self.desktops = desktops
        self.supported = supported  # callable: whether the manager can run apps
        self.address = lambda: False  # callable: whether apps have addresses
        self.folder = Path(path).with_name("apps")
        self.lock = threading.RLock()  # for everything below
        self.working = threading.Lock()  # one change at the manager at a time
        self.jobs = {}  # app: what is being done to it
        self.uploads = {}  # desktop: (upload, bytes so far, when)
        self.status = {}
        self.online = False
        self.cards = {}  # app: what it shows, and since when
        self.said = {}  # app: its answer to the last button
        self.tasks = {}  # app: the connection to its channel
        self.asked = set()  # (app, permission): tried without being allowed
        self.recent = {}  # (app, what): when it was done in the last minute
        self.calls = None  # app_calls.Calls, set by the server
        # Of their own, so that apps waiting for something keep nobody else waiting.
        self.pool = ThreadPoolExecutor(8, "app-call")
        with transaction(path) as db:
            row = db.execute("SELECT value FROM preferences WHERE name='apps'").fetchone()
        saved = json.loads(row[0]) if row else {}
        self.enabled = saved.get("enabled", False)
        self.publishers = saved.get("publishers", [])
        self.items = saved.get("items", {})
        desktops.removed = self.forget
        # What a restart cut off is not going to arrive any more.
        for left in [*self.folder.glob("upload-*"), *self.folder.glob("new-*")]:
            left.unlink(missing_ok=True)

    def save(self):
        value = dict(enabled=self.enabled, publishers=self.publishers, items=self.items)
        with transaction(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('apps',?)", (json.dumps(value),)
            )

    # Who may do what

    def publishes(self, desktop):
        """Whether a person allowed this cloud desktop to publish apps."""
        with self.lock:
            self.forget(desktop)
            return self.enabled and desktop in self.publishers

    def forget(self, desktop):
        """Take from a deleted desktop what it was allowed. A home that is
        restored later starts without it."""
        with self.lock:
            item = self.desktops.items.get(desktop)
            if item and not item.get("deleted"):
                return
            for key, app in self.items.items():
                grants = app.get("grants", {})
                kept = {
                    k: v for k, v in grants.items()
                    if (json.loads(k)[0], v["to"]) != ("desktops.control", desktop)
                }  # fmt: skip
                if kept != grants:
                    self.update(key, grants=kept)
            held = [k for k, v in self.items.items() if desktop in v.get("callers", [])]
            if desktop in self.publishers or held:
                self.publishers = [key for key in self.publishers if key != desktop]
                for key in held:
                    callers = [c for c in self.items[key]["callers"] if c != desktop]
                    self.items[key] = dict(self.items[key], callers=callers)
                self.save()

    def usable(self, desktop):
        """The apps whose functions this desktop may call, by their name in a command."""
        with self.lock:
            self.forget(desktop)
            item = self.desktops.items.get(desktop)
            if not self.enabled or not item or item.get("deleted"):
                return {}
            return {
                slug(app["name"]): key
                for key, app in self.items.items()
                if app.get("apis") and desktop in (app["desktop"], *app.get("callers", []))
            }

    def sees(self, user):
        return bool(self.enabled and user and user["role"] == "admin")

    def exists(self, key):
        """Whether there is an app a person let run. Says nothing about whom."""
        with self.lock:
            return self.enabled and self.items.get(key, {}).get("approved", False)

    def opens(self, key, user):
        return self.sees(user) and self.exists(key)

    # What is shown

    def refresh(self):
        try:
            self.status = self.desktops.call({"op": "app-list"})
            self.online = True
        except HTTPException:
            self.online = False

    def watch(self):
        while True:
            if self.enabled and self.items and self.supported():
                self.refresh()
            time.sleep(4)

    def start(self):
        threading.Thread(target=self.watch, daemon=True).start()

    async def run_channels(self):
        """Keep connected to every app that is meant to run."""
        while True:
            with self.lock:
                wanted = {
                    key
                    for key, item in self.items.items()
                    if self.enabled and item["approved"] and not item["stopped"]
                }
            for key in [key for key in self.tasks if key not in wanted]:
                self.tasks.pop(key).cancel()
            for key in wanted - set(self.tasks):
                self.tasks[key] = asyncio.create_task(self.serve(key))
            await asyncio.sleep(2)

    async def serve(self, key):
        async def handle(request):
            # An app that asks without pause does not get to keep the dashboard busy.
            await asyncio.sleep(0.02)
            return await asyncio.get_running_loop().run_in_executor(
                self.pool, self.from_app, key, request
            )

        await converse(BUS / key / "api.sock", handle)

    # What an app says and asks

    def from_app(self, key, request):
        """One call of an app over its own channel, which says which app it is."""
        function = request.get("function") if isinstance(request, dict) else None
        try:
            if not isinstance(function, str) or not self.exists(key):
                raise refusal("", "This app may not use that.")
            body = request.get("body")
            carries = function == "commands.run" and isinstance(body, dict) and body.get("op") in ("put", "get")
            self.pace(key, "pieces" if carries else "calls", PIECES if carries else CALLS)
            data = self.answer(key, function, body)
            return dict(status=200, data=data)
        except Refused as exc:
            return dict(status=exc.status, data=exc.data)
        except HTTPException as exc:
            return dict(status=exc.status_code, data=dict(error=exc.detail))
        except ValueError as exc:
            return dict(status=400, data=dict(error=str(exc)))

    def pace(self, key, what, limit):
        with self.lock:
            now, done = time.monotonic(), self.recent.setdefault((key, what), deque())
            while done and now - done[0] > 60:
                done.popleft()
            if len(done) >= limit:
                raise Refused(429, error="Too many calls in a minute. Wait a little.")
            done.append(now)

    def answer(self, key, function, body):
        if function == "settings":
            return self.settings_of(key)
        if function == "card":
            self.cards[key] = dict(checked_card(body), since=time.monotonic())
            return {}
        if function == "permissions":
            with self.lock:
                item = self.items[key]
                return dict(
                    permissions=[
                        dict(asked, allowed=permission_key(asked) in item.get("grants", {}))
                        for asked in item.get("permissions", [])
                    ]
                )
        if not isinstance(body, dict):
            raise ValueError("Send a JSON object.")
        if function not in PERMISSIONS or function in TOLD:
            raise refusal(function[:40], "There is nothing of that name to call.")
        if function == "internet":
            # The address says it, so that an app does not have to twice.
            body = dict(body, host=asked_host(body.get("url")) or body.get("host"))
        item = self.held(key, function, body)
        if function in ("commands.run", "desktops.control", "nas.snapshot") and body.get("op") not in (
            "status", "put", "get",
        ):  # fmt: skip
            self.pace(key, "starts", STARTS)
        return self.calls.perform(key, self.items[key]["name"], item, body)

    def held(self, key, use, body):
        """The permission a call falls under, or the refusal an app can act on."""
        limits = PERMISSIONS[use][0]
        with self.lock:
            app = self.items[key]
            meant = [
                item
                for item in app.get("permissions", [])
                if item["use"] == use
                and all(body.get(name) is None or body[name] == item[name] for name in limits)
            ]
            grants = app.get("grants", {})
            allowed = [item for item in meant if permission_key(item) in grants]
            if not allowed:
                self.asked.update((key, permission_key(item)) for item in meant)
                raise refusal(
                    use,
                    "A person has not allowed this. It can be allowed on the app's card in the dashboard."
                    if meant
                    else "The app's manifest does not ask for this.",
                )
        if len(allowed) > 1:
            raise ValueError("Say which one is meant: " + " and ".join(limits) + ".")
        item = allowed[0]
        try:
            now = self.calls.bind(item)
        except ValueError as exc:
            raise Refused(409, error=str(exc)) from None
        if now != grants[permission_key(item)]["to"]:
            self.withdraw(key, permission_key(item))
            raise refusal(use, "Its target was replaced by another of the same name. A person has to allow it again.")
        return item

    def withdraw(self, key, permission):
        with self.lock:
            grants = dict(self.items[key].get("grants", {}))
            if grants.pop(permission, None):
                self.update(key, grants=grants)

    def holds(self, key, use):
        """Whether an app has a permission that has no target."""
        with self.lock:
            return self.exists(key) and permission_key(dict(use=use)) in self.items[key].get("grants", {})

    def risky(self, item):
        """Whether an app was allowed something of high risk."""
        return any(PERMISSIONS[json.loads(k)[0]][1] for k in item.get("grants", {}))

    def shown_permissions(self, key, asked, known=None):
        """What a version asks for, beside what Allmachine says it means."""
        item = self.items[key]
        return [
            dict(
                one,
                key=permission_key(one),
                brief=brief_permission(one),
                means=describe_permission(one),
                high=high_risk(one),
                allowed=permission_key(one) in item.get("grants", {}),
                new=known is not None and permission_key(one) not in known,
                problem=self.calls.problem(one),
            )
            for one in asked
        ]

    def wants(self, key):
        """Whether something waits for a person: asked for, and neither allowed nor refused."""
        item = self.items[key]
        return any(
            permission_key(one) not in item.get("grants", {})
            and permission_key(one) not in item.get("refused", [])
            and (not one["optional"] or (key, permission_key(one)) in self.asked)
            for one in item.get("permissions", [])
        )

    def settings_of(self, key):
        """The values of an app's settings, secrets included. For the app only."""
        with self.lock:
            item = self.items[key]
            kept, result = item.get("values", {}), {}
            for field in item.get("settings", []):
                kind, value = kept.get(field["key"], (None, None))
                # A value stays with the type it was given for, so a later
                # version cannot have a secret shown by calling it a text.
                good = kind == field["type"] and fits(field, value)
                result[field["key"]] = value if good else field["default"]
            return result

    def shown_settings(self, key):
        values = self.settings_of(key)
        return [
            dict(field, value="", stored=bool(values[field["key"]]))
            if field["type"] == "secret"
            else dict(field, value=values[field["key"]])
            for field in self.items[key].get("settings", [])
        ]

    def shown_card(self, key):
        card = self.cards.get(key)
        if not card:
            return None
        shown = {k: v for k, v in card.items() if k != "since"}
        return dict(shown, age=int(time.monotonic() - card["since"]))

    def clear(self, key):
        self.cards.pop(key, None)
        self.said.pop(key, None)

    def describe_app(self, key):
        item = self.items[key]
        state = self.status.get(key)
        if key in self.jobs:
            phase = "updating"
        elif not item["approved"]:
            phase = "new"
        elif not self.online:
            phase = "unknown"
        elif not state:
            phase = "missing"
        else:
            phase = state["health"] if state["state"] == "running" else state["state"]
        return dict(
            id=key,
            name=item["name"],
            description=item["description"],
            desktop=self.desktops.items.get(item["desktop"], {}).get("name", ""),
            version=item["version"],
            updated=item["updated"],
            status=phase,
            step=self.jobs.get(key, ""),
            error=item["error"],
            outdated=bool(state and state["outdated"]),
            icon=f"/api/app-icon?id={key}&v={item['icon']}" if item["icon"] else "",
            url=f"/api/app-open?id={key}" if item["approved"] and self.address() else "",
            card=self.shown_card(key),
            said=self.said.get(key),
            actions=item.get("actions", []),
            settings=self.shown_settings(key),
            apis=item.get("apis", []),
            callers=item.get("callers", []),
            permissions=self.shown_permissions(key, item.get("permissions", [])),
            wants=self.wants(key),
            waiting=self.shown_waiting(key),
            trusted=item.get("trusted", False),
            publisher=item["desktop"],
        )

    def shown_waiting(self, key):
        item = self.items[key]
        waiting = item.get("waiting")
        if not waiting:
            return None
        known = {permission_key(one) for one in item.get("permissions", [])}
        return dict(
            version=waiting["version"],
            permissions=self.shown_permissions(key, waiting["permissions"], known),
        )

    def visible(self, user):
        if not self.sees(user):
            return []
        with self.lock:
            return [self.describe_app(key) for key in self.items]

    def for_client(self, user, *, short=False):
        """The apps for the client's window: what to show, open and press.

        None where there is nothing for this account. What an app may do and
        its settings stay on the dashboard, where they are decided.
        """
        if not self.sees(user):
            return None
        shown = []
        for app in self.visible(user):
            if short:
                if app["url"]:
                    shown.append(dict(id=app["id"], name=app["name"]))
                continue
            ready = app["status"] == "healthy"
            shown.append(
                dict(
                    {name: app[name] for name in ("id", "name", "description", "status", "step", "error", "card", "said")},
                    icon=app["icon"].rsplit("=", 1)[-1] if app["icon"] else "",
                    opens=bool(app["url"]),
                    asks=bool(app["waiting"] or app["wants"] or app["status"] == "new"),
                    actions=app["actions"] if ready else [],
                )
            )
        return shown

    def describe(self):
        return dict(
            enabled=self.enabled,
            supported=self.supported(),
            address=self.address(),
            publishers=[key for key in list(self.publishers) if self.publishes(key)]
            if self.enabled
            else self.publishers,
            limit=LIMIT,
        )

    def icon(self, key):
        if not valid_app(key) or key not in self.items:
            return None
        try:
            data = (self.folder / (key + ".icon")).read_bytes()
        except OSError:
            return None
        return "image/" + str(image_type(data)), data

    # Changes

    def background(self, key, step, action):
        """Run a change that takes a while. Call with the lock; one per app."""
        if key in self.jobs:
            raise ValueError("This app is being changed. Try again shortly.")
        self.jobs[key] = step

        def work():
            error = ""
            try:
                with self.working:
                    action()
            except HTTPException as exc:
                error = exc.detail
            except Exception as exc:
                print("App change failed", type(exc).__name__, flush=True)
                error = "The change failed. Check the dashboard's output."
            with self.lock:
                if key in self.items:
                    self.items[key] = dict(self.items[key], error=error)
                    self.save()
                self.refresh()
                self.jobs.pop(key, None)

        threading.Thread(target=work, daemon=True).start()

    def update(self, key, **values):
        with self.lock:
            self.items[key] = dict(self.items[key], **values)
            self.save()

    def run(self, key):
        """Start the current version. Call with the lock."""
        item = self.items[key]
        if not item["version"]:
            raise ValueError("No version of this app was installed yet.")

        def action():
            self.clear(key)
            self.desktops.call(dict(op="app-start", id=key, version=item["version"]))
            self.update(key, stopped=False)

        self.background(key, "Starting", action)

    def halt(self, key):
        def action():
            self.desktops.call(dict(op="app-stop", id=key))
            self.clear(key)
            self.update(key, stopped=True)

        self.background(key, "Stopping", action)

    def logs(self, key):
        return self.desktops.call(dict(op="app-logs", id=key))

    def change_settings(self, key, values):
        """Keep the settings an administrator filled in, and tell the app."""
        with self.lock:
            declared = {field["key"]: field for field in self.items[key].get("settings", [])}
            if not isinstance(values, dict) or set(values) != set(declared):
                raise ValueError("Fill in all settings of this app.")
            now, kept = self.settings_of(key), {}
            for name, field in declared.items():
                value = values[name]
                if field["type"] == "secret":
                    # Nobody sees the old one, so an empty field leaves it.
                    value = "" if value is None else value or now[name]
                if not fits(field, value):
                    raise ValueError(f"{field['label']}: that value does not fit.")
                kept[name] = [field["type"], value]
            self.update(key, values=kept)
        if self.running(key):
            with suppress(ValueError):
                # It reads them when it likes. One that does not listen gets
                # them at its next start.
                tell(key, "settings", {}, "allmachine", patience=5)
        return dict(id=key)

    def press(self, key, action, name):
        with self.lock:
            button = next(
                (b for b in self.items[key].get("actions", []) if b["id"] == action), None
            )
        if not button:
            raise ValueError("The app has no such button any more.")
        if not self.running(key):
            raise ValueError("The app is not running.")
        code, answer = tell(key, "action", dict(action=action), "person:" + name)
        if code != 200:
            raise ValueError(f"The app answered {code}: {one_line(answer)}")
        said = one_line(answer)
        self.said[key] = dict(label=button["label"], text=said)
        return dict(said=said)

    # What a person allows

    def choice(self, key, asked, allowed, name):
        """The permissions a person ticked, each tied to what it means today."""
        offered = {permission_key(one): one for one in asked}
        if (
            not isinstance(allowed, list)
            or not all(isinstance(one, str) and one in offered for one in allowed)
            or len(set(allowed)) != len(allowed)
        ):
            raise ValueError("The app asks for something else now. Look at it again.")
        held, now = self.items[key].get("grants", {}), int(time.time())
        return {
            one: held.get(one) or dict(to=self.calls.bind(offered[one]), time=now, by=name)
            for one in allowed
        }

    def permit(self, key, body, name, confirmed):
        """Set what the version that runs may use. Taking back works at any time."""
        item = self.items[key]
        if body.get("version") != item["version"]:
            raise ValueError("There is another version of this app now. Look at it again.")
        grants = self.choice(key, item.get("permissions", []), body.get("allowed"), name)
        added = set(grants) - set(item.get("grants", {}))
        if added and key in self.jobs:
            raise ValueError("This app is being changed. Try again shortly.")
        if not confirmed and any(PERMISSIONS[json.loads(one)[0]][1] for one in added):
            raise PermissionError(CONFIRM)
        self.settle_choice(key, grants, item.get("permissions", []))

    def settle_choice(self, key, grants, asked, **more):
        refused = [permission_key(one) for one in asked if permission_key(one) not in grants]
        before = self.items[key].get("grants", {})
        self.update(key, grants=grants, refused=refused, **more)
        if any(json.loads(one)[0] == "commands.run" for one in set(before) - set(grants)):
            self.calls.stop_commands(key)

    def approve(self, key, body, name, confirmed):
        """Let a version run that waited for a person, with what they ticked for it."""
        item = self.items[key]
        waiting = item.get("waiting")
        seen = waiting or item
        if (item["approved"] and not waiting) or body.get("version") != seen["version"]:
            raise ValueError("There is another version of this app now. Look at it again.")
        if key in self.jobs:
            raise ValueError("This app is being changed. Try again shortly.")
        if not self.enabled:
            raise ValueError("Cloud apps are switched off.")
        asked = seen.get("permissions", [])
        grants = self.choice(key, asked, body.get("allowed"), name)
        if not confirmed and self.risky(dict(grants=grants)):
            # Also for one it had before: this is new code that gets it.
            raise PermissionError(CONFIRM)
        if not waiting:
            self.settle_choice(key, grants, asked, approved=True)
            return self.run(key)
        # What was left out ends now. What is added begins with the new version.
        kept = {k: v for k, v in item.get("grants", {}).items() if k in grants}
        self.settle_choice(key, kept, item.get("permissions", []))
        version = waiting["version"]

        def action():
            try:
                if not self.items[key]["stopped"]:
                    self.clear(key)
                    self.desktops.call(dict(op="app-start", id=key, version=version))
            except HTTPException:
                self.drop_waiting(key)
                raise
            with self.lock:
                self.adopt(key, waiting)
                self.settle_choice(key, grants, asked)

        self.background(key, f"Changing to version {version}", action)

    def drop_waiting(self, key):
        with self.lock:
            self.update(key, waiting=None)
            versions = self.items[key]["versions"]
        self.desktops.call(dict(op="app-prune", id=key, keep=versions))

    def discard_version(self, key, body):
        waiting = self.items[key].get("waiting")
        if not waiting or waiting["version"] != body.get("version"):
            raise ValueError("That version does not wait any more.")
        self.background(key, "Discarding a version", lambda: self.drop_waiting(key))

    def trust(self, key, body, confirmed):
        trusted = body.get("trusted")
        if type(trusted) is not bool:
            raise ValueError("Choose whether auto update is on.")
        if trusted and not confirmed:
            raise PermissionError(CONFIRM)
        self.update(key, trusted=trusted)

    def running(self, key):
        with self.lock:
            return self.describe_app(key)["status"] in ("healthy", "starting", "updating")

    def person(self, body, name="", confirmed=False):
        """A change by an administrator who is signed in, never by a desktop.

        confirmed says that they gave their password with it. Without, a step
        that needs it is refused here, on the state it would be applied to.
        """
        op = body.get("op")
        if op in ("action", "settings"):
            key = body.get("id")
            if not valid_app(key) or key not in self.items:
                raise ValueError("Choose an existing app.")
            # Not with the lock: the app takes its time to answer.
            if op == "action":
                return self.press(key, body.get("action"), name)
            return self.change_settings(key, body.get("values"))
        with self.lock:
            if op == "configure":
                return self.configure(body)
            key = body.get("id")
            if not valid_app(key) or key not in self.items:
                raise ValueError("Choose an existing app.")
            item = self.items[key]
            if op == "delete":
                if body.get("confirm") != item["name"]:
                    raise ValueError("Type the app's name to delete it and its data.")

                def action():
                    self.desktops.call(dict(op="app-remove", id=key))
                    with self.lock:
                        del self.items[key]
                        for end in (".icon", ".icon-next"):
                            (self.folder / (key + end)).unlink(missing_ok=True)
                        self.save()
                        self.calls.forget(key)

                self.background(key, "Deleting", action)
            elif op == "start":
                if not self.enabled:
                    raise ValueError("Cloud apps are switched off.")
                self.update(key, approved=True)
                self.run(key)
            elif op == "stop":
                self.halt(key)
            elif op == "callers":
                self.update(key, callers=self.chosen(body.get("desktops")))
            elif op == "permissions":
                self.permit(key, body, name, confirmed)
            elif op == "approve":
                self.approve(key, body, name, confirmed)
            elif op == "discard":
                self.discard_version(key, body)
            elif op == "trust":
                self.trust(key, body, confirmed)
            elif op == "history":
                return dict(history=self.calls.history(key))
            elif op != "logs":
                raise ValueError("Invalid app action.")
        return self.logs(key) if op == "logs" else dict(id=key)

    def configure(self, body):
        enabled, publishers = body.get("enabled"), body.get("publishers")
        if type(enabled) is not bool:
            raise ValueError("Choose whether to switch on cloud apps.")
        publishers = self.chosen(publishers)
        if enabled and not self.supported():
            raise ValueError(
                "The Allmachine manager on this host is older and cannot run apps. Update the server first."
            )
        stop = []
        if self.enabled and not enabled:
            if self.jobs:
                raise ValueError("Wait until the apps being changed are done.")
            stop = [k for k, v in self.items.items() if v["approved"] and not v["stopped"]]
        self.enabled, self.publishers = enabled, publishers
        self.save()
        for key in stop:
            self.halt(key)
        return self.describe()

    def chosen(self, desktops):
        """A list of cloud desktops that a person ticked."""
        for key in desktops if isinstance(desktops, list) else [None]:
            item = self.desktops.items.get(key) if isinstance(key, str) else None
            if not item or item.get("deleted"):
                raise ValueError("Choose existing cloud desktops.")
        return sorted(set(desktops))

    # What a desktop sends

    def from_desktop(self, desktop, body):
        """One request of `allmachine app`. The caller established the desktop."""
        if not self.enabled:
            raise PermissionError(
                "Cloud apps are switched off. An administrator can switch them on in the dashboard: Settings, Experimental features."
            )
        if isinstance(body, dict) and body.get("op") in ("apis", "call"):
            return self.functions(desktop, body)
        if not self.publishes(desktop):
            raise PermissionError(
                "This desktop may not publish apps. An administrator allows it in the dashboard: Settings, Experimental features."
            )
        if not isinstance(body, dict):
            raise ValueError("Invalid request.")
        op = body.get("op")
        if op == "upload":
            return self.receive(desktop, body)
        if op == "publish":
            return self.publish(desktop, body.get("upload"))
        if op == "catalog":
            return dict(
                permissions=[
                    dict(use=use, limits=PERMISSIONS[use][0], high=PERMISSIONS[use][1], means=means)
                    for use, means in MEANS.items()
                ]
            )
        with self.lock:
            own = {k: v for k, v in self.items.items() if v["desktop"] == desktop}
            if op == "status":
                return dict(apps=[self.describe_app(key) for key in own])
            name = body.get("name")
            key = next(
                (
                    k
                    for k, v in own.items()
                    if isinstance(name, str) and slug(v["name"]) == slug(name)
                ),
                None,
            )
            if not key or op not in ("start", "stop", "logs"):
                raise ValueError("This desktop has published no app of that name.")
            if op == "start":
                if not own[key]["approved"]:
                    raise PermissionError(
                        "A person has to start this app for the first time, in the dashboard: Home, Cloud apps."
                    )
                self.run(key)
            elif op == "stop":
                self.halt(key)
        return self.logs(key) if op == "logs" else dict(id=key)

    def functions(self, desktop, body):
        """List or call what apps offer to the agents of a desktop."""
        usable = self.usable(desktop)
        if body["op"] == "apis":
            with self.lock:
                return dict(
                    apps=[
                        dict(
                            app=name,
                            description=self.items[key]["description"],
                            status=self.describe_app(key)["status"],
                            apis=self.items[key]["apis"],
                        )
                        for name, key in sorted(usable.items())
                    ]
                )
        if not usable:
            raise PermissionError(
                "No app offers functions to this desktop. A person can allow it on the app's card in the dashboard."
            )
        key = usable.get(slug(str(body.get("name"))))
        if not key:
            raise ValueError("No app of that name for this desktop. There are: " + ", ".join(sorted(usable)) + ".")
        with self.lock:
            offered = {item["name"]: item for item in self.items[key]["apis"]}
        function = offered.get(str(body.get("function")))
        if not function:
            raise ValueError("The app has no function of that name. It has: " + ", ".join(offered) + ".")
        values = arguments(function, body.get("parameters", {}))
        if not self.running(key):
            raise ValueError("The app is not running.")
        code, answer = tell(key, "api/" + function["name"], values, "desktop:" + desktop)
        if code != 200:
            raise ValueError(f"The app answered {code}: {plain(answer)[:500]}")
        try:
            return dict(answer=json.loads(answer))
        except (ValueError, RecursionError):
            return dict(answer=plain(answer))

    def discard(self, desktop):
        if entry := self.uploads.pop(desktop, None):
            (self.folder / ("upload-" + entry[0])).unlink(missing_ok=True)

    def receive(self, desktop, body):
        """An archive in pieces, as one request over the channel is small."""
        try:
            data = base64.b64decode(body.get("data"), validate=True)
        except (TypeError, ValueError, binascii.Error):
            data = b""
        if not data or len(data) > PIECE:
            raise ValueError("Invalid piece of an archive.")
        with self.lock:
            now = time.monotonic()
            for other in [k for k, v in self.uploads.items() if now - v[2] > UPLOAD]:
                self.discard(other)
            name = body.get("upload")
            if name is None:
                self.discard(desktop)
                name, size = secrets.token_hex(16), 0
                self.folder.mkdir(mode=0o700, exist_ok=True)
            else:
                name, size = self.begun(desktop, name)
            if size + len(data) > PACKED:
                self.discard(desktop)
                raise ValueError(f"An app has at most {PACKED // 1024 // 1024} MB.")
            with (self.folder / ("upload-" + name)).open("ab") as out:
                out.write(data)
            self.uploads[desktop] = (name, size + len(data), now)
            return dict(upload=name)

    def begun(self, desktop, name):
        entry = self.uploads.get(desktop)
        if not entry or entry[0] != name:
            raise ValueError("That upload is not there any more. Publish again.")
        return entry[:2]

    def publish(self, desktop, upload):
        with self.lock:
            name, _ = self.begun(desktop, upload)
            source = self.folder / ("upload-" + name)
            del self.uploads[desktop]
        clean = self.folder / ("new-" + name)
        try:
            # Outside the lock: a large folder takes a while.
            manifest, icon = repack(source, clean)
            with self.lock:
                return self.accept(desktop, manifest, icon, clean)
        except BaseException:
            clean.unlink(missing_ok=True)
            raise
        finally:
            source.unlink(missing_ok=True)

    def accept(self, desktop, manifest, icon, archive):
        """Take in a checked archive as a new app or a new version. With the lock."""
        name = manifest["name"].strip()
        key = next(
            (k for k, v in self.items.items() if slug(v["name"]) == slug(name)), None
        )
        if key and self.items[key]["desktop"] != desktop:
            raise ValueError("An app of this name was published by another desktop.")
        if key in self.jobs:
            raise ValueError("This app is being changed. Try again shortly.")
        now = int(time.time())
        if not key:
            if len(self.items) >= LIMIT:
                raise ValueError(f"There are {LIMIT} apps already. Delete one first.")
            key = "a" + secrets.token_hex(8)
            self.items[key] = dict(
                name=name, description="", desktop=desktop, icon="", version=0, last=0,
                versions=[], approved=False, stopped=True, created=now, updated=now, error="",
            )  # fmt: skip
        # A number is used once, also when that version never ran.
        version = self.items[key]["last"] + 1
        self.update(key, last=version)
        item = self.items[key]
        known = {permission_key(one) for one in item.get("permissions", [])}
        more = any(permission_key(one) not in known for one in manifest["permissions"])
        waits = item["approved"] and (more or self.risky(item) and not item.get("trusted"))
        made = dict(
            facts(manifest), version=version, name=name,
            icon=hashlib.sha256(icon).hexdigest()[:12] if icon else "",
        )  # fmt: skip

        def action():
            try:
                self.install(key, version, archive, start=not waits)
            finally:
                archive.unlink(missing_ok=True)
            if icon:
                (self.folder / (key + ".icon-next")).write_bytes(icon)
            with self.lock:
                if waits:
                    self.update(key, waiting=made)
                    keep = [*self.items[key]["versions"], version]
                else:
                    self.adopt(key, made)
                    keep = self.items[key]["versions"]
            self.desktops.call(dict(op="app-prune", id=key, keep=keep))

        self.background(key, "Installing version " + str(version), action)
        return dict(id=key, version=version)

    def adopt(self, key, made):
        """Make a version that is in place the current one. Call with the lock."""
        if made["icon"]:
            with suppress(FileNotFoundError):
                (self.folder / (key + ".icon-next")).replace(self.folder / (key + ".icon"))
        item = self.items[key]
        # Something it no longer asks for is not kept for a later version.
        asked = {permission_key(one) for one in made["permissions"]}
        self.asked = {pair for pair in self.asked if pair[0] != key}
        self.update(
            key, **made, updated=int(time.time()), waiting=None,
            versions=[*item["versions"], made["version"]][-VERSIONS:],
            grants={k: v for k, v in item.get("grants", {}).items() if k in asked},
            refused=[k for k in item.get("refused", []) if k in asked],
        )  # fmt: skip

    def install(self, key, version, archive, start=True):
        """Hand a version to the manager and, where the app runs, change over to it."""
        self.desktops.call(
            dict(op="app-install", id=key, version=version, size=archive.stat().st_size), archive
        )
        item = self.items[key]
        if start and item["approved"] and not item["stopped"]:
            self.desktops.call(dict(op="app-start", id=key, version=version))
