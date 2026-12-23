"""One-time client enrollment and an allowlisted, pull-only settings channel."""

import json
import re
import secrets
import time

from starlette.exceptions import HTTPException

from . import registry
from .accounts import digest, transaction
from .common import DEVICE_SWITCHES, device_settings, label, later_services

# A temporary machine registers for at most this long.
TEMPORARY_HOURS = 168
# Seconds a copied command for one stays usable before it is run.
TEMPORARY_COMMAND = 3600
TEMPORARY_SETTINGS = ("metrics", "commands", "terminal", "desktop", "timeout")

# Only send fixed update states. No file names, commands or exception text.
UPDATE_STATES = (
    "job",
    "viewer",
    "terminal",
    "folders",
    "temporary",
    "checking",
    "failed",
    "settings",
    "installing",
)


class Devices:
    def __init__(self, queue, accounts):
        self.queue = queue
        self.accounts = accounts
        self.enrollments = {}
        with transaction(queue.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS device_profiles(machine TEXT PRIMARY KEY,profile TEXT NOT NULL)"
            )

    def temporary(self, data):
        """What an administrator chose for a machine that registers for a while.

        The ID is made here, and the run can never start by itself, be
        reconfigured or be updated from the dashboard.
        """
        if (
            not isinstance(data, dict)
            or set(data) != {"name", "hours", "settings"}
            or not label(data["name"])
            or type(data["hours"]) is not int
            or not 1 <= data["hours"] <= TEMPORARY_HOURS
            or not isinstance(data["settings"], dict)
            or set(data["settings"]) != set(TEMPORARY_SETTINGS)
        ):
            raise HTTPException(400, "Check the temporary machine's settings.")
        chosen = dict(
            data["settings"],
            worker=True,
            autostart=False,
            remote_config=False,
            remote_updates=False,
        )
        try:
            values = device_settings(chosen, "temporary", install=True)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return dict(
            id="temp-" + secrets.token_hex(4),
            name=data["name"],
            kind="temporary",
            hours=data["hours"],
            settings=values,
        )

    def options(self, kind, data):
        if kind == "temporary":
            return self.temporary(data)
        if not isinstance(data, dict) or set(data) - {"services"} != {"id", "name", "settings"}:
            raise HTTPException(400, "Check the installation settings.")
        key = data["id"]
        if (
            not isinstance(key, str)
            or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", key)
            or key == "vm"
            or not label(data["name"])
        ):
            raise HTTPException(
                400, "Use a unique lowercase machine ID and a display name."
            )
        if key in self.queue.machines:
            raise HTTPException(
                409, "Choose a new machine ID. This ID is already registered."
            )
        try:
            values = device_settings(data["settings"], kind, install=True)
            later = later_services(data.get("services", {}), kind)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        chosen = dict(id=key, name=data["name"], kind=kind, settings=values)
        return dict(chosen, services=later) if later else chosen

    def issue(self, setup, origin, session):
        now = time.monotonic()
        self.enrollments = {k: v for k, v in self.enrollments.items() if v[0] > now}
        if len(self.enrollments) >= 256:
            raise HTTPException(429, "Wait before requesting another registration.")
        code = secrets.token_urlsafe(32)
        self.enrollments[digest(code)] = (now + 1200, session, origin, setup)
        return dict(**setup, code=code, server=origin)

    def enroll(self, body, origin):
        code = body.get("code")
        if not isinstance(code, str):
            raise HTTPException(400, "Missing registration code.")
        ticket = self.enrollments.pop(digest(code), None)
        if not ticket or ticket[0] <= time.monotonic() or ticket[2] != origin:
            raise HTTPException(
                403, "Registration expired. Copy a new install command."
            )
        _, session, _, setup = ticket
        owner = self.accounts.session_user(session)
        sites = self.queue.sites
        if (
            not owner
            or owner["role"] != "admin"
            or not sites.permits("client_access", owner)
            or sites.network["primary"] != origin
        ):
            raise HTTPException(403, "The installation is no longer authorized.")
        if setup != body.get("setup"):
            raise HTTPException(400, "The installation settings changed.")
        if setup["kind"] == "temporary":
            # No profile is kept: there is nothing to configure or update later.
            ends = int(time.time()) + setup["hours"] * 3600
            result = registry.manage(
                self.queue,
                dict(op="create", id=setup["id"], name=setup["name"]),
                expires=ends,
            )
            return dict(result, expires=ends)
        result = registry.manage(
            self.queue, dict(op="create", id=setup["id"], name=setup["name"])
        )
        allowed = setup["settings"]
        settings = {k: allowed[k] for k in (*DEVICE_SWITCHES, "timeout")}
        profile = dict(
            kind=setup["kind"],
            grants=allowed,
            desired=settings,
            revision=0,
            update=0,
            applied=0,
            checked=0,
            version="",
            seen=0,
        )
        with transaction(self.queue.path) as db:
            self.save(db, setup["id"], profile)
        return result

    @staticmethod
    def save(db, key, profile):
        db.execute(
            "INSERT OR REPLACE INTO device_profiles VALUES(?,?)",
            (key, json.dumps(profile)),
        )

    def list(self, *, folders=False):
        with transaction(self.queue.path) as db:
            result = {
                row[0]: json.loads(row[1])
                for row in db.execute("SELECT machine,profile FROM device_profiles")
            }

        if not folders:
            for info in result.values():
                info.pop("folders", None)
        return result

    def folders(self, body, user, *, sync=False, desktop=False):
        """Both a signed-in folder user and a registered, opted-in device are required."""
        machine = body.get("machine")
        if not label(machine):
            raise HTTPException(400, "Select a registered machine.")
        with transaction(self.queue.path) as db:
            row = db.execute(
                "SELECT profile FROM device_profiles WHERE machine=?", (machine,)
            ).fetchone()
            info = json.loads(row[0]) if row else {}
            if not info.get("grants", {}).get("remote_config"):
                raise HTTPException(
                    403, "Enable Remote configuration on the machine first."
                )
            data = info.get("folders", {})
            if sync:
                token = body.get("key")
                if not isinstance(token, str) or not registry.authorized(
                    self.queue.machines.get(machine), "Bearer " + token
                ):
                    raise HTTPException(403, "Invalid registration.")
                if data.get("user") != user["name"]:
                    data = dict(user=user["name"], requests=[])
                offered = {}
                for field, size in (("roots", 32), ("shares", 64)):
                    values = body.get(field)
                    if not isinstance(values, list) or len(values) > 128:
                        raise HTTPException(400, "Invalid folder list.")
                    items = {}
                    for item in values:
                        if (
                            not isinstance(item, dict)
                            or not label(item.get("name"))
                            or not isinstance(item.get("id"), str)
                            or not re.fullmatch(f"[0-9a-f]{{{size}}}", item["id"])
                        ):
                            raise HTTPException(400, "Invalid folder.")
                        items[item["id"]] = dict(
                            name=item["name"],
                            desktop=bool(
                                field == "roots"
                                and desktop
                                and item.get("desktop") is True
                            ),
                        )
                    offered[field] = items
                status = body.get("status", {})
                if not isinstance(status, dict):
                    raise HTTPException(400, "Invalid folder status.")
                data.update(**offered, seen=int(time.time()))
                data["requests"] = [
                    r
                    for r in data["requests"]
                    if r["op"] == "mount" or r["source"] in data["roots"]
                ]
                for item in data["requests"]:
                    state = status.get(item["id"])
                    if state in (
                        "Connected",
                        "Shared",
                        "Starting",
                        "Unavailable",
                        "Install tools",
                        "Check folder",
                        "Already local",
                        "Access denied",
                    ):
                        item["status"] = state
            else:
                if (
                    user["role"] != "admin"
                    or not data
                    or data["user"] != body.get("user")
                ):
                    raise HTTPException(409, "Refresh after signing in on the machine.")
                op = body.get("op")
                requests = data["requests"]
                if op == "remove":
                    data["requests"] = [
                        r for r in requests if r["id"] != body.get("id")
                    ]
                elif op in ("mount", "publish"):
                    source = body.get("source")
                    offer = (
                        data["shares" if op == "mount" else "roots"].get(source)
                        if isinstance(source, str)
                        else None
                    )
                    if not offer or time.time() - data["seen"] > 90:
                        raise HTTPException(
                            409,
                            "Check that the client is connected and refresh the folder list.",
                        )
                    path = body.get("path", "")
                    allow = body.get("desktop", False)
                    if type(allow) is not bool or (
                        allow and not (offer["desktop"] and desktop)
                    ):
                        raise HTTPException(
                            403, "Shared desktop access needs separate local approval."
                        )
                    if op == "publish":
                        if (
                            not isinstance(path, str)
                            or len(path) > 512
                            or not all(label(s) for s in path.split("/"))
                        ):
                            raise HTTPException(
                                400,
                                "Enter an existing subfolder such as Games/Prototype.",
                            )
                    elif path or allow:
                        raise HTTPException(400, "Select a shared folder.")
                    if len(requests) >= 32 or any(
                        r["source"] == source and r["path"] == path for r in requests
                    ):
                        raise HTTPException(
                            409, "Already requested or too many requests."
                        )
                    requests.append(
                        dict(
                            op=op,
                            id=secrets.token_hex(16),
                            source=source,
                            path=path,
                            name=offer["name"],
                            desktop=allow,
                            status="Starting",
                        )
                    )
                else:
                    raise HTTPException(400, "Unknown folder action.")
            info["folders"] = data
            self.save(db, machine, info)
            return dict(requests=data["requests"]) if sync else data

    def action(self, body, *, poll=False):
        key = body.get("machine")
        if not label(key):
            raise HTTPException(400, "Choose a registered machine.")
        with transaction(self.queue.path) as db:
            if poll:
                token = body.get("key")
                if not isinstance(token, str) or not registry.authorized(
                    self.queue.machines.get(key), "Bearer " + token
                ):
                    raise HTTPException(403, "Registration revoked.")
            row = db.execute(
                "SELECT profile FROM device_profiles WHERE machine=?", (key,)
            ).fetchone()
            if poll:
                kind = body.get("kind")
                try:
                    settings = device_settings(body.get("settings"), kind)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                permissions = {
                    k: body.get(k) is True for k in ("remote_config", "remote_updates")
                }
            if row:
                info = json.loads(row[0])
            elif poll:
                info = dict(
                    kind=kind,
                    desired=settings,
                    revision=0,
                    update=0,
                    applied=0,
                    checked=0,
                    version="",
                    seen=0,
                    grants=permissions,
                )
            else:
                raise HTTPException(404, "No installation profile was found.")
            grants = info["grants"]
            if poll:
                for counter, requested in (
                    ("applied", "revision"),
                    ("checked", "update"),
                ):
                    n = body.get(counter)
                    if type(n) is not int or not 0 <= n <= info[requested]:
                        raise HTTPException(400, "Invalid settings revision.")
                    info[counter] = n
                version = body.get("version")
                if not isinstance(version, str) or not re.fullmatch(
                    r"[0-9.]{1,32}", version
                ):
                    raise HTTPException(400, "Invalid version.")
                if kind != info["kind"]:
                    raise HTTPException(
                        409, "This key is in use with another client type."
                    )
                if not permissions["remote_config"]:
                    info.pop("folders", None)
                    info["revision"] = info["applied"]
                if not permissions["remote_updates"]:
                    info["update"] = info["checked"]
                if info["revision"] == info["applied"]:
                    info["desired"] = settings
                    # Whether folders are on there. An older client does not say.
                    info.pop("folder_service", None)
                    if type(body.get("folders")) is bool:
                        info["folder_service"] = body["folders"]
                pending = info["update"] > info["checked"]
                if not pending:
                    info.pop("update_status", None)
                    info.pop("restart_folders", None)
                elif (
                    body.get("update_request") == info["update"]
                    and body.get("update_status") in UPDATE_STATES
                ):
                    info["update_status"] = body["update_status"]
                info.update(seen=int(time.time()), version=version, grants=permissions)
                self.save(db, key, info)
                return dict(
                    desired=info["desired"],
                    folders=info.get("folder_service"),
                    revision=info["revision"],
                    update=info["update"] if self.queue.sites.general["updates"] else 0,
                    restart_folders=info.get("restart_folders", False),
                )
            if body.get("op") == "update":
                if (
                    not grants["remote_updates"]
                    or not self.queue.sites.general["updates"]
                ):
                    raise HTTPException(403, "Dashboard updates are disabled.")
                info["update"] += 1
                info["restart_folders"] = body.get("restart_folders") is True
                info.pop("update_status", None)
            elif body.get("op") == "configure":
                if not grants["remote_config"]:
                    raise HTTPException(
                        403, "This installation does not allow dashboard configuration."
                    )
                try:
                    info["desired"] = device_settings(
                        body.get("settings"), info["kind"], grants=grants
                    )
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                if type(body.get("folders")) is bool:
                    if "folder_service" not in info:
                        raise HTTPException(409, "Update this client to switch its folders from here.")
                    info["folder_service"] = body["folders"]
                info["revision"] += 1
            else:
                raise HTTPException(400, "Unknown client operation.")
            self.save(db, key, info)
        return dict(saved=True)
