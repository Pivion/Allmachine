"""Worker registration. Browser-created keys are issued once and stored as hashes."""

import hashlib
import hmac
import re
import secrets

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label
from .sites import https_address


def key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def authorized(info, auth):
    if not info or not isinstance(auth, str) or not auth.startswith("Bearer "):
        return False
    expected = info.get("key_hash")
    if not expected and "token" in info:
        expected = key_hash(info["token"])
    return bool(expected) and hmac.compare_digest(key_hash(auth[7:]), expected)


def load_registry(db, machines):
    db.execute("""CREATE TABLE IF NOT EXISTS workers (
        id TEXT PRIMARY KEY, name TEXT, screen TEXT, key_hash TEXT)""")
    for row in db.execute("SELECT id,name,screen,key_hash FROM workers"):
        machine = row["id"]
        if row["name"] is None:
            machines.pop(machine, None)
        else:
            machines[machine] = dict(
                name=row["name"], screen=row["screen"], key_hash=row["key_hash"]
            )


def manage(queue, body, *, launcher_session=None):
    op, machine = body.get("op"), body.get("id")
    if (
        not label(machine)
        or machine == "vm"
        or op not in ("create", "update", "rotate", "delete")
    ):
        raise HTTPException(400, "Choose a machine and a valid action.")
    if op == "create" and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", machine):
        raise HTTPException(
            400,
            "Use a short machine ID with lowercase letters, digits, underscores or hyphens.",
        )
    result = {}
    with transaction(queue.path) as db:
        item = queue.machines.get(machine)
        if op == "create":
            if item:
                raise HTTPException(409, "This machine ID is already in use.")
            item = {}
        elif not item:
            raise HTTPException(404, "Unknown machine.")
        if (
            op in ("rotate", "delete")
            and db.execute(
                "SELECT 1 FROM jobs WHERE machine=? AND status IN ('queued','running') LIMIT 1",
                (machine,),
            ).fetchone()
        ):
            raise HTTPException(
                409, "Wait for active jobs to finish before changing the machine key."
            )
        if op == "delete":
            # A tombstone also retires a worker from a pre-existing workers.toml.
            db.execute(
                "INSERT OR REPLACE INTO workers VALUES (?,NULL,NULL,NULL)", (machine,)
            )
            queue.machines.pop(machine)
        else:
            if op in ("create", "update"):
                name = body.get("name")
                if not label(name):
                    raise HTTPException(400, "Enter a machine name.")
                screen = (
                    https_address(body["screen"], origin=False)
                    if body.get("screen")
                    else None
                )
            else:
                name, screen = item["name"], item.get("screen")
            if op in ("create", "rotate"):
                key = secrets.token_urlsafe(36)
                digest = key_hash(key)
                result = dict(id=machine, key=key, url=queue.sites.network["primary"])
            else:
                digest = item.get("key_hash") or key_hash(item["token"])
            db.execute(
                "INSERT OR REPLACE INTO workers VALUES (?,?,?,?)",
                (machine, name, screen, digest),
            )
            queue.machines[machine] = dict(name=name, screen=screen, key_hash=digest)
        if op != "update":
            db.execute("DELETE FROM device_profiles WHERE machine=?", (machine,))
            db.execute("DELETE FROM launcher_logins WHERE machine=?", (machine,))
            if op == "create" and launcher_session:
                db.execute(
                    """UPDATE launcher_logins SET machine=? WHERE machine IS NULL AND
                  id IN (SELECT login FROM launcher_sessions WHERE token=?)""",
                    (machine, launcher_session),
                )
            queue.live.pop(machine, None)
            queue.metrics.pop(machine, None)
            queue.systems.pop(machine, None)
            queue.monitoring.discard(machine)
            queue.agents.observe(machine, None)
    return result
