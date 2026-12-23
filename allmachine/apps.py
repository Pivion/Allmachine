"""Cloud apps: made by agents in cloud desktops, let run by people.

A desktop that may publish sends a folder over its own private channel, which
is what proves which desktop it is. The folder is checked and written anew
(app_spec.py) and goes to the manager, which keeps it in a volume and runs it
in a container of its own. A new app does not run until a person has started
it once. Nothing a desktop sends, through its channel or a web session, can do
that for the person.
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
from contextlib import suppress
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from .accounts import transaction
from .app_spec import LIMIT, PACKED, arguments, fits, repack, slug, text, valid_app
from .chat import image_type
from .control import converse
from .desktop_spec import BUS

PIECE = 2 * 1024 * 1024  # bytes of an archive in one request
UPLOAD = 600  # seconds an upload that does not go on is kept
VERSIONS = 3
ANSWER = 1024 * 1024  # bytes of what a function of an app answers
PATIENCE = 30  # seconds


class Line(http.client.HTTPConnection):
    """HTTP over the private socket of one app."""

    def __init__(self, path):
        super().__init__("app", timeout=PATIENCE)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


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
            return await run_in_threadpool(self.from_app, key, request)

        await converse(BUS / key / "api.sock", handle)

    # What an app says and asks

    def from_app(self, key, request):
        """One call of an app over its own channel, which says which app it is."""
        function = request.get("function") if isinstance(request, dict) else None
        if function not in ("card", "settings") or not self.exists(key):
            return dict(
                status=403,
                data=dict(error="permission_needed", detail="This app may not use that."),
            )
        if function == "settings":
            return dict(status=200, data=self.settings_of(key))
        try:
            card = checked_card(request.get("body"))
        except ValueError as exc:
            return dict(status=400, data=dict(error=str(exc)))
        self.cards[key] = dict(card, since=time.monotonic())
        return dict(status=200, data={})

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
            publisher=item["desktop"],
        )

    def visible(self, user):
        if not self.sees(user):
            return []
        with self.lock:
            return [self.describe_app(key) for key in self.items]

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

    def running(self, key):
        with self.lock:
            return self.describe_app(key)["status"] in ("healthy", "starting", "updating")

    def person(self, body, name=""):
        """A change by an administrator who is signed in, never by a desktop."""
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
                        (self.folder / (key + ".icon")).unlink(missing_ok=True)
                        self.save()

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
                "Cloud apps are switched off. An administrator can switch them on in the dashboard."
            )
        if isinstance(body, dict) and body.get("op") in ("apis", "call"):
            return self.functions(desktop, body)
        if not self.publishes(desktop):
            raise PermissionError(
                "This desktop may not publish apps. An administrator allows it in the dashboard: Home, Cloud apps."
            )
        if not isinstance(body, dict):
            raise ValueError("Invalid request.")
        op = body.get("op")
        if op == "upload":
            return self.receive(desktop, body)
        if op == "publish":
            return self.publish(desktop, body.get("upload"))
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

        def action():
            try:
                self.install(key, version, archive)
            finally:
                archive.unlink(missing_ok=True)
            if icon:
                (self.folder / (key + ".icon")).write_bytes(icon)
            versions = [*self.items[key]["versions"], version][-VERSIONS:]
            self.update(
                key, name=name, description=manifest["description"], version=version,
                versions=versions, updated=int(time.time()), apis=manifest["apis"],
                actions=manifest["actions"], settings=manifest["settings"],
                icon=hashlib.sha256(icon).hexdigest()[:12] if icon else "",
            )  # fmt: skip
            self.desktops.call(dict(op="app-prune", id=key, keep=versions))

        self.background(key, "Installing version " + str(version), action)
        return dict(id=key, version=version)

    def install(self, key, version, archive):
        """Hand a version to the manager and, where the app runs, change over to it."""
        self.desktops.call(
            dict(op="app-install", id=key, version=version, size=archive.stat().st_size), archive
        )
        item = self.items[key]
        if item["approved"] and not item["stopped"]:
            self.desktops.call(dict(op="app-start", id=key, version=version))
