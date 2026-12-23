"""Cloud apps: made by agents in cloud desktops, let run by people.

A desktop that may publish sends a folder over its own private channel, which
is what proves which desktop it is. The folder is checked and written anew
(app_spec.py) and goes to the manager, which keeps it in a volume and runs it
in a container of its own. A new app does not run until a person has started
it once. Nothing a desktop sends, through its channel or a web session, can do
that for the person.
"""

import base64
import binascii
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path

from starlette.exceptions import HTTPException

from .accounts import transaction
from .app_spec import LIMIT, PACKED, repack, valid_app
from .chat import image_type

PIECE = 2 * 1024 * 1024  # bytes of an archive in one request
UPLOAD = 600  # seconds an upload that does not go on is kept
VERSIONS = 3


class Apps:
    def __init__(self, path, desktops, supported):
        self.path = path
        self.desktops = desktops
        self.supported = supported  # callable: whether the manager can run apps
        self.folder = Path(path).with_name("apps")
        self.lock = threading.RLock()  # for everything below
        self.working = threading.Lock()  # one change at the manager at a time
        self.jobs = {}  # app: what is being done to it
        self.uploads = {}  # desktop: (upload, bytes so far, when)
        self.status = {}
        self.online = False
        with transaction(path) as db:
            row = db.execute("SELECT value FROM preferences WHERE name='apps'").fetchone()
        saved = json.loads(row[0]) if row else {}
        self.enabled = saved.get("enabled", False)
        self.publishers = saved.get("publishers", [])
        self.items = saved.get("items", {})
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
            item = self.desktops.items.get(desktop)
            if desktop in self.publishers and (not item or item.get("deleted")):
                # A home that is restored later starts without it.
                self.publishers = [key for key in self.publishers if key != desktop]
                self.save()
            return self.enabled and desktop in self.publishers

    def sees(self, user):
        return bool(self.enabled and user and user["role"] == "admin")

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
            self.desktops.call(dict(op="app-start", id=key, version=item["version"]))
            self.update(key, stopped=False)

        self.background(key, "Starting", action)

    def halt(self, key):
        def action():
            self.desktops.call(dict(op="app-stop", id=key))
            self.update(key, stopped=True)

        self.background(key, "Stopping", action)

    def logs(self, key):
        return self.desktops.call(dict(op="app-logs", id=key))

    def person(self, body):
        """A change by an administrator who is signed in, never by a desktop."""
        op = body.get("op")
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
            elif op != "logs":
                raise ValueError("Invalid app action.")
        return self.logs(key) if op == "logs" else dict(id=key)

    def configure(self, body):
        enabled, publishers = body.get("enabled"), body.get("publishers")
        if type(enabled) is not bool or not isinstance(publishers, list):
            raise ValueError("Choose whether to switch on cloud apps, and who publishes.")
        for key in publishers:
            item = self.desktops.items.get(key) if isinstance(key, str) else None
            if not item or item.get("deleted"):
                raise ValueError("Choose existing cloud desktops.")
        if enabled and not self.supported():
            raise ValueError(
                "The Allmachine manager on this host is older and cannot run apps. Update the server first."
            )
        stop = []
        if self.enabled and not enabled:
            if self.jobs:
                raise ValueError("Wait until the apps being changed are done.")
            stop = [k for k, v in self.items.items() if v["approved"] and not v["stopped"]]
        self.enabled, self.publishers = enabled, sorted(set(publishers))
        self.save()
        for key in stop:
            self.halt(key)
        return self.describe()

    # What a desktop sends

    def from_desktop(self, desktop, body):
        """One request of `allmachine app`. The caller established the desktop."""
        if not self.enabled:
            raise PermissionError(
                "Cloud apps are switched off. An administrator can switch them on in the dashboard."
            )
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
                    if isinstance(name, str) and v["name"].casefold() == name.casefold()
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
            (k for k, v in self.items.items() if v["name"].casefold() == name.casefold()), None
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
                versions=versions, updated=int(time.time()),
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
