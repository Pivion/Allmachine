"""Worker registration. Browser-created keys are issued once and stored as hashes."""

import hashlib
import hmac
import re
import secrets
import time

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label
from .sites import https_address


def key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def authorized(info, auth):
    if not info or not isinstance(auth, str) or not auth.startswith("Bearer "):
        return False
    if info.get("expires") and time.time() >= info["expires"]:
        # A temporary machine's key stops working at its end time, on every
        # channel, because every channel asks here.
        return False
    expected = info.get("key_hash")
    if not expected and "token" in info:
        expected = key_hash(info["token"])
    return bool(expected) and hmac.compare_digest(key_hash(auth[7:]), expected)


def load_registry(db, machines):
    db.execute("""CREATE TABLE IF NOT EXISTS workers (
        id TEXT PRIMARY KEY, name TEXT, screen TEXT, key_hash TEXT)""")
    if "expires" not in [row["name"] for row in db.execute("PRAGMA table_info(workers)")]:
        # Set only for a temporary machine: when its registration ends.
        db.execute("ALTER TABLE workers ADD COLUMN expires INTEGER")
    if "description" not in [row["name"] for row in db.execute("PRAGMA table_info(workers)")]:
        # What an administrator tells agents about the machine.
        db.execute("ALTER TABLE workers ADD COLUMN description TEXT")
    for row in db.execute("SELECT id,name,screen,key_hash,expires,description FROM workers"):
        machine = row["id"]
        if row["name"] is None:
            machines.pop(machine, None)
        else:
            machines[machine] = dict(
                name=row["name"], screen=row["screen"], key_hash=row["key_hash"]
            )
            if row["expires"]:
                machines[machine]["expires"] = row["expires"]
            if row["description"]:
                machines[machine]["description"] = row["description"]


def forget(queue, machine):
    """Drop what the server holds in memory about a machine that is gone."""
    queue.live.pop(machine, None)
    queue.metrics.pop(machine, None)
    queue.systems.pop(machine, None)
    queue.monitoring.discard(machine)
    queue.agents.observe(machine, None)


def retire(queue, db, machine):
    """End a temporary machine now: its key, its jobs and its record.

    Unlike removing a permanent machine this does not wait for jobs, because
    an ended machine can no longer report them. They are marked interrupted.
    """
    now = int(time.time())
    for row in db.execute(
        "SELECT id FROM jobs WHERE machine=? AND status IN ('queued','running')",
        (machine,),
    ).fetchall():
        queue.agents.pending.pop(row["id"], None)
        queue.agents.files.end(row["id"])
        db.execute(
            "UPDATE jobs SET status='interrupted',updated=? WHERE id=?",
            (now, row["id"]),
        )
        db.execute("INSERT OR IGNORE INTO job_stops VALUES (?, 'canceled')", (row["id"],))
    # No tombstone: a temporary ID is random and never comes from workers.toml.
    db.execute("DELETE FROM workers WHERE id=?", (machine,))
    db.execute("DELETE FROM device_profiles WHERE machine=?", (machine,))
    queue.machines.pop(machine, None)
    forget(queue, machine)


def sweep(queue):
    """Remove temporary machines whose time is up. Cheap when there are none."""
    now = time.time()
    due = [
        key
        for key, info in list(queue.machines.items())
        if info.get("expires") and now >= info["expires"]
    ]
    if not due:
        return
    with transaction(queue.path) as db:
        for key in due:
            if key in queue.machines:
                retire(queue, db, key)


def end(queue, machine, key):
    """A temporary machine saying goodbye with its own key."""
    info = queue.machines.get(machine) if label(machine) else None
    if (
        not info
        or not info.get("expires")
        or not isinstance(key, str)
        or not authorized(info, "Bearer " + key)
    ):
        raise HTTPException(401, "Registration revoked.")
    with transaction(queue.path) as db:
        if machine in queue.machines:
            retire(queue, db, machine)
    return dict(ended=True)


DESCRIPTION = 500  # characters: agents read it with every list of machines


def described(text):
    """A description as it is kept: a few lines of plain text."""
    if not isinstance(text, str):
        raise HTTPException(400, "Write the description as text.")
    lines = [line.strip() for line in text.replace("\r\n", "\n").strip().split("\n")]
    if len(text.strip()) > DESCRIPTION or not all(
        character.isprintable() for line in lines for character in line
    ):
        raise HTTPException(400, f"Keep the description to {DESCRIPTION} characters of plain text.")
    return "\n".join(lines)


def manage(queue, body, *, launcher_session=None, expires=None):
    """Create, change or remove a machine registration.

    expires is given only by the server's own enrolment of a temporary
    machine, never taken from the request.
    """
    op, machine = body.get("op"), body.get("id")
    if (
        not label(machine)
        or machine == "vm"
        or op not in ("create", "update", "rotate", "delete", "end")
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
        if op == "end":
            if not item.get("expires"):
                raise HTTPException(400, "Only a temporary machine can be ended.")
            retire(queue, db, machine)
            return result
        if op == "rotate" and item.get("expires"):
            raise HTTPException(
                400, "A temporary machine has no key to replace. Create a new command."
            )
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
                "INSERT OR REPLACE INTO workers(id,name,screen,key_hash) VALUES (?,NULL,NULL,NULL)",
                (machine,),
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
            description = item.get("description", "")
            if op in ("create", "update") and "description" in body:
                # One who does not send it, such as an older tool, leaves it as it is.
                description = described(body["description"])
            if op in ("create", "rotate"):
                key = secrets.token_urlsafe(36)
                digest = key_hash(key)
                result = dict(id=machine, key=key, url=queue.sites.network["primary"])
            else:
                digest = item.get("key_hash") or key_hash(item["token"])
            ends = expires if op == "create" else item.get("expires")
            db.execute(
                "INSERT OR REPLACE INTO workers(id,name,screen,key_hash,expires,description) VALUES (?,?,?,?,?,?)",
                (machine, name, screen, digest, ends, description or None),
            )
            queue.machines[machine] = dict(name=name, screen=screen, key_hash=digest)
            if ends:
                queue.machines[machine]["expires"] = ends
            if description:
                queue.machines[machine]["description"] = description
        if op != "update":
            db.execute("DELETE FROM device_profiles WHERE machine=?", (machine,))
            db.execute("DELETE FROM launcher_logins WHERE machine=?", (machine,))
            if op == "create" and launcher_session:
                db.execute(
                    """UPDATE launcher_logins SET machine=? WHERE machine IS NULL AND
                  id IN (SELECT login FROM launcher_sessions WHERE token=?)""",
                    (machine, launcher_session),
                )
            forget(queue, machine)
    return result
