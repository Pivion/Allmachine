"""One-time launcher enrollment and an allowlisted, pull-only settings channel."""

import json
import re
import secrets
import time

from starlette.exceptions import HTTPException

from . import registry
from .accounts import digest, transaction
from .common import DEVICE_SWITCHES, device_settings, label


class Devices:
    def __init__(self, queue, accounts):
        self.queue = queue
        self.accounts = accounts
        self.enrollments = {}
        with transaction(queue.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS device_profiles(machine TEXT PRIMARY KEY,profile TEXT NOT NULL)"
            )

    def options(self, kind, data):
        if not isinstance(data, dict) or set(data) != {"id", "name", "settings"}:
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
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return dict(id=key, name=data["name"], kind=kind, settings=values)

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

    def list(self):
        with transaction(self.queue.path) as db:
            return {
                row[0]: json.loads(row[1])
                for row in db.execute("SELECT machine,profile FROM device_profiles")
            }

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
                        409, "This key is in use with another launcher type."
                    )
                if not permissions["remote_config"]:
                    info["revision"] = info["applied"]
                if not permissions["remote_updates"]:
                    info["update"] = info["checked"]
                if info["revision"] == info["applied"]:
                    info["desired"] = settings
                info.update(seen=int(time.time()), version=version, grants=permissions)
                self.save(db, key, info)
                return dict(
                    desired=info["desired"],
                    revision=info["revision"],
                    update=info["update"] if self.queue.sites.general["updates"] else 0,
                )
            if body.get("op") == "update":
                if (
                    not grants["remote_updates"]
                    or not self.queue.sites.general["updates"]
                ):
                    raise HTTPException(403, "Dashboard updates are disabled.")
                info["update"] += 1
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
                info["revision"] += 1
            else:
                raise HTTPException(400, "Unknown launcher operation.")
            self.save(db, key, info)
        return dict(saved=True)
