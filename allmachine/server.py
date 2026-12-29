"""Authenticated dashboard and pull queue. Run one server process per database."""

import asyncio
import base64
import hashlib
import hmac
import io
import json
import re
import secrets
import time
from pathlib import Path
from zipfile import ZipFile

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from . import agent, registry, tools, updates, windows_setup
from .accounts import (
    CONFIRM,
    LAUNCHER_PREFIX,
    RESTORED_PREFIX,
    Accounts,
    digest,
    transaction,
)
from .admin_input import SETUP, Signer
from .app_calls import Calls
from .app_proxy import AppProxy
from .apps import Apps
from .common import PIECE, PROTOCOL, PROTOCOL_HEADER, label, notice_active, web_url
from .control import SERVICE, Control, guard, raises, rank
from .desktop_spec import BUS, prefix
from .desktops import Desktops as ManagedDesktops
from .devices import TEMPORARY_COMMAND, Devices
from .download import (
    cli_package,
    client_zip,
    install_script,
    launcher_update,
    numbered,
    wayland_helper,
)
from .homeassistant import Home
from .homeassistant import Refused as HomeRefused
from .job_files import number
from .notes import Notes
from .notify import Notify, Watch
from .presence import Presence
from .proxmox import PERMISSIONS as PROXMOX_PERMISSIONS
from .proxmox import USER as PROXMOX_USER
from .proxmox import Proxmox, Refused
from .release import (
    PROTOCOL_MINIMUM,
    SERVER_CHANGES,
    SERVER_NEXT,
    SOURCE_URL,
    client_build,
    running_version,
)
from .remote import Desktops
from .retired import remove_chat
from .selfupdate import Updates
from .shares import Shares
from .sites import Sites
from .storage import Storage
from .stream import Desktop
from .truenas import Refused as NasRefused
from .truenas import TrueNAS
from .tunnels import Refused as TunnelRefused
from .tunnels import Tunnels, offered
from .worker import Resources, system_details

ASSETS = Path(__file__).with_name("web")
MAX_LOG = 8192
MAX_BODY = 128 * 1024


def matches(value, expected):
    return isinstance(value, str) and hmac.compare_digest(
        value.encode(), expected.encode()
    )


class Queue:
    def __init__(self, path, machines, storage, sites):
        self.sites = sites
        self.storage = storage
        self.path = path
        self.machines = machines
        # A restart requires workers to announce their mounts again.
        self.live = {}
        self.metrics = {}
        self.systems = (
            {"vm": dict(system_details(), version=running_version())}
            if self.storage.roots
            else {}
        )
        self.monitoring = set()
        self.local_resources = Resources()
        with transaction(path) as db:
            registry.load_registry(db, self.machines)
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY, machine TEXT, project TEXT, task TEXT,
                status TEXT, created INTEGER, updated INTEGER, log TEXT DEFAULT ''
            )""")

        self.agents = agent.AgentJobs(path)

    def update_local(self):
        if self.storage.roots:
            offered, ok = self.storage.refresh()
            self.live["vm"] = (int(time.time()), offered, ok)
            self.metrics["vm"] = self.local_resources.read()

    def project_catalog(self, *, include_private=False):
        result = {}
        for name, (path, location) in self.storage.directories.items():
            result[name] = dict(
                kind=location["kind"].split("/")[0],
                folder=location["name"],
                machine="vm",
                project=path.name,
                mounted=True,
            )
        for pub in sorted(
            self.publications.listings(desktop=not include_private),
            key=lambda p: p.title,
        ):
            for folder in pub.projects:
                suffix = " · " + pub.title
                key = folder[: 128 - len(suffix)].rstrip() + suffix
                if key in result:
                    key = (
                        key[:110]
                        + " · "
                        + hashlib.sha256((pub.identity + folder).encode()).hexdigest()[
                            :12
                        ]
                    )
                result[key] = dict(
                    kind="machine",
                    machine=pub.machine,
                    folder=pub.name,
                    project=folder,
                    mounted=pub.mounted,
                    desktop=pub.desktop,
                    identity=pub.identity,
                )
        return result

    def snapshot(self):
        self.update_local()
        registry.sweep(self)
        now = int(time.time())
        with transaction(self.path) as db:
            self.agents.expire(db)
            machines = []
            for key, info in self.machines.items():
                seen, projects, mounted = self.live.get(key, (0, {}, False))
                machines.append(
                    dict(
                        id=key,
                        name=self.sites.general["server_name"]
                        if self.storage.roots and key == "vm"
                        else info["name"],
                        screen=info.get("screen"),
                        description=info.get("description", ""),
                        # Set for a temporary machine: when it ends by itself.
                        expires=info.get("expires"),
                        online=now - seen < self.sites.general["offline_seconds"],
                        mounted=mounted,
                        monitoring=key in self.monitoring,
                        on_demand=sorted(self.agents.available(self, key)),
                        work=key in self.agents.sessions
                        and agent.permitted(self.sites),
                        metrics=self.metrics.get(key, {})
                        if now - seen < self.sites.general["offline_seconds"]
                        else {},
                        # Client version and platform for the home page card.
                        # Local paths stay out of the dashboard state.
                        system={
                            k: v
                            for k, v in self.systems.get(key, {}).items()
                            if k in ("os", "architecture", "version", "cpus", "session")
                        }
                        if now - seen < self.sites.general["offline_seconds"]
                        else {},
                        projects=projects,
                    )
                )
            jobs = [
                dict(row)
                for row in db.execute(
                    """SELECT jobs.id,machine,project,task AS title,status,created,updated,log,
                        agent_jobs.id IS NOT NULL AS agent, agent_jobs.exit_code, job_stops.state AS cancellation
                        FROM jobs LEFT JOIN agent_jobs USING(id) LEFT JOIN job_stops USING(id)
                        WHERE jobs.id IN (SELECT id FROM jobs ORDER BY id DESC LIMIT ?)
                            OR jobs.id IN (SELECT id FROM jobs WHERE status IN ('queued','running'))
                        ORDER BY jobs.id DESC""",
                    (self.sites.general["history_limit"],),
                )
            ]
        return dict(machines=machines, jobs=jobs)

    def tick(self, body, auth):
        machine = body.get("machine")
        if not label(machine) or (self.storage.roots and machine == "vm"):
            raise HTTPException(401, "Unknown machine")
        # Keep the project map compatible with older clients, ignoring their action lists.
        offered = body.get("projects")
        if not isinstance(offered, dict) or any(
            not label(p) or not isinstance(ts, list) for p, ts in offered.items()
        ):
            raise HTTPException(400, "Invalid project list")
        now = int(time.time())
        mounted = body.get("mounted") is True
        report = body.get("report")
        # A client that runs several jobs sends the rest of them beside the
        # one report that older servers read.
        parallel = body.get("parallel") is True
        reports = [] if report is None else [report]
        if parallel:
            others = body.get("others", [])
            if not isinstance(others, list) or len(others) > 64:
                raise HTTPException(400, "Invalid result")
            reports += others
        metrics = body.get("metrics", {})
        if not isinstance(metrics, dict) or any(
            key not in ("cpu", "memory", "disk")
            or type(value) is not int
            or not 0 <= value <= 100
            for key, value in metrics.items()
        ):
            raise HTTPException(400, "Invalid resource measurements.")
        with transaction(self.path) as db:
            if not registry.authorized(self.machines.get(machine), auth):
                raise HTTPException(401, "Unknown machine")
            self.agents.expire(db)
            self.agents.observe(
                machine,
                body.get("work_session") if agent.permitted(self.sites) else None,
                body.get("shares"),
                body.get("carries") is True,
                parallel,
            )
            self.live[machine] = (
                (0 if body.get("stopped") is True else now),
                {name: [] for name in offered} if mounted else {},
                mounted,
            )
            self.metrics[machine] = metrics
            self.systems.pop(machine, None)
            details = body.get("system")
            if metrics and isinstance(details, dict):
                system = {
                    k: details[k]
                    for k in ("os", "architecture", "version")
                    if label(details.get(k))
                }
                if type(details.get("cpus")) is int and 0 < details["cpus"] < 100000:
                    system["cpus"] = details["cpus"]
                if details.get("session") in ("wayland", "x11", "headless", "windows"):
                    system["session"] = details["session"]
                if mounted and label(body.get("folder")):
                    system["folder"] = body["folder"]
                self.systems[machine] = system
            self.monitoring.discard(machine)
            if not mounted and body.get("monitoring") is True:
                self.monitoring.add(machine)
            stops = []
            for report in reports:
                if (
                    not isinstance(report, dict)
                    or type(report.get("id")) is not int
                    or report.get("status") not in ("running", "success", "failed")
                    or not isinstance(report.get("log"), str)
                ):
                    raise HTTPException(400, "Invalid result")
                # Only the assigned worker can update its running job. Retries are harmless.
                updated = db.execute(
                    """UPDATE jobs SET status=?,log=?,updated=?
                    WHERE id=? AND machine=? AND status='running'""",
                    (
                        report["status"],
                        report["log"][-MAX_LOG:],
                        now,
                        report["id"],
                        machine,
                    ),
                )
                if (
                    updated.rowcount
                    and type(report.get("exit_code")) is int
                    and -256 <= report["exit_code"] <= 255
                ):
                    db.execute(
                        "UPDATE agent_jobs SET exit_code=? WHERE id=?",
                        (report["exit_code"], report["id"]),
                    )
                if updated.rowcount and report["status"] != "running":
                    self.agents.files.end(report["id"])
                if updated.rowcount and "stop_job" in self.agents.handle_stop(db, report):
                    stops.append(report["id"])
            if reports and not parallel:
                return {"stop_job": stops[0]} if stops else {}
            if body.get("stopped") is True:
                return {}
            known = {report["id"] for report in reports}
            running = {
                row["id"]
                for row in db.execute(
                    "SELECT id FROM jobs WHERE machine=? AND status='running'", (machine,)
                )
            }
            # No matching report means the worker lost the job. Do not claim a
            # cancellation was confirmed in that case.
            # Never rerun an uncertain job after an interrupted request or power failure.
            for lost in running - known:
                db.execute("DELETE FROM job_stops WHERE id=?", (lost,))
                db.execute(
                    "UPDATE jobs SET status='interrupted',updated=? WHERE id=?", (now, lost)
                )
            self.agents.files.end_all(machine, known)
            given = []
            for item in db.execute(
                """SELECT id,machine,project,task FROM jobs WHERE machine=?
                AND status='queued' ORDER BY id LIMIT ?""",
                (machine, agent.JOBS if parallel else 1),
            ).fetchall():
                job = self.agents.claim(self, item)
                if job and (
                    job.get("location")
                    or not item["project"]
                    or item["project"] in self.live[machine][1]
                ):
                    db.execute(
                        "UPDATE jobs SET status='running',updated=? WHERE id=?",
                        (now, item["id"]),
                    )
                    given.append(job)
                    continue
                db.execute(
                    "UPDATE jobs SET status='unavailable',updated=? WHERE id=?",
                    (now, item["id"]),
                )
            if parallel:
                return dict(parallel=True, jobs=given, stop_jobs=stops)
            return {"job": given[0]} if given else {}


# Reachable whatever protocol a program speaks, so that it can update.
UPDATE_PATHS = frozenset(
    "/api/" + name
    for name in (
        "launcher-version",
        "launcher-update",
        "launcher-changes",
        "wayland-helper",
        "cli-update",
        "cli-version",
        "bootstrap",
    )
)


def create_app(config, db_path, *, demo=False, setup_token=None, dev_account=None):
    origin = web_url(
        config["url"], demo=demo or config.get("local", False), origin=True
    )

    machines = dict(config.get("machines", {}))
    tokens = []
    for mid, info in machines.items():
        if not label(mid) or not label(info["name"]):
            raise ValueError("Invalid machine name")
        if info.get("screen"):
            web_url(info["screen"])
        tokens.append(info["token"])
    if len(set(tokens)) != len(tokens) or any(
        not s.isascii() or len(s) < 32 or s.startswith("CHANGE") for s in tokens
    ):
        raise ValueError("Use separate random machine keys with at least 32 characters.")
    if config.get("storage"):
        machines["vm"] = {"name": "Allmachine server"}
    accounts = Accounts(db_path, setup_token, demo, dev_account)
    remove_chat(db_path)
    cert = config.get("lan_cert")
    sites = Sites(
        origin,
        config.get("lan_ip"),
        db_path,
        config.get("lan_port", 8791) if cert else None,
        config.get("desktop_url") or None,
        config.get("desktop_port", 8792) if cert else None,
        http_port=config.get("http_port", 8790),
        app_url=config.get("app_url") or None,
    )
    # Plain HTTP is accepted for administration only from the host itself.
    local_origins = tuple(
        f"http://{name}:{config.get('http_port', 8790)}"
        for name in ("127.0.0.1", "localhost")
    )
    graphics = config.get("graphics")
    storage = Storage(db_path, config)
    queue = Queue(db_path, machines, storage, sites)
    shares = Shares(sites, storage, accounts, queue.machines)
    queue.publications = shares.publications
    signer = Signer(Path(db_path).parent)
    desktops = Desktops(accounts, sites, queue, signer=signer)
    terminals = Desktops(accounts, sites, queue, permission="terminal_access")
    tunnels = Tunnels(sites, queue)
    notes = queue.notes = Notes(
        db_path,
        lambda: {key: item["project"] for key, item in queue.project_catalog().items()},
        lambda: sites.general["notes_enabled"],
        open_to=lambda *place: queue.shared_place(*place),
    )

    def known_project(name):
        """The project an agent says it is in, if there is one of that name."""
        return name if label(name) and name in queue.project_catalog() else ""

    def named(kind, origin):
        known = queue.machines if kind == "machine" else managed.items if managed else {}
        return known.get(origin, {}).get("name", origin)

    def shared_place(kind, origin):
        """Whether everybody may know of a place: a desktop can be for administrators only."""
        item = managed.items.get(origin) if managed and kind == "desktop" else None
        return item is None or item["access"] == "shared"

    queue.shared_place = shared_place
    presence = queue.presence = Presence(db_path, known_project)

    def agents_there(body, kind, origin):
        """What an agent may ask, whose origin the caller established."""
        if body.get("op") == "hello":
            return presence.hello(body, kind, origin)
        if body.get("op") == "list":
            # Not even to one that says it is that desktop: they share a connection.
            return presence.overview(named, queue.shared_place)
        if body.get("op") == "projects":
            return dict(projects=notes.projects())
        raise HTTPException(400, "Unknown request for agents.")

    queue.agents_there = agents_there
    installers = {}
    devices = Devices(queue, accounts)
    queue.screens = desktops.online
    queue.terminals = terminals.online
    queue.share_id = shares.identity
    client_version = updates.with_build(updates.VERSION, client_build())
    # What's new, newest first: a build deployed from a commit has notes of its own.
    client_news = [dict(version=number, notes=list(notes)) for number, notes in updates.CHANGES]
    if client_build() and updates.NEXT:
        client_news.insert(0, dict(version=client_version, notes=list(updates.NEXT)))
    server_news = [dict(version=number, notes=list(notes)) for number, notes in SERVER_CHANGES]
    if " build " in running_version() and SERVER_NEXT:
        server_news.insert(0, dict(version=running_version(), notes=list(SERVER_NEXT)))

    queue.details = dict(
        version=running_version(),
        client_version=client_version,
    )
    managed = (
        ManagedDesktops(db_path, graphics)
        if config.get("managed_desktops")
        else None
    )
    if managed:
        managed.start()
        # Looked up once: a purge can take it away at any moment.
        queue.desktop_exists = lambda key: (
            not managed.items.get(key, dict(deleted=True)).get("deleted")
        )
    # Filled in once the application exists; the API reaches it through here.
    control = {}
    proxmox = Proxmox(Path(db_path).parent) if managed and not demo else None
    notify = Notify(Path(db_path).parent) if not demo else None
    home = Home(Path(db_path).parent) if not demo else None
    nas = TrueNAS(Path(db_path).parent) if not demo else None

    def guest_registration(session):
        """How a new Proxmox guest becomes an Allmachine machine.

        session is the hashed session of whoever asked: an administrator, or
        a cloud desktop's service account. The command it makes works once.
        """

        def register(api, item, path, body):
            primary = sites.network["primary"]
            if not primary.startswith("https://"):
                raise ValueError("Set the primary HTTPS address under Web access first.")
            user = body.get("user") or "ubuntu"
            if not isinstance(user, str) or not PROXMOX_USER.fullmatch(user) or user == "root":
                raise ValueError("Name the Linux user in the guest to register as, not root.")
            machine = item["name"][:40]
            if machine in queue.machines or machine == "vm":
                machine = f"{machine}-{item['id']}"
            setup = devices.options(
                "cli",
                dict(
                    id=machine,
                    name=item["name"],
                    settings=dict(
                        worker=True,
                        metrics=True,
                        commands=True,
                        terminal=True,
                        desktop=False,
                        autostart=True,
                        remote_config=False,
                        remote_updates=True,
                        timeout=1800,
                    ),
                ),
            )
            token = secrets.token_urlsafe(32)
            installers[digest(token)] = (
                time.monotonic() + 900, primary, session, "cli", setup, True, "",
            )  # fmt: skip
            command = (
                "curl -fsS --proto '=https' -H 'Authorization: Allmachine-Install "
                + token
                + "' '"
                + primary
                + "/api/install' | sh"
            )
            by_hand = dict(
                machine=machine,
                command=command,
                note=f"Run this once inside the guest, as {user}, within 15 minutes. It installs the Allmachine client with agent commands and the terminal on.",
            )
            if item["kind"] != "vm" or body.get("deliver") == "command":
                return by_hand
            # A virtual machine with the QEMU guest agent can be told directly.
            for _ in range(40):
                try:
                    api.request("POST", path + "/agent/ping", timeout=8)
                    break
                except (ValueError, Refused):
                    time.sleep(3)
            else:
                return dict(
                    by_hand,
                    note="The guest agent did not answer, so nothing was run in the guest. "
                    + by_hand["note"],
                )
            script = f"""set -e
u={user}
id "$u" >/dev/null 2>&1 || useradd -m -s /bin/bash "$u"
if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv curl >/dev/null 2>&1 || true
fi
loginctl enable-linger "$u" 2>/dev/null || true
uid=$(id -u "$u"); n=0
while [ ! -S "/run/user/$uid/bus" ] && [ $n -lt 20 ]; do sleep 1; n=$((n+1)); done
f=$(mktemp)
chown "$u" "$f"
chmod 600 "$f"
cat > "$f" <<'ALLMACHINE_REGISTER'
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
{command}
ALLMACHINE_REGISTER
runuser -l "$u" -s /bin/sh -c "sh $f"
rm -f "$f"
"""
            started = api.request(
                "POST", path + "/agent/exec", {"command": ["sh"], "input-data": script}, 30
            )
            pid = (started or {}).get("pid")
            for _ in range(120):
                time.sleep(3)
                state = api.request("GET", path + "/agent/exec-status", dict(pid=pid), 15)
                if (state or {}).get("exited"):
                    if state.get("exitcode") != 0:
                        tail = re.sub(
                            r"[^ -~\n]", " ", str(state.get("err-data") or state.get("out-data") or "")
                        )[-400:]
                        raise ValueError("Registering inside the guest failed. " + tail)
                    return dict(machine=machine, registered=True)
            raise ValueError("Registering inside the guest did not finish in time.")

        return register
    releases = Updates(db_path) if managed and not demo else None
    abilities = {}

    def host_abilities():
        """What the host operator switched on. Asked once the manager answers."""
        # Asked again now and then: the operator can change .env and recreate
        # the manager without restarting the dashboard.
        if time.monotonic() >= abilities.get("until", 0):
            try:
                abilities.update(managed.call({"op": "abilities"}))
                abilities["until"] = time.monotonic() + 30
            except HTTPException:
                return {}
        return abilities

    apps = (
        Apps(db_path, managed, lambda: host_abilities().get("apps") is True)
        if managed and not demo
        else None
    )
    if apps and proxmox:

        def removed(desktop):
            apps.forget(desktop)
            proxmox.forget(desktop)
            notify.forget(desktop)
            home.forget(desktop)
            nas.forget(desktop)

        managed.removed = removed
        # Desktops deleted before this was taken from them.
        for key, item in managed.items.items():
            if item.get("deleted"):
                proxmox.forget(key)
                notify.forget(key)
                home.forget(key)
                nas.forget(key)
    app_proxy = AppProxy(accounts, sites, apps) if apps else None
    if apps:
        apps.address = lambda: bool(sites.apps)
        apps.calls = Calls(queue, managed)
        apps.calls.notify = notify
        apps.calls.home = home
        apps.calls.nas = nas

    def developer(name):
        """Whether this is a cloud desktop at the Development control level now.

        That level can do anything, by design: it takes the steps that ask a
        person for their password without one.
        """
        if not managed or not name.startswith(SERVICE):
            return False
        item = managed.items.get(name[len(SERVICE) :])
        return bool(item and not item.get("deleted") and item["options"].get("control") == "development")

    accounts.trusted = developer

    def nfs_share(body):
        """Attach or detach an NFS share through the manager. Administrators only."""
        op = body.get("op")
        if op not in ("attach", "detach"):
            raise HTTPException(400, "Invalid storage action.")
        key = body.get("id")
        if op == "detach" and any(
            item["kind"] == "nas/" + str(key) for item in storage.locations
        ):
            raise HTTPException(
                409, "Remove the project locations that use this share first."
            )
        request = dict(op="nfs-" + op, id=key)
        if op == "attach":
            request.update(server=body.get("server"), export=body.get("export"))
        managed.call(request)
        abilities["until"] = 0
        return {k: v for k, v in host_abilities().items() if k != "until"}

    def server_update(body, user):
        op = body.get("op")
        try:
            if op == "channel":
                releases.choose(body.get("channel"))
                releases.check()
            elif op == "check":
                releases.check()
            elif op == "command":
                # Running desktops go back from the command of a commit to the server's.
                try:
                    tools.back()
                except OSError:
                    raise ValueError("The command could not be changed. Try again in a moment.") from None
            elif op == "install":
                if not host_abilities().get("update"):
                    raise ValueError(
                        "Updating from the dashboard is off on this host. Set SELF_UPDATE=1 on the container."
                    )
                request = releases.request(body.get("version"))
                managed.check_jobs()
                if host_abilities().get("history") and control:
                    request["by"] = control["channel"].called(user["name"])
                managed.call(request)
            else:
                raise ValueError("Invalid update action.")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return updates_state()

    def updates_state():
        """The server's version and updates, and a command published from a commit."""
        return dict(releases.describe(host_abilities(), customized), command=tools.read().get("about"))

    # Every installation runs the same image, so a published one always fits.
    customized = False
    stream = (
        Desktop(accounts, sites, config.get("desktop_key", ""), managed)
        if managed or config.get("desktop_key")
        else None
    )
    external = web_url(config["desktop"]) if config.get("desktop") else None
    desktop = "/desktop/" if stream else external

    def session_response(site, token, lifetime):
        response = JSONResponse({})
        response.set_cookie(
            site.cookie,
            token,
            max_age=lifetime,
            httponly=True,
            secure=site.secure,
            samesite="strict",
        )
        return response

    async def job_file(request):
        """A piece of a file that belongs to the job a computer is running.

        Its key and the job are checked before anything is read, as a piece is
        larger than any other request may be.
        """
        asked = request.query_params
        machine = asked.get("machine")
        try:
            job, which, at = (number(asked.get(name)) for name in ("job", "file", "offset"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        key = request.headers.get("authorization")

        def allowed():
            with transaction(db_path) as db:
                return (
                    label(machine)
                    and registry.authorized(queue.machines.get(machine), key)
                    and agent.permitted(sites)
                    and db.execute(
                        "SELECT 1 FROM jobs WHERE id=? AND machine=? AND status='running'", (job, machine)
                    ).fetchone()
                )

        if not await run_in_threadpool(allowed):
            raise HTTPException(403, "This computer runs no such job.")
        files = queue.agents.files
        try:
            if asked.get("to") != "server":
                data, size = await run_in_threadpool(files.given, job, machine, which, at)
                return Response(data, media_type="application/octet-stream", headers={"X-Size": str(size)})
            data = bytearray()
            async for part in request.stream():
                data.extend(part)
                if len(data) > PIECE:
                    raise HTTPException(413)
            await run_in_threadpool(
                files.taken, job, machine, which, at, bytes(data), asked.get("last") == "1"
            )
            return JSONResponse({})
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    def package(kind, user, origin):
        primary = sites.network["primary"]
        target = primary if sites.general["client_address"] == "primary" else origin
        if kind in ("cli", "temporary", "temporary-windows"):
            return cli_package(
                primary if primary.startswith("https://") else target,
                desktop=kind != "cli",
            )
        # The Windows client is the graphical client, installed another way.
        current = managed.default_url(user) if managed and user else desktop
        return client_zip(
            target,
            current if not demo else origin,
            primary if primary.startswith("https://") else None,
        )

    async def api(request):
        action = request.path_params["action"]
        site = request.state.site
        sid = request.cookies.get(site.cookie, "")
        source = request.client.host if request.client else ""
        if action == "install" and request.method == "GET" and not demo:
            auth = request.headers.get("authorization", "")
            if not site.secure or not auth.startswith("Allmachine-Install "):
                raise HTTPException(
                    403, "Use an HTTPS install command from Clients in the dashboard."
                )
            # Consume before any await. The capability grants exactly one
            # installer and never contains the dashboard cookie or machine key.
            ticket = installers.pop(digest(auth.split(" ", 1)[1]), None)
            if not ticket or ticket[0] <= time.monotonic() or ticket[1] != site.origin:
                raise HTTPException(403, "Copy a new install command under Clients in the dashboard.")
            _, origin, session, kind, setup, approved, _ = ticket
            owner = await run_in_threadpool(accounts.session_user, session)
            if not sites.permits("client_access", owner):
                raise HTTPException(403, "Installer access has expired.")
            if setup and (
                owner["role"] != "admin" or sites.network["primary"] != origin
            ):
                raise HTTPException(403, "Profile access has changed.")
            enrollment = devices.issue(setup, origin, session) if setup else None
            payload = await run_in_threadpool(package, kind, owner, origin)
            return PlainTextResponse(
                install_script(kind, payload, enrollment, approved=approved is True),
                media_type="text/x-shellscript",
            )
        if action == "control-login" and request.method == "GET" and control:
            # A cloud desktop with the Development control level asked for a
            # web session. The single-use ticket came over that desktop's own
            # channel; nothing typed by a person is accepted here.
            lifetime = sites.general["session_hours"] * 3600
            token = (
                await run_in_threadpool(
                    control["channel"].redeem,
                    request.query_params.get("ticket", ""),
                    lifetime,
                )
                if site.origin == sites.network["primary"]
                else None
            )
            if not token:
                raise HTTPException(403, "This sign-in link has expired or was used.")
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(
                site.cookie,
                token,
                max_age=lifetime,
                httponly=True,
                secure=site.secure,
                samesite="strict",
            )
            return response
        if action == "bootstrap" and request.method == "GET":
            return JSONResponse(
                dict(
                    setup=bool(accounts.token),
                )
            )
        if (
            action
            in (
                "launcher-version",
                "launcher-update",
                "launcher-changes",
                "wayland-helper",
                "cli-update",
                "cli-version",
            )
            and request.method == "GET"
            and not demo
            and sites.general["updates"]
            and site.secure
        ):
            if action == "launcher-changes":
                return JSONResponse(client_news)
            if action in ("cli-update", "cli-version"):
                payload = cli_package(site.origin)
                if action == "cli-version":
                    return JSONResponse(numbered(payload))
                return Response(payload, media_type="application/octet-stream")
            helper, archive = wayland_helper()
            if action == "wayland-helper":
                if not helper:
                    raise HTTPException(404, "COSMIC helper unavailable.")
                return Response(archive, media_type="application/zip")
            manifest, payload = launcher_update()
            if action == "launcher-version":
                return JSONResponse(
                    dict(manifest, wayland_helper=helper) if helper else manifest
                )
            return Response(payload, media_type="application/zip")
        restored = sid.startswith(RESTORED_PREFIX)
        if restored and (
            not site.secure
            or action
            not in (
                "client-info",
                "state",
                "renew-launcher",
                "share-ticket",
                "publish-folder",
                "folder-sync",
                "work-target",
                # Cloud apps as the client shows them: to see, open and press
                # their own buttons. What decides about an app is not here.
                "client-apps",
                "client-app-icon",
                "client-app-action",
                "logout",
                "login",
                "resume-launcher",
                "forget-launcher",
            )
        ):
            raise HTTPException(403, "Sign in directly for this operation.")
        user = (
            {"name": "demo", "role": "admin"}
            if demo
            else await run_in_threadpool(accounts.user, sid, launcher=True)
        )
        admin = user and user["role"] == "admin"
        operator = user and user["role"] in ("admin", "operator")
        current_desktop = managed.default_url(user) if managed and user else desktop
        can_cancel = bool(
            not demo
            and site.secure
            and operator
            and sites.permits("command_access", user)
            and sites.permits("desktop_access", user)
        )
        if request.method == "GET":
            if action == "app-open" and apps:
                key = request.query_params.get("id", "")
                if not sites.apps:
                    raise HTTPException(404)
                if not apps.opens(key, user):
                    # Signed out, or not for this account: the dashboard says so.
                    return RedirectResponse("/", 303)
                return RedirectResponse(app_proxy.link(sid, key), 303)
            if not user:
                raise HTTPException(401)
            if action == "notes" and not demo:
                if not admin:
                    raise HTTPException(403, "Only an administrator reads the notes here.")
                reply = await run_in_threadpool(notes.overview, request.query_params.get("words", ""))
                for entry in reply["notes"]:
                    known = queue.machines if entry["kind"] == "machine" else managed.items if managed else {}
                    entry["origin_name"] = known.get(entry["origin"], {}).get("name", entry["origin"])
                return JSONResponse(reply)
            if action == "client-apps" and apps:
                shown = await run_in_threadpool(apps.for_client, user)
                if shown is None:
                    raise HTTPException(403, "Cloud apps are not available to this account.")
                return JSONResponse(dict(apps=shown, address=bool(apps.address())))
            if action == "client-app-icon" and apps and apps.sees(user):
                found = await run_in_threadpool(apps.icon, request.query_params.get("id"))
                if not found:
                    raise HTTPException(404)
                return JSONResponse(dict(data=base64.b64encode(found[1]).decode()))
            if action == "app-icon" and apps:
                found = (
                    await run_in_threadpool(apps.icon, request.query_params.get("id"))
                    if apps.sees(user)
                    else None
                )
                if not found:
                    raise HTTPException(404)
                return Response(found[1], media_type=found[0])
            if action == "deployments" and control:
                if not admin:
                    raise HTTPException(403, "Only an administrator sees the deployments.")
                return JSONResponse(await run_in_threadpool(control["channel"].deployments))
            if action == "changes":
                # What's new for anyone signed in: version notes only.
                return JSONResponse(
                    dict(
                        server_version=running_version(),
                        client_version=client_version,
                        source=SOURCE_URL,
                        # The newest entry is what runs, also in an edge build of it.
                        running=server_news[0]["version"],
                        server=server_news,
                        client=client_news,
                    )
                )
            if (
                action == "certificate"
                and cert
                and sites.permits("desktop_access", user)
            ):
                return Response(
                    cert["pem"],
                    media_type="application/x-pem-file",
                    headers={
                        "Content-Disposition": 'attachment; filename="Allmachine-LAN.crt"'
                    },
                )
            if action == "client-info" and not demo:
                if not site.secure or not sites.permits("client_access", user):
                    raise HTTPException(403, "Use an approved account over HTTPS.")
                direct = sites.direct and sites.network["lan_enabled"]
                locations = []
                if operator:
                    for record in await run_in_threadpool(storage.describe):
                        item = {
                            k: record[k]
                            for k in (
                                "name",
                                "kind",
                                "filesystem",
                                "available",
                                "count",
                            )
                        }
                        if shares.permitted(user):
                            item["share"] = shares.identity(record)
                        locations.append(item)
                if shares.permitted(user):
                    locations.extend(
                        pub.location() for pub in queue.publications.listings()
                    )
                return JSONResponse(
                    dict(
                        me=user,
                        locations=locations,
                        persistent_days=sites.general["launcher_days"]
                        if sites.general["renew_launchers"]
                        else 0,
                        renew_launcher=sid.startswith(LAUNCHER_PREFIX)
                        and sites.general["renew_launchers"],
                        can_publish=shares.permitted(user),
                        desktop_mounts=queue.publications.desktop_enabled()
                        and sites.permits("desktop_access", user),
                        desktop=current_desktop
                        if sites.permits("desktop_access", user)
                        else None,
                        desktops=managed.shortcuts(user)
                        if managed and sites.permits("desktop_access", user)
                        else [],
                        apps=await run_in_threadpool(apps.for_client, user, short=True) if apps else None,
                        protocol=dict(current=PROTOCOL, minimum=PROTOCOL_MINIMUM),
                        lan=sites.direct.origin if direct else None,
                        certificate=cert["pem"] if direct else None,
                        primary=sites.network["primary"],
                        can_share=sites.general["remote_access"] != "off",
                        can_terminal=sites.general["terminal_access"] != "off",
                        can_tunnel=tunnels.enabled(),
                        agent_commands=agent.permitted(sites),
                        can_register=bool(
                            admin
                            and not restored
                            and sites.network["primary"].startswith("https://")
                        ),
                    )
                )
            if action == "state":
                state = await run_in_threadpool(queue.snapshot)
                if restored:
                    return JSONResponse(
                        dict(
                            machines=[
                                {
                                    key: m[key]
                                    for key in ("id", "name", "online", "metrics")
                                    if key in m
                                }
                                for m in state["machines"]
                            ]
                        )
                    )
                if user["role"] == "viewer":
                    # A viewer sees that a machine exists and whether it is
                    # online, not what it runs.
                    state = dict(
                        state,
                        machines=[
                            {k: v for k, v in m.items() if k != "system"}
                            for m in state["machines"]
                        ],
                    )
                can_mount = site.secure and shares.permitted(user)
                catalog = queue.project_catalog(include_private=can_mount)
                if not can_mount:
                    catalog = {
                        key: info
                        for key, info in catalog.items()
                        if info["kind"] != "machine"
                    }
                for info in catalog.values():
                    info.pop("identity", None)
                state["project_sources"] = catalog
                if can_mount:
                    state["machine_folders"] = [
                        dict(
                            name=p.name,
                            machine=p.machine,
                            desktop=p.desktop,
                            mounted=p.mounted,
                        )
                        for p in queue.publications.listings()
                    ]
                for machine in state["machines"]:
                    if not can_mount:
                        machine["on_demand"] = [
                            name for name in machine["on_demand"] if name in catalog
                        ]
                    terminal = terminals.online.get(machine["id"])
                    if (
                        terminal
                        and site.secure
                        and sites.permits("terminal_access", user)
                    ):
                        machine["terminal"] = "busy" if terminal.viewing else "ready"
                    tunnel = tunnels.links.get(("machine", machine["id"]))
                    if tunnel and tunnels.enabled():
                        # The ports this computer allows to be reached.
                        machine["tunnel_ports"] = offered(tunnel)
                    screen = desktops.online.get(machine["id"])
                    if screen and site.secure and sites.permits("remote_access", user):
                        machine["remote"] = "busy" if screen.viewing else "ready"
                if not operator:
                    for m in state["machines"]:
                        m.update(
                            screen=None,
                            description="",
                            metrics={},
                            projects={k: [] for k in m["projects"]},
                        )
                        m.pop("tunnel_ports", None)
                    for job in state["jobs"]:
                        job["log"] = "Operator access required."
                return JSONResponse(
                    dict(
                        **state,
                        me=user,
                        home=[] if demo else await run_in_threadpool(accounts.home, user["name"]),
                        desktop=current_desktop
                        if sites.permits("desktop_access", user)
                        else None,
                        lan_desktop=sites.direct.origin
                        + (current_desktop if managed else "/desktop/")
                        if sites.direct
                        and current_desktop
                        and sites.network["lan_enabled"]
                        and sites.permits("desktop_access", user)
                        else None,
                        has_manager=bool(managed and admin),
                        desktops=managed.visible(user)
                        if managed and sites.permits("desktop_access", user)
                        # The demo shows what the section looks like. Nothing runs.
                        else [
                            dict(
                                id="main",
                                name="Agent desktop",
                                url="/desktop/",
                                status="healthy",
                                workspace=True,
                            ),
                            dict(
                                id="d" + "0" * 16,
                                name="Design studio",
                                url="/desktop-d" + "0" * 16 + "/",
                                status="exited",
                                workspace=False,
                            ),
                        ]
                        if demo
                        else [],
                        apps=await run_in_threadpool(apps.visible, user) if apps else [],
                        can_download=sites.permits("client_access", user),
                        windows_setup=windows_setup.size(),
                        nas=nas.card() if admin and nas else None,
                        agents=await run_in_threadpool(
                            presence.overview, named, (lambda *place: True) if admin else shared_place
                        )
                        if not demo and sites.permits("command_access", user)
                        else None,
                        can_notes=bool(admin and not demo and notes.enabled()),
                        client_version=client_version,
                        server_version=running_version(),
                        can_choose_worker=sites.permits("command_access", user),
                        can_cancel_jobs=can_cancel,
                        preferred_machine=queue.agents.preferred(queue),
                        desktop_targets={
                            key: queue.agents.preferred(queue, key)
                            for key in managed.items
                            if managed.allowed(key, user)
                        }
                        if managed and sites.permits("desktop_access", user)
                        else {},
                        demo=demo,
                        storage=(
                            "multiple"
                            if len(storage.locations) > 1
                            else storage.selected
                            and storage.selected["kind"].split("/")[0]
                        ),
                    )
                )
            if action == "device-status" and not demo:
                if not admin or not site.secure:
                    raise HTTPException(403, "Use the HTTPS admin dashboard.")
                return JSONResponse(
                    dict(
                        installations=await run_in_threadpool(
                            devices.list, folders=shares.permitted(user)
                        ),
                        updates=sites.general["updates"],
                        version=client_version,
                    )
                )
            if action == "settings" and not demo:
                return JSONResponse(
                    dict(
                        users=await run_in_threadpool(accounts.users) if admin else [],
                        saved_logins=await run_in_threadpool(accounts.saved, user)
                        if site.secure
                        else [],
                        roots=list(storage.roots) if admin else [],
                        selected=storage.selected if admin else None,
                        locations=await run_in_threadpool(storage.describe)
                        if admin
                        else [],
                        configuration=sites.describe() if admin else None,
                        installations=await run_in_threadpool(
                            devices.list, folders=shares.permitted(user)
                        )
                        if admin and site.secure
                        else {},
                        desktops=managed.describe(user) if admin and managed else None,
                        proxmox=proxmox.public() if admin and proxmox else None,
                        gotify=notify.public() if admin and notify else None,
                        homeassistant=home.public() if admin and home else None,
                        truenas=nas.public() if admin and nas else None,
                        apps=await run_in_threadpool(apps.describe) if admin and apps else None,
                        # What the setup on a Windows computer shows too, to be compared.
                        admin_input=await run_in_threadpool(signer.fingerprint)
                        if admin and site.secure and SETUP.is_file()
                        else None,
                        tunnels=tunnels.describe() if admin else None,
                        host=await run_in_threadpool(
                            lambda: {
                                k: v for k, v in host_abilities().items() if k != "until"
                            }
                        )
                        if admin and managed
                        else {},
                        server_update=await run_in_threadpool(
                            updates_state
                        )
                        if admin and releases
                        else None,
                        deployment=Control.deploy_status() if admin and control else None,
                        control_log=await run_in_threadpool(
                            control["channel"].recent
                        )
                        if admin and control
                        else [],
                        graphics=(
                            managed.graphics() if managed else graphics.describe()
                        )
                        if admin and graphics
                        else None,
                        container=dict(
                            project_gid=config.get("project_gid", 1000),
                            bind_address=config.get("bind_address", "127.0.0.1"),
                            lan_ip=config.get("lan_ip") or "",
                            lan_port=config.get("lan_port", 8791),
                        )
                        if admin
                        else None,
                        fingerprint=cert["fingerprint"]
                        if cert and sites.permits("desktop_access", user)
                        else None,
                    )
                )
            if action == "windows-setup" and windows_setup.available():
                if not sites.permits("client_access", user):
                    raise HTTPException(403, "Client downloads are restricted.")
                payload = await run_in_threadpool(package, "windows", user, site.origin)
                with ZipFile(io.BytesIO(payload)) as archive:
                    target = json.loads(archive.read("Allmachine/site.json"))["url"]
                size, pieces = windows_setup.installer(payload, target)
                return StreamingResponse(
                    pieces,
                    media_type="application/vnd.microsoft.portable-executable",
                    headers={
                        "Content-Disposition": 'attachment; filename="Allmachine-Setup.exe"',
                        "Content-Length": str(size),
                    },
                )
            if action in ("client", "cli"):
                if not sites.permits("client_access", user):
                    raise HTTPException(403, "Client downloads are restricted.")
                name = (
                    "allmachine-cli.pyz" if action == "cli" else "Allmachine-Linux.zip"
                )
                return Response(
                    await run_in_threadpool(package, action, user, site.origin),
                    media_type="application/octet-stream"
                    if action == "cli"
                    else "application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'},
                )
            raise HTTPException(404)

        if request.method != "POST":
            raise HTTPException(405)
        if action == "chat-machine":
            # Clients before 0.23.0 still have the command. This ends it, with a reason.
            # They read it from JSON.
            return JSONResponse(dict(detail="The chat was removed from Allmachine."), 410)
        if action == "job-file" and not demo:
            return await job_file(request)
        # A registered computer's own calls carry its key, not a browser's
        # session, so there is no page whose origin could be checked.
        if action not in ("worker", "notes-machine", "agents-machine") and request.headers.get("origin") != site.origin:
            raise HTTPException(403, "Unexpected site")
        if request.headers.get("content-type") != "application/json":
            raise HTTPException(415)
        data = bytearray()
        async for part in request.stream():
            data.extend(part)
            if len(data) > MAX_BODY:
                raise HTTPException(413)
        try:
            body = json.loads(data)
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            raise HTTPException(400, "Expected JSON object") from None
        if action == "worker":
            reply = await run_in_threadpool(
                queue.tick, body, request.headers.get("authorization")
            )
            if not demo and notice_active(BUS / "deploying"):
                reply["deploying"] = True
            return JSONResponse(reply)
        if action in ("notes-machine", "agents-machine") and not demo:
            # An agent on a registered computer, known by that computer's key.
            machine = body.get("machine")
            info = queue.machines.get(machine) if label(machine) else None
            if not registry.authorized(info, request.headers.get("authorization")):
                raise HTTPException(403, "Registration revoked.")
            if info.get("expires"):
                raise HTTPException(403, "A temporary machine takes no part in this.")
            answer = notes.handle if action == "notes-machine" else agents_there
            return JSONResponse(await run_in_threadpool(answer, body, "machine", machine))
        if action in ("resume-launcher", "forget-launcher") and not demo:
            if not site.secure:
                raise HTTPException(403, "Use HTTPS to restore a client session.")
            if action == "forget-launcher":
                await run_in_threadpool(
                    accounts.forget_secret, body.get("secret"), site.origin
                )
                return JSONResponse({})
            lifetime = sites.general["session_hours"] * 3600
            token = await run_in_threadpool(
                accounts.resume, body.get("secret"), site.origin, sites, lifetime
            )
            return session_response(site, token, lifetime)
        if action == "admin-input-setup" and not demo:
            # A registered computer fetches what its owner starts there. Nothing secret.
            machine, key = body.get("machine"), body.get("key")
            info = queue.machines.get(machine) if label(machine) else None
            if not site.secure or not info or not isinstance(key, str) or not registry.authorized(info, "Bearer " + key):
                raise HTTPException(401, "Registration revoked.")
            if info.get("expires") or not SETUP.is_file():
                raise HTTPException(404, "This server has no helper for administrator windows.")
            setup = await run_in_threadpool(SETUP.read_bytes)
            return JSONResponse(
                dict(key=signer.public().hex(), fingerprint=signer.fingerprint(), setup=base64.b64encode(setup).decode())
            )
        if action in ("device-enroll", "device-poll", "device-temporary") and not demo:
            if not site.secure:
                raise HTTPException(403, "Use HTTPS to manage devices.")
            if action == "device-temporary":
                # A temporary machine asking how long it has, or leaving early.
                machine, key = body.get("machine"), body.get("key")
                if body.get("op") == "end":
                    return JSONResponse(
                        await run_in_threadpool(registry.end, queue, machine, key)
                    )
                info = queue.machines.get(machine) if label(machine) else None
                if (
                    not info
                    or not info.get("expires")
                    or not isinstance(key, str)
                    or not registry.authorized(info, "Bearer " + key)
                ):
                    # 401, like any machine channel, so the client knows it is over.
                    raise HTTPException(401, "Registration revoked.")
                return JSONResponse(dict(expires=info["expires"]))
            if action == "device-enroll":
                return JSONResponse(
                    await run_in_threadpool(devices.enroll, body, site.origin)
                )
            return JSONResponse(
                await run_in_threadpool(devices.action, body, poll=True)
            )
        if action == "storage-check" and (
            admin or (accounts.token and matches(body.get("token"), accounts.token))
        ):
            return JSONResponse(
                await run_in_threadpool(storage.probe, body.get("storage"))
            )
        if action in ("login", "setup", "password") and not demo:
            if action == "password" and not user:
                raise HTTPException(401)
            initialize = None
            if action == "setup" and storage.roots and "storage" in body:
                if not accounts.token or not matches(body.get("token"), accounts.token):
                    raise HTTPException(
                        403, "Check the latest setup token in Docker logs."
                    )
                location = await run_in_threadpool(storage.resolve, body.get("storage"))

                def initialize(db):
                    storage.save(db, location)

            lifetime = sites.general["session_hours"] * 3600
            token = await run_in_threadpool(
                accounts.change,
                action,
                body,
                user,
                initialize,
                lifetime,
                launcher=site.secure and body.get("launcher") is True,
                source=source,
            )
            return session_response(site, token, lifetime)
        if not user:
            raise HTTPException(401)
        if action == "install-link" and not demo:
            if not site.secure or not sites.permits("client_access", user):
                raise HTTPException(403, "Use an authorized HTTPS dashboard.")
            kind = body.get("kind")
            brief = kind in ("temporary", "temporary-windows")
            if not brief and kind not in ("client", "cli", "windows"):
                raise HTTPException(400, "Choose a client.")
            if brief and body.get("setup") is None:
                raise HTTPException(400, "Check the temporary machine's settings.")
            now = time.monotonic()
            for code, ticket in list(installers.items()):
                if ticket[0] <= now:
                    installers.pop(code)
            mine = sum(ticket[6] == user["name"] for ticket in installers.values())
            if len(installers) >= 512 or mine >= 32:
                raise HTTPException(
                    429, "Wait a few minutes before requesting another installer."
                )
            primary = sites.network["primary"]
            origin = primary if primary.startswith("https://") else site.origin
            token = secrets.token_urlsafe(32)
            setup = None
            if body.get("setup") is not None:
                if not admin or not primary.startswith("https://"):
                    raise HTTPException(
                        403,
                        "Administrator access and a primary HTTPS address are required.",
                    )
                # The Windows client is the graphical client on another system.
                setup = devices.options(
                    "client" if kind == "windows" else "temporary" if brief else kind,
                    body["setup"],
                )
            # A temporary command is often sent to someone else to run.
            valid = TEMPORARY_COMMAND if brief else 600
            # Not approved: the person at the computer is asked. Then whose it is.
            installers[digest(token)] = (
                now + valid, origin, digest(sid), kind, setup, False, user["name"],
            )  # fmt: skip
            return JSONResponse(dict(url=origin + "/api/install", token=token))
        if action in ("folder-sync", "device-folders") and not demo:
            if (
                not site.secure
                or not shares.permitted(user)
                or (action == "device-folders" and not admin)
            ):
                raise HTTPException(
                    403, "Folder management requires an approved HTTPS session."
                )
            return JSONResponse(
                await run_in_threadpool(
                    devices.folders,
                    body,
                    user,
                    sync=action == "folder-sync",
                    desktop=queue.publications.desktop_enabled()
                    and sites.permits("desktop_access", user),
                )
            )
        if action == "remember-launcher" and not demo and site.secure:
            return JSONResponse(
                await run_in_threadpool(
                    accounts.remember, sid, site.origin, body, sites, queue.machines
                )
            )
        if action == "revoke-launcher" and not demo and site.secure:
            await run_in_threadpool(accounts.revoke, user, body.get("id"))
            return JSONResponse({})
        if action == "renew-launcher" and not demo:
            if (
                not site.secure
                or not sites.permits("client_access", user)
                or not sid.startswith(LAUNCHER_PREFIX)
            ):
                raise HTTPException(403, "Only an authorized HTTPS client can renew.")
            if not sites.general["renew_launchers"]:
                return JSONResponse({"disabled": True})
            lifetime = sites.general["session_hours"] * 3600
            await run_in_threadpool(
                accounts.renew_launcher, sid, lifetime, sites.general["launcher_days"]
            )
            return session_response(site, sid, lifetime)
        if action == "logout":
            await run_in_threadpool(accounts.logout, sid)
            response = JSONResponse({})
            response.delete_cookie(
                site.cookie, secure=site.secure, httponly=True, samesite="strict"
            )
            return response
        if action in ("share-ticket", "publish-folder") and not demo:
            return JSONResponse(
                shares.ticket(site, user, sid, body, publish=action == "publish-folder")
            )
        if action == "agents" and not demo:
            if not admin:
                raise HTTPException(403, "Only an administrator writes to every agent.")
            author = control["channel"].called(user["name"]) if control else user["name"]
            return JSONResponse(await run_in_threadpool(presence.tell, body, author))
        if action == "notes" and not demo:
            if not admin:
                raise HTTPException(403, "Only an administrator deletes notes here.")
            if body.get("op") != "remove":
                raise HTTPException(400, "Notes can only be deleted here.")
            return JSONResponse(await run_in_threadpool(notes.remove, body))
        if action == "tunnel-config" and not demo:
            # A computer's own settings, changed by asking that computer. It
            # agrees only where its owner allowed remote configuration.
            if not admin or not site.secure:
                raise HTTPException(403, "Only an administrator on HTTPS configures port tunnels.")
            if set(body) != {"machine", "settings"}:
                raise HTTPException(400, "Supply a machine and its settings.")
            try:
                return JSONResponse(await tunnels.configure(body["machine"], body["settings"]))
            except TunnelRefused as exc:
                raise HTTPException(409, str(exc)) from exc
        if action == "tunnel-close" and not demo:
            if not admin:
                raise HTTPException(403, "Only an administrator closes port tunnels.")
            if set(body) != {"id"} or not isinstance(body["id"], str):
                raise HTTPException(400, "Supply only a tunnel ID.")
            return JSONResponse(dict(closed=await tunnels.close(body["id"])))
        if action == "cancel-job":
            if not can_cancel:
                raise HTTPException(
                    403, "Use an authorized HTTPS desktop session to cancel jobs."
                )
            if set(body) != {"id"}:
                raise HTTPException(400, "Supply only a job ID.")
            return JSONResponse(
                await run_in_threadpool(queue.agents.cancel, queue, body["id"])
            )
        if action == "work-target" and not demo:
            if (
                not site.secure
                or not sites.permits("command_access", user)
                or not sites.permits("desktop_access", user)
            ):
                raise HTTPException(403, "Use an authorized HTTPS desktop session.")
            key = body.get("desktop_id", "main")
            if (
                not isinstance(key, str)
                or (not managed and key != "main")
                or (
                    managed
                    and (
                        not managed.allowed(key, user)
                        or not managed.items[key]["options"]["workspace"]
                    )
                )
            ):
                raise HTTPException(
                    403, "Choose a desktop connected to the shared workspace."
                )
            if user["name"].startswith(SERVICE):
                held = [
                    managed.items.get(name, {}).get("options", {}).get("control", "off")
                    for name in (user["name"][len(SERVICE) :], key)
                ]
                if rank(held[1]) > rank(held[0]):
                    raise HTTPException(
                        403, "That cloud desktop has a higher control level than this one."
                    )
            return JSONResponse(
                await run_in_threadpool(
                    queue.agents.choose, queue, body.get("machine"), key
                )
            )
        if action == "home-order" and not demo:
            # Everybody arranges the home page for themselves.
            return JSONResponse(
                dict(home=await run_in_threadpool(accounts.arrange, user["name"], body.get("order")))
            )
        if action == "client-app-action" and apps and not demo:
            service = user["name"].startswith(SERVICE) and not developer(user["name"])
            if not site.secure or service or not apps.sees(user):
                raise HTTPException(403, "Cloud apps are not available to this account.")
            try:
                return JSONResponse(
                    await run_in_threadpool(
                        apps.person, dict(op="action", id=body.get("id"), action=body.get("action")), user["name"]
                    )
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        if not admin or demo:
            raise HTTPException(403, "Administrator access required.")
        if action == "device-config":
            if not site.secure:
                raise HTTPException(403, "Use HTTPS to manage devices.")
            return JSONResponse(await run_in_threadpool(devices.action, body))
        if action == "admin-input":
            # Control of windows with administrator rights, for the viewer open now.
            if not site.secure or not sites.permits("remote_access", user):
                raise HTTPException(403, "Use the HTTPS dashboard to control a computer.")
            machine = body.get("machine")
            await run_in_threadpool(accounts.confirm, user, body.get("authorize"), source)
            try:
                await desktops.allow_admin(machine if label(machine) else "", request.cookies.get(site.cookie, ""))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            print(f"{user['name']} was allowed to control administrator windows on {machine}.", flush=True)
            return JSONResponse({})
        if action == "browse":
            return JSONResponse(
                await run_in_threadpool(storage.browse, body.get("storage"))
            )
        if action in ("desktops", "graphics") and managed:
            if not site.secure and site.origin not in local_origins:
                raise HTTPException(403, "Use the HTTPS dashboard to manage desktops.")
            limit = None
            if not user["name"].startswith(SERVICE) and raises(body, managed.items):
                # Giving a desktop more control over Allmachine is confirmed
                # with the administrator's own password.
                await run_in_threadpool(
                    accounts.confirm, user, body.get("authorize"), source
                )
                # The password goes no further than the check.
                body = {k: v for k, v in body.items() if k != "authorize"}
            elif not user["name"].startswith(SERVICE):
                # Judged again on the state the change is applied to.
                def limit(request, items):
                    if raises(request, items):
                        raise PermissionError(CONFIRM)
                    return request

            if user["name"].startswith(SERVICE):
                # A cloud desktop, over its control channel or its web
                # session, is held to its level. The limit is applied inside
                # the change, on the state the change is made to.
                actor = user["name"][len(SERVICE) :]

                def limit(request, items):
                    held = items.get(actor, {}).get("options", {}).get("control", "off")
                    return guard(request, items, held)

            try:
                if action == "graphics":
                    # A change of the default desktop, and held to the same limit.
                    return JSONResponse(
                        dict(
                            restarting=await run_in_threadpool(
                                managed.update_graphics, body, limit
                            )
                        )
                    )
                return JSONResponse(await run_in_threadpool(managed.change, body, limit))
            except PermissionError as exc:
                raise HTTPException(
                    428 if str(exc) == CONFIRM else 403, str(exc)
                ) from exc
        if action == "apps" and apps:
            if not site.secure and site.origin not in local_origins:
                raise HTTPException(403, "Use the HTTPS dashboard to manage apps.")
            trusted = developer(user["name"])
            if user["name"].startswith(SERVICE) and not trusted:
                # Letting code run that nobody reviewed is a person's to decide,
                # or a desktop's at the level that can do anything.
                raise HTTPException(403, "A person has to do this on the dashboard.")
            confirmed = trusted or "authorize" in body
            if confirmed:
                await run_in_threadpool(accounts.confirm, user, body.get("authorize"), source)
                # The password goes no further than the check.
                body = {k: v for k, v in body.items() if k != "authorize"}
            try:
                return JSONResponse(
                    await run_in_threadpool(apps.person, body, user["name"], confirmed)
                )
            except PermissionError as exc:
                raise HTTPException(428, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        if action == "graphics" and graphics:
            changed = await run_in_threadpool(graphics.save, body, db_path)
            if changed:
                # Finish the HTTP response before the supervisor stops this container.
                asyncio.get_running_loop().call_later(1, graphics.restart)
            return JSONResponse(dict(restarting=changed))
        if (
            action in ("nfs", "server-update")
            and not site.secure
            and site.origin not in local_origins
        ):
            raise HTTPException(403, "Use the HTTPS dashboard for this.")
        if action == "gotify" and notify:
            if not site.secure and site.origin not in local_origins:
                raise HTTPException(403, "Use the HTTPS dashboard for this.")
            if user["name"].startswith(SERVICE) and not developer(user["name"]):
                # Where messages go is a person's to choose, whatever a desktop may.
                raise HTTPException(403, "A person has to do this on the dashboard.")
            act = {"configure": lambda: notify.configure(body), "disconnect": notify.disconnect, "test": notify.test}
            if body.get("op") not in act:
                raise HTTPException(400, "Choose a valid action.")
            try:
                return JSONResponse(await run_in_threadpool(act[body["op"]]))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        if action == "truenas" and nas:
            if not site.secure and site.origin not in local_origins:
                raise HTTPException(403, "Use the HTTPS dashboard for this.")
            if user["name"].startswith(SERVICE) and not developer(user["name"]):
                # A credential is stored, and a desktop is given power over the storage.
                raise HTTPException(403, "A person has to do this on the dashboard.")
            op = body.get("op")
            try:
                if op == "probe":
                    return JSONResponse(await run_in_threadpool(nas.probe, body))
                if op == "configure":
                    more = nas.raises(body)
                    if more:
                        await run_in_threadpool(
                            accounts.confirm, user, body.get("authorize"), source
                        )
                    known = {
                        key for key, item in (managed.items if managed else {}).items()
                        if not item.get("deleted")
                    }  # fmt: skip
                    return JSONResponse(await run_in_threadpool(nas.configure, body, known, more))
                if op == "disconnect":
                    return JSONResponse(await run_in_threadpool(nas.disconnect))
            except PermissionError:
                raise HTTPException(428, CONFIRM) from None
            except (ValueError, NasRefused) as exc:
                raise HTTPException(400, str(exc)) from exc
            raise HTTPException(400, "Choose a valid action.")
        if action == "homeassistant" and home:
            if not site.secure and site.origin not in local_origins:
                raise HTTPException(403, "Use the HTTPS dashboard for this.")
            if user["name"].startswith(SERVICE) and not developer(user["name"]):
                # What of a home can be used is a person's to choose.
                raise HTTPException(403, "A person has to do this on the dashboard.")
            op = body.get("op")
            try:
                if op == "configure":
                    more = home.raises(body)
                    if more:
                        await run_in_threadpool(
                            accounts.confirm, user, body.get("authorize"), source
                        )
                    known = {
                        key for key, item in (managed.items if managed else {}).items()
                        if not item.get("deleted")
                    }  # fmt: skip
                    return JSONResponse(await run_in_threadpool(home.configure, body, known, more))
                if op == "disconnect":
                    return JSONResponse(await run_in_threadpool(home.disconnect))
                if op == "devices":
                    return JSONResponse(await run_in_threadpool(home.everything))
            except PermissionError:
                raise HTTPException(428, CONFIRM) from None
            except (ValueError, HomeRefused) as exc:
                raise HTTPException(400, str(exc)) from exc
            raise HTTPException(400, "Choose a valid action.")
        if action == "proxmox" and proxmox:
            # Settings are a person's: a credential is stored, and a desktop
            # is given power over the virtual machines.
            op = body.get("op")
            try:
                person = not user["name"].startswith(SERVICE) or developer(user["name"])
                if op == "probe" and person:
                    return JSONResponse(await run_in_threadpool(proxmox.probe, body))
                if op in ("configure", "disconnect", "grant"):
                    if op != "grant" or proxmox.raises(body):
                        await run_in_threadpool(
                            accounts.confirm, user, body.get("authorize"), source
                        )
                    elif not person:
                        raise HTTPException(
                            403, "An administrator has to do this on the dashboard."
                        )
                    if op == "grant":
                        return JSONResponse(
                            await run_in_threadpool(proxmox.grant, body, managed.items)
                        )
                    return JSONResponse(await run_in_threadpool(proxmox.configure, body))
                if user["name"].startswith(SERVICE):
                    # A desktop's web session holds what the desktop was given.
                    allowed = proxmox.grants(user["name"][len(SERVICE) :])
                else:
                    allowed = list(PROXMOX_PERMISSIONS)
                return JSONResponse(
                    await run_in_threadpool(
                        proxmox.perform, body, allowed, guest_registration(digest(sid))
                    )
                )
            except Refused as exc:
                raise HTTPException(403, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        if action == "nfs" and managed:
            if body.get("op") == "attach":
                await run_in_threadpool(
                    accounts.confirm, user, body.get("authorize"), source
                )
            return JSONResponse(await run_in_threadpool(nfs_share, body))
        if action == "server-update" and releases:
            return JSONResponse(await run_in_threadpool(server_update, body, user))
        if action == "configure":
            return JSONResponse(await run_in_threadpool(sites.save, body, site))
        if action == "machine":
            if body.get("op") in ("create", "rotate") and not sites.network[
                "primary"
            ].startswith("https://"):
                raise HTTPException(
                    400, "Set the primary HTTPS address under Web access first."
                )
            return JSONResponse(
                await run_in_threadpool(
                    registry.manage,
                    queue,
                    body,
                    launcher_session=digest(sid)
                    if sid.startswith(LAUNCHER_PREFIX)
                    else None,
                )
            )
        if action == "manage":
            await run_in_threadpool(
                accounts.change, action, body, user, source=source
            )
            return JSONResponse({})
        if action == "storage":
            return JSONResponse(
                await run_in_threadpool(
                    storage.select,
                    body.get("storage"),
                    body.get("op", "replace"),
                    body.get("original"),
                )
            )
        raise HTTPException(404)

    async def asset(request):
        name = request.url.path.lstrip("/") or "index.html"
        if name not in (
            "index.html",
            "app.js",
            "integrations.js",
            "desktops.js",
            "apps.js",
            "theme.js",
            "terminal.html",
            "terminal.js",
            "notes.html",
            "notes.js",
            "remote.html",
            "remote.js",
            "style.css",
            "settings.js",
            "admin.js",
            "icon.svg",
        ):
            raise HTTPException(404)
        if name == "notes.html" and not notes.enabled():
            return RedirectResponse("/", 303)
        return FileResponse(ASSETS / name)

    routes = [Route("/api/{action}", api, methods=["GET", "POST"])]
    if not demo:
        routes.append(WebSocketRoute("/api/share", shares.tunnel))
        routes.append(WebSocketRoute("/api/folder-stream", queue.publications.stream))
        routes.append(WebSocketRoute("/api/terminal-host", terminals.host))
        routes.append(WebSocketRoute("/api/terminal/{machine}", terminals.view))
        xterm = Path(config.get("xterm", "/opt/allmachine/xterm"))
        if xterm.is_dir():
            routes.append(Mount("/xterm", StaticFiles(directory=xterm)))
        routes.append(WebSocketRoute("/api/tunnel-host", tunnels.machine))
        routes.append(WebSocketRoute("/api/screen", desktops.host))
        routes.append(WebSocketRoute("/api/remote/{machine}", desktops.view))
        novnc = Path(config.get("novnc", "/opt/allmachine/novnc"))
        if novnc.is_dir():
            routes.append(Mount("/novnc", StaticFiles(directory=novnc)))
    if stream:
        routes.extend(
            [
                Route("/enter", stream.enter),
                Route("/desktop", stream.http),
                Route("/desktop/{rest:path}", stream.http, methods=["GET", "POST"]),
                WebSocketRoute("/desktop/{rest:path}", stream.websocket),
            ]
        )
    if managed:
        routes.extend(
            [
                Route(
                    "/desktop-{desk}/{rest:path}", stream.http, methods=["GET", "POST"]
                ),
                WebSocketRoute("/desktop-{desk}/{rest:path}", stream.websocket),
            ]
        )
    app = Starlette(routes=[*routes, Route("/{rest:path}", asset)])

    app.state.queue = queue
    app.state.tunnels = tunnels
    app.state.notify = notify
    app.state.home = home
    app.state.nas = nas
    if notify:
        app.state.watch = Watch(notify, queue, managed, apps, releases, nas=nas)
    if managed and not demo:
        control["channel"] = app.state.control = Control(
            app, accounts, sites, managed
        )
        control["channel"].proxmox = proxmox
        control["channel"].notify = notify
        control["channel"].home = home
        control["channel"].nas = nas
        control["channel"].apps = app.state.apps = apps
        app.state.abilities = abilities
        app.state.sites = sites
        control["channel"].registration = guest_registration
        app.state.proxmox = proxmox

    async def headers(request, call_next):
        request.state.site = sites.resolve(request)
        if request.state.site is None:
            return JSONResponse(
                {
                    "error": "Unexpected hostname. Sign in at a working address and add this hostname under Settings → Web access."
                },
                status_code=400,
            )
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
            }
        )
        if not request.url.path.startswith(("/desktop/", "/desktop-")):
            policy = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            if request.url.path == "/terminal.html":
                policy += "; style-src 'self' 'unsafe-inline'; object-src 'none'"
            if request.url.path == "/remote.html":
                # noVNC decodes compressed framebuffer rectangles via Image.src.
                policy += "; img-src 'self' data:"
            response.headers["Content-Security-Policy"] = policy
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=headers)

    def protocol_problem(stated, path):
        """Why a program's request cannot be served, or nothing.

        Browsers send no protocol and are never refused. A program that
        sends none is one from before the number existed, and counts as 1.
        The update endpoints stay open so that an old program can update.
        """
        if stated is None or path in UPDATE_PATHS:
            return None
        try:
            spoken = int(stated)
        except ValueError:
            return "This program sent an invalid protocol number."
        if spoken < PROTOCOL_MINIMUM:
            return "This client is too old for this server. Update the client."
        if spoken > PROTOCOL:
            return "This client is newer than this server. Update the server."
        return None

    class DesktopAddress:
        """Refuses what cannot be served, before any route sees it.

        A program speaking a protocol this server does not serve is told to
        update. And the cloud desktop address serves desktops and nothing
        else: no dashboard page, API call or other socket is answered there,
        so nothing a desktop serves can be same-origin with any of them.
        """

        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] in ("http", "websocket"):
                conn = HTTPConnection(scope)
                site = sites.resolve(conn)
                path = scope["path"]
                if site and site.app:
                    # All of this address is the app's, whatever the path.
                    if app_proxy:
                        await app_proxy(scope, receive, send, site)
                    elif scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                    else:
                        await Response(status_code=404)(scope, receive, send)
                    return
                problem = protocol_problem(conn.headers.get(PROTOCOL_HEADER), path)
                if problem:
                    if scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                    else:
                        await JSONResponse(dict(error=problem), status_code=426)(
                            scope, receive, send
                        )
                    return
                if (
                    site
                    and site.desktop
                    and not path.startswith(("/desktop/", "/desktop-"))
                    and (scope["type"] != "http" or path not in ("/enter", "/desktop"))
                ):
                    if scope["type"] == "websocket":
                        await send({"type": "websocket.close", "code": 1008})
                    elif site.desk and path == "/":
                        # The address is this desktop's own, so its name alone will do.
                        await RedirectResponse(f"/{prefix(site.desk)}/", 303)(scope, receive, send)
                    else:
                        await Response(status_code=404)(scope, receive, send)
                    return
            await self.inner(scope, receive, send)

    app.add_middleware(DesktopAddress)
    return app
