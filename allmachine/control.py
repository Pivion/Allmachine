"""Opt-in Allmachine control for cloud desktops.

An administrator can let one cloud desktop manage Allmachine, up to a chosen
level. The desktop's own root-side relay listens on a socket in its private
bridge folder, which no other desktop can reach, so a request arriving there
is known to come from that desktop. The dashboard connects to it, checks every
request against the level's allowlist and then runs it through the same API
and validation the dashboard itself uses, as a service account that belongs to
that desktop. Nothing here accepts a password, and the desktop never holds one.
"""

import asyncio
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from . import deploys, tools
from .accounts import digest, transaction
from .desktop_spec import BUS, CONTROL_LEVELS, bridge_socket, read_small
from .sites import Site

SERVICE = "desktop:"
LIMIT = 4 * 1024 * 1024
DESKTOP_OPS = frozenset(
    "create edit recreate start stop restart apply update-apps restore add-app delete".split()
)
READ = frozenset(
    ("GET", action) for action in ("state", "settings", "changes", "device-status")
)
# What each level adds to the one below it. POST actions name the same
# endpoints the dashboard posts to.
ADDS = dict(
    read=READ,
    desktops=frozenset({("POST", "desktops")}),
    machines=frozenset(
        ("POST", action)
        for action in (
            # All that Configure on a machine's card holds, its port tunnels included.
            "device-config",
            "device-folders",
            "tunnel-config",
            "tunnel-close",
            "work-target",
            "cancel-job",
        )
    ),
    admin=frozenset(
        ("POST", action)
        for action in (
            "configure",
            "nfs",
            "server-update",
            "manage",
            "storage",
            "storage-check",
            "graphics",
            "machine",
            "browse",
        )
    ),
    # It can do anything, by design: also what takes a person's password otherwise.
    development=frozenset(
        ("POST", action)
        for action in ("agents", "apps", "gotify", "homeassistant", "proxmox", "truenas")
    ),
)
ORDER = [level for level in CONTROL_LEVELS if level != "off"]


def allowed(level):
    """Every (method, action) a level may call."""
    if level not in ORDER:
        return frozenset()
    result = set()
    for name in ORDER[: ORDER.index(level) + 1]:
        result |= ADDS[name]
    return frozenset(result)


def service_name(key):
    return SERVICE + key


def rank(level):
    return CONTROL_LEVELS.index(level) if level in CONTROL_LEVELS else 0


def raises(body, items):
    """Whether a desktop change gives a desktop a higher control level."""
    if body.get("op") not in ("create", "edit", "recreate"):
        return False
    options = body.get("options")
    wanted = options.get("control", "off") if isinstance(options, dict) else "off"
    key = body.get("id")
    target = items.get(key) if body.get("op") != "create" and isinstance(key, str) else None
    held = target["options"].get("control", "off") if target else "off"
    return rank(wanted) > rank(held)


def guard(body, items, level=None):
    """Limits on desktop changes that hold for anything acting as a cloud desktop.

    They apply to requests over the control channel and to a web session of a
    desktop's service account alike. level is the acting desktop's own level,
    when known.
    """
    op = body.get("op")
    if op not in DESKTOP_OPS or body.get("permanent"):
        # Permanently deleting a home always takes a person on the dashboard.
        raise PermissionError("That desktop action needs the dashboard.")
    target = items.get(body.get("id")) if op != "create" else None
    held = target["options"].get("control", "off") if target else "off"
    if level is not None and rank(held) > rank(level):
        # Otherwise a lower level could open, stop or reshape a desktop that
        # an administrator trusted with more.
        raise PermissionError(
            "That cloud desktop has a higher control level than this one."
        )
    if op in ("create", "edit", "recreate"):
        options = body.get("options")
        if not isinstance(options, dict):
            raise ValueError("Send the desktop options.")
        if level == "development":
            # Nothing is above it, so nothing is held back.
            return dict(body, options=dict(options, control=options.get("control", held)))
        body = dict(body, options=dict(options, control=held))
        if held != "off":
            # Who may open a desktop that has control stays an
            # administrator's decision, made on the dashboard.
            body["access"] = target["access"]
    return body


def check(level, key, request, items):
    """Validate one request from a desktop. Returns (method, action, body)."""
    if not isinstance(request, dict):
        raise ValueError("Invalid request.")
    method, action, body = (
        request.get("method"),
        request.get("action"),
        request.get("body"),
    )
    if (method, action) not in allowed(level):
        raise PermissionError(
            "This desktop's Allmachine control level does not allow that."
        )
    if method == "GET":
        return method, action, None
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object.")
    body = dict(body)
    if action == "desktops":
        body = guard(body, items, level)
    return method, action, body


async def call(app, origin, sid, method, action, body):
    """Run one API request inside this process, as a browser on the main address would."""
    host = urlsplit(origin).netloc
    payload = json.dumps(body).encode() if method == "POST" else b""
    headers = [
        (b"host", host.encode()),
        (b"origin", origin.encode()),
        (b"cookie", (Site(origin).cookie + "=" + sid).encode()),
    ]
    if payload:
        headers += [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ]
    scope = dict(
        type="http",
        asgi=dict(version="3.0"),
        http_version="1.1",
        method=method,
        scheme=urlsplit(origin).scheme,
        path="/api/" + action,
        raw_path=("/api/" + action).encode(),
        query_string=b"",
        root_path="",
        headers=headers,
        client=("127.0.0.1", 0),
        server=(urlsplit(origin).hostname, urlsplit(origin).port or 443),
        state={},
    )
    delivered = False
    result = dict(status=500, body=b"")

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return dict(type="http.request", body=payload, more_body=False)
        await asyncio.Future()

    async def send(message):
        if message["type"] == "http.response.start":
            result["status"] = message["status"]
        elif message["type"] == "http.response.body":
            result["body"] += message.get("body", b"")

    await app(scope, receive, send)
    text = result["body"].decode(errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        data = text[:2000]
    return dict(status=result["status"], data=data)


async def converse(path, handle):
    """Stay connected to a relay inside a container and answer what it passes on."""
    while True:
        writer = None
        try:
            with bridge_socket(path) as own:
                reader, writer = await asyncio.open_unix_connection(own, limit=LIMIT)
            while line := await reader.readline():
                try:
                    request = json.loads(line)
                except (ValueError, RecursionError):
                    request = None
                try:
                    reply = await handle(request)
                except Exception as exc:
                    print("Control request failed", type(exc).__name__, flush=True)
                    reply = dict(status=500, data=dict(error="Request failed."))
                line = json.dumps(reply).encode() + b"\n"
                if len(line) > LIMIT:
                    # The relay reads no further and would drop the connection.
                    error = dict(error="The answer is too long. Ask for less at once.")
                    line = json.dumps(dict(status=413, data=error)).encode() + b"\n"
                writer.write(line)
                await writer.drain()
        except (OSError, ValueError, asyncio.IncompleteReadError):
            pass
        finally:
            if writer:
                writer.close()
        await asyncio.sleep(3)


class Control:
    def __init__(self, app, accounts, sites, desktops):
        self.app = app
        self.accounts = accounts
        self.sites = sites
        self.desktops = desktops
        self.sessions = {}
        self.levels = {}
        self.tasks = {}
        self.tickets = {}
        # Set by the server where Proxmox is available: the connection, and
        # how a new guest is registered as a machine.
        self.proxmox = None
        self.notify = None
        self.home = None
        self.nas = None
        self.registration = None
        # Cloud apps, set by the server too.
        self.apps = None
        with transaction(accounts.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS control_log(time INT, desktop TEXT, action TEXT, status INT)"
            )

    def level(self, key):
        item = self.desktops.items.get(key)
        if not item or item.get("deleted"):
            return "off"
        return item["options"].get("control", "off")

    def record(self, key, action, status):
        with transaction(self.accounts.path) as db:
            db.execute(
                "INSERT INTO control_log VALUES (?,?,?,?)",
                # The text comes from a desktop: keep it to plain characters.
                (int(time.time()), key, re.sub(r"[^ -~]", "?", action[:120]), status),
            )
            db.execute(
                "DELETE FROM control_log WHERE rowid NOT IN (SELECT rowid FROM control_log ORDER BY rowid DESC LIMIT 500)"
            )

    def recent(self, limit=60):
        with transaction(self.accounts.path) as db:
            return [
                dict(time=row[0], desktop=row[1], action=row[2], status=row[3])
                for row in db.execute(
                    "SELECT time,desktop,action,status FROM control_log ORDER BY rowid DESC LIMIT ?",
                    (limit,),
                )
            ]

    def session(self, key):
        """A short session for the desktop's service account, kept for reuse."""
        sid, expires = self.sessions.get(key, ("", 0))
        if time.monotonic() >= expires:
            sid = self.accounts.service_session(service_name(key), 3600)
            self.sessions[key] = (sid, time.monotonic() + 3000)
        return sid

    def forget(self, key):
        """End every session the desktop's service account has, web ones included."""
        self.sessions.pop(key, None)
        self.tickets = {k: v for k, v in self.tickets.items() if v[1] != key}
        self.accounts.drop_service(service_name(key))

    def ticket(self, key):
        """A single-use link that signs a browser in as this desktop's service account."""
        now = time.monotonic()
        self.tickets = {k: v for k, v in self.tickets.items() if v[0] > now}
        token = secrets.token_urlsafe(32)
        self.tickets[digest(token)] = (now + 120, key)
        return self.sites.network["primary"] + "/api/control-login?ticket=" + token

    def redeem(self, token, lifetime):
        """Exchange a ticket for a web session. Only while the level still allows it."""
        entry = self.tickets.pop(digest(token), None) if token else None
        if not entry or entry[0] <= time.monotonic():
            return None
        key = entry[1]
        if self.level(key) != "development":
            return None
        self.record(key, "web session", 200)
        return self.accounts.service_session(service_name(key), lifetime)

    def deploy(self, key, commit, command=False):
        """Ask the manager to rebuild and replace the dashboard from one commit.

        With command it only publishes the allmachine command of that commit to
        running desktops, which interrupts nothing.
        """
        if not command:
            self.desktops.check_jobs()
        request = dict(op="deploy", commit=commit)
        # A manager from before the history refuses what it does not know.
        able = self.desktops.call(dict(op="abilities"))
        if command and not able.get("tools"):
            raise HTTPException(409, "The desktop manager is older than this. Update the server first.")
        if command:
            request["tools"] = True
        if able.get("history"):
            request["by"] = self.called(service_name(key))
        self.desktops.call(request)
        self.record(key, ("update-tools " if command else "deploy ") + str(commit)[:12], 200)

    def command(self, key, back):
        """Which allmachine command running desktops use. back: the server's own again."""
        if back:
            try:
                tools.back()
            except (OSError, ValueError) as exc:
                raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else "It could not be changed.") from None
            self.record(key, "update-tools --server", 200)
        return tools.read()

    @staticmethod
    def deploy_status():
        try:
            return json.loads(read_small(BUS / "deploy.json", 65536))
        except (OSError, ValueError):
            return dict(state="none", step="No deployment has run since the last one was cleared.")

    def called(self, user):
        """An account as the history names it: a desktop by its name, not its key.

        Said to be one, since a desktop can be given the name of a person.
        """
        if not user.startswith(SERVICE):
            return user
        key = user[len(SERVICE) :]
        return self.desktops.items.get(key, {}).get("name", key)[:60] + " (cloud desktop)"

    def deployments(self):
        """Every deployment there was, newest first."""
        starts = [
            dict(time=e["time"], action=e["action"], by=self.called(service_name(e["desktop"])))
            for e in self.recent(500)
            if e["action"].startswith("deploy ") and e["status"] == 200
        ]
        return deploys.describe(BUS, starts)

    def virtual(self, key, body):
        """A desktop's request to Proxmox, held to the permissions it was given."""
        from .proxmox import Refused

        item = self.desktops.items.get(key)
        allowed = (
            self.proxmox.grants(key)
            if self.proxmox and item and not item.get("deleted")
            else {}
        )
        if not allowed:
            return dict(
                status=403,
                data=dict(
                    error="This desktop has no Proxmox permissions. An administrator grants them in Settings → Integrations."
                ),
            )
        op = str(body.get("op"))[:24] if isinstance(body, dict) else "?"
        target = body.get("id", body.get("name", "")) if isinstance(body, dict) else ""
        reading = op in ("status", "list", "templates", "info", "snapshots", "backups")
        if op == "upload" and isinstance(body, dict):
            target = f"{body.get('storage')} {body.get('name')}"
        if op == "api" and isinstance(body, dict):
            # A raw call is logged with what it was, unless it only read.
            target = f"{body.get('method')} {body.get('path')}"
            reading = body.get("method") == "GET"
        try:
            sid = self.session(key)
            data = self.proxmox.perform(body, allowed, self.registration(digest(sid)))
            status = 200
        except Refused as exc:
            status, data = 403, dict(error=str(exc))
        except ValueError as exc:
            status, data = 400, dict(error=str(exc))
        if not reading:
            self.record(key, f"proxmox {op} {target}".strip(), status)
        return dict(status=status, data=data)

    def publishing(self, key, body):
        """A desktop's request about the cloud apps it publishes."""
        op = str(body.get("op"))[:24] if isinstance(body, dict) else "?"
        try:
            if not self.apps:
                raise PermissionError("This server cannot run cloud apps.")
            status, data = 200, self.apps.from_desktop(key, body)
        except PermissionError as exc:
            status, data = 403, dict(error=str(exc))
        except ValueError as exc:
            status, data = 400, dict(error=str(exc))
        except HTTPException as exc:
            status, data = exc.status_code, dict(error=exc.detail)
        if op not in ("upload", "status", "logs", "apis", "call"):
            name = body.get("name") if isinstance(body, dict) else ""
            self.record(key, f"app {op} {name or data.get('id', '')}".strip(), status)
        return dict(status=status, data=data)

    def notification(self, key, body):
        """A message to the user, from a desktop that may send some."""
        item = self.desktops.items.get(key)
        try:
            if not self.notify or not item or item.get("deleted"):
                raise PermissionError("This server cannot send messages.")
            return dict(status=200, data=self.notify.from_desktop(key, item["name"], body))
        except PermissionError as exc:
            return dict(status=403, data=dict(error=str(exc)))
        except ValueError as exc:
            return dict(status=400, data=dict(error=str(exc)))

    def household(self, key, body):
        """A desktop's request to Home Assistant, held to what was chosen for it."""
        from .homeassistant import Refused, TooMany

        item = self.desktops.items.get(key)
        body = body if isinstance(body, dict) else {}
        op = str(body.get("op"))[:24]
        try:
            if not self.home or not item or item.get("deleted"):
                raise Refused("This server is not connected to Home Assistant.")
            if op in ("everything", "choose"):
                # Only the Development level manages this by itself. Each choice
                # is in the log and on the Settings page.
                if self.level(key) != "development":
                    raise Refused("Choosing what may be used takes a person on the dashboard, or the Development control level.")
                known = {k for k, v in self.desktops.items.items() if not v.get("deleted")}
                data = (
                    self.home.everything()
                    if op == "everything"
                    else self.home.choose(body.get("what"), body.get("name"), body.get("level"), known)
                )
            else:
                data = self.home.from_desktop(key, body)
            status = 200
        except Refused as exc:
            status, data = 403, dict(error=str(exc))
        except TooMany as exc:
            status, data = 429, dict(error=str(exc))
        except ValueError as exc:
            status, data = 400, dict(error=str(exc))
        said = dict(
            choose=f"{body.get('name')} {body.get('level')}",
            set=f"{body.get('device')} {body.get('action')}",
            api=f"{body.get('method')} {body.get('path')}",
            page=str((body.get("message") if isinstance(body.get("message"), dict) else {}).get("type")),
        ).get(op, f"{body.get('kind', '')} {body.get('id', body.get('number', ''))}")
        reading = op in ("everything", "list", "get", "setup-list", "setup-get", "setup-history") or op == "api" and body.get("method") == "GET"
        if not reading:
            self.record(key, f"home {op} {said}".strip(), status)
        return dict(status=status, data=data)

    def storage(self, key, body):
        """A desktop's request to TrueNAS, held to the level it was given there."""
        from .truenas import Refused, TooMany

        item = self.desktops.items.get(key)
        body = body if isinstance(body, dict) else {}
        op = str(body.get("op"))[:24]
        try:
            if not self.nas or not item or item.get("deleted"):
                raise Refused("This server is not connected to a TrueNAS.")
            if op == "choose":
                if self.level(key) != "development":
                    raise Refused("Choosing what a desktop may do takes a person on the dashboard, or the Development control level.")
                known = {k for k, v in self.desktops.items.items() if not v.get("deleted")}
                data = self.nas.choose(body.get("name"), body.get("level"), known)
            else:
                data = self.nas.from_desktop(key, body)
            status = 200
        except Refused as exc:
            status, data = 403, dict(error=str(exc))
        except TooMany as exc:
            status, data = 429, dict(error=str(exc))
        except ValueError as exc:
            status, data = 400, dict(error=str(exc))
        if op not in ("status", "snapshots"):
            said = dict(call=body.get("method"), choose=f"{body.get('name')} {body.get('level')}", take=body.get("dataset"))
            named = f" {body['confirm']}" if body.get("confirm") else ""
            self.record(key, f"nas {op} {said.get(op, body.get('id'))}{named}", status)
        return dict(status=status, data=data)

    async def handle(self, key, request):
        level = self.level(key)
        if isinstance(request, dict) and request.get("op") == "nas":
            # Separate from the control level: what was chosen in Settings decides.
            return await run_in_threadpool(self.storage, key, request.get("body"))
        if isinstance(request, dict) and request.get("op") == "home":
            # Separate from the control level: what was chosen in Settings decides.
            return await run_in_threadpool(self.household, key, request.get("body"))
        if isinstance(request, dict) and request.get("op") == "notify":
            # Separate from the control level: a switch of its own decides.
            return await run_in_threadpool(self.notification, key, request.get("body"))
        if isinstance(request, dict) and request.get("op") == "app":
            # Separate from the control level: a switch of its own decides.
            return await run_in_threadpool(self.publishing, key, request.get("body"))
        if isinstance(request, dict) and request.get("op") == "proxmox":
            # Separate from the control level: its own permissions decide.
            return await run_in_threadpool(self.virtual, key, request.get("body"))
        if level == "off":
            return dict(status=403, data=dict(error="Allmachine control is off."))
        if isinstance(request, dict) and request.get("op") == "level":
            return dict(
                status=200,
                data=dict(
                    level=level,
                    desktop=key,
                    allowed=sorted(" ".join(pair) for pair in allowed(level)),
                ),
            )
        if isinstance(request, dict) and request.get("op") == "session":
            if level != "development":
                return dict(
                    status=403,
                    data=dict(
                        error="A web session needs the Development control level."
                    ),
                )
            return dict(status=200, data=dict(url=self.ticket(key)))
        if isinstance(request, dict) and request.get("op") in (
            "deploy",
            "deploy-status",
            "deploy-history",
            "tools",
        ):
            if level != "development":
                return dict(
                    status=403,
                    data=dict(error="Deploying needs the Development control level."),
                )
            if request["op"] == "deploy-status":
                return dict(status=200, data=self.deploy_status())
            if request["op"] == "deploy-history":
                return dict(status=200, data=await run_in_threadpool(self.deployments))
            try:
                if request["op"] == "tools":
                    done = await run_in_threadpool(self.command, key, request.get("server") is True)
                    return dict(status=200, data=done)
                await run_in_threadpool(self.deploy, key, request.get("commit"), request.get("tools") is True)
            except HTTPException as exc:
                return dict(status=exc.status_code, data=dict(error=exc.detail))
            return dict(status=200, data=dict(started=True))
        try:
            method, action, body = check(level, key, request, self.desktops.items)
        except PermissionError as exc:
            return dict(status=403, data=dict(error=str(exc)))
        except ValueError as exc:
            return dict(status=400, data=dict(error=str(exc)))
        sid = await run_in_threadpool(self.session, key)
        reply = await call(
            self.app, self.sites.network["primary"], sid, method, action, body
        )
        if method == "POST":
            label = action + (" " + str(body.get("op")) if body.get("op") else "")
            if action in ("device-config", "tunnel-config"):
                label += " " + str(body.get("machine"))
            await run_in_threadpool(self.record, key, label, reply["status"])
        return reply

    async def serve(self, key):
        """Stay connected to one desktop's relay and answer its requests."""
        await converse(BUS / key / "control.sock", lambda request: self.handle(key, request))

    def changed(self):
        """Desktops whose control level differs from the last look."""
        wanted = {}
        for key, item in self.desktops.items.items():
            level = self.level(key)
            grants = (
                self.proxmox.grants(key)
                if self.proxmox and not item.get("deleted")
                else []
            )
            publishes = bool(
                self.apps and (self.apps.publishes(key) or self.apps.usable(key))
            )
            notifies = bool(self.notify and self.notify.allows(key) and not item.get("deleted"))
            home = self.home.allows(key) if self.home and not item.get("deleted") else None
            nas = self.nas.allows(key) if self.nas and not item.get("deleted") else None
            if level != "off" or grants or publishes or notifies or home or nas:
                # A desktop is connected to for any of these, and a change
                # in one of them ends its sessions.
                wanted[key] = (level, json.dumps(grants, sort_keys=True), publishes, notifies, home, nas)
        keys = [
            key
            for key in {*self.levels, *wanted}
            if self.levels.get(key) != wanted.get(key)
        ]
        self.levels = wanted
        return keys

    def reconcile(self):
        """Follow the desktops' settings: connect, disconnect and revoke as they change."""
        keys = self.changed()
        for key in [k for k in self.tasks if k not in self.levels]:
            self.tasks.pop(key).cancel()
        for key in self.levels:
            if key not in self.tasks or self.tasks[key].done():
                self.tasks[key] = asyncio.create_task(self.serve(key))
        return keys

    async def run(self):
        # Sessions from before a restart, and from desktops whose level was
        # lowered while the dashboard was down, are not carried over.
        await run_in_threadpool(self.accounts.drop_services, SERVICE)
        while True:
            try:
                for key in self.reconcile():
                    await run_in_threadpool(self.forget, key)
            except Exception as exc:
                print("Control channel error", type(exc).__name__, flush=True)
            await asyncio.sleep(2)
