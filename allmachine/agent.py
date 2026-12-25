"""Local broker for the shared desktop. No HTTP command endpoint."""

import asyncio
import base64
import binascii
import json
import os
import socket
import struct
import time
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label
from .job_files import Full, JobFiles
from .presence import identity

SOCKET = Path("/opt/allmachine/workspace/agent.sock")


def permitted(sites):
    policy = sites.general
    return (
        policy["agent_commands"]
        and policy["desktop_access"] != "off"
        and policy["command_access"] != "off"
        and (
            policy["desktop_access"] == "admin"
            or policy["command_access"] == "operator"
        )
    )


# How many jobs a computer has at a time, so that an agent in a loop cannot swamp it.
JOBS = 32


class AgentJobs:
    """Never persist command arguments. Drop unclaimed work on restart or session change."""

    def __init__(self, path):
        self.sessions = {}
        self.pending = {}
        self.shares = {}
        self.targets = {}
        # Files that go with a command, and the computers whose client can take them.
        self.files = JobFiles(Path(path).parent / "job-files")
        self.carries = set()
        # Those whose client runs several jobs side by side.
        self.parallel = set()
        with transaction(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS agent_jobs(id INTEGER PRIMARY KEY,exit_code INTEGER)"
            )
            # A worker may still be running while the dashboard restarts.
            db.execute(
                "CREATE TABLE IF NOT EXISTS job_stops(id INTEGER PRIMARY KEY,state TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS active_jobs ON jobs(id) WHERE status IN ('queued','running')"
            )
            db.execute(
                """UPDATE jobs SET status='interrupted' WHERE status='queued'
                OR (status='running' AND id NOT IN (SELECT id FROM agent_jobs))"""
            )

    def expire(self, db):
        self.files.sweep()
        for job, (_, _, deadline, _) in list(self.pending.items()):
            if time.monotonic() > deadline:
                self.pending.pop(job)
                self.files.end(job)
                db.execute(
                    "UPDATE jobs SET status='unavailable',updated=? WHERE id=? AND status='queued'",
                    (int(time.time()), job),
                )

    def cancel(self, queue, job_id):
        """Cancel by immutable job ID only, serialized with worker claims."""
        if type(job_id) is not int or not 1 <= job_id < 2**63:
            raise HTTPException(400, "Choose a valid job.")
        with transaction(queue.path) as db:
            self.expire(db)
            row = db.execute(
                "SELECT status FROM jobs JOIN agent_jobs USING(id) WHERE id=?",
                (job_id,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Unknown agent job.")
            status = row["status"]
            if status == "queued":
                self.pending.pop(job_id, None)
                self.files.end(job_id)
                db.execute(
                    "UPDATE jobs SET status='interrupted',updated=? WHERE id=?",
                    (int(time.time()), job_id),
                )
                db.execute("INSERT INTO job_stops VALUES (?, 'canceled')", (job_id,))
                return dict(id=job_id, status="interrupted")
            if status == "running":
                db.execute(
                    "INSERT OR IGNORE INTO job_stops VALUES (?, 'requested')", (job_id,)
                )
                return dict(id=job_id, status="stopping")
            return dict(id=job_id, status=status)

    @staticmethod
    def handle_stop(db, report):
        job_id = report["id"]
        stop = db.execute(
            "SELECT state FROM job_stops WHERE id=?", (job_id,)
        ).fetchone()
        if not stop:
            return {}
        if report["status"] == "running":
            db.execute("UPDATE job_stops SET state='sent' WHERE id=?", (job_id,))
            return {"stop_job": job_id}
        # A normal result that won the race with a stop stays a normal result.
        if stop["state"] == "sent" and report["status"] == "failed":
            db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (job_id,))
            db.execute("UPDATE job_stops SET state='canceled' WHERE id=?", (job_id,))
        else:
            db.execute("DELETE FROM job_stops WHERE id=?", (job_id,))
        return {}

    def choose(self, queue, machine, desktop="main"):
        with transaction(queue.path):
            if (
                not permitted(queue.sites)
                or not label(machine)
                or machine not in self.sessions
                or time.time() - queue.live[machine][0]
                >= queue.sites.general["offline_seconds"]
            ):
                raise HTTPException(409, "Choose an online machine with work enabled.")
            self.targets[desktop] = (machine, self.sessions[machine])
        return {"machine": machine}

    def preferred(self, queue, desktop="main"):
        target = self.targets.get(desktop) if isinstance(desktop, str) else None
        if target and permitted(queue.sites):
            machine, session = target
            if (
                self.sessions.get(machine) == session
                and time.time() - queue.live.get(machine, (0,))[0]
                < queue.sites.general["offline_seconds"]
            ):
                return machine
        return None

    def available(self, queue, machine):
        if not self.shares.get(machine) or not permitted(queue.sites):
            return {}
        locations = {
            item["name"]: queue.share_id(item) for item in queue.storage.locations
        }
        result = {
            name: dict(share=locations[loc["name"]], folder=path.name)
            for name, (path, loc) in queue.storage.directories.items()
            if locations.get(loc["name"]) in self.shares[machine]
        }

        for key, item in queue.project_catalog().items():
            if item.get("identity") in self.shares[machine]:
                result[key] = dict(share=item["identity"], folder=item["project"])
        return result

    def observe(self, machine, value, shares=None, carries=False, parallel=False):
        (self.carries.add if carries else self.carries.discard)(machine)
        (self.parallel.add if parallel else self.parallel.discard)(machine)
        if isinstance(value, str) and 24 <= len(value) <= 96 and value.isalnum():
            self.sessions[machine] = value
            self.shares[machine] = (
                {s for s in shares if isinstance(s, str) and len(s) == 64}
                if isinstance(shares, list)
                else set()
            )
        else:
            self.sessions.pop(machine, None)
            self.shares.pop(machine, None)

    def claim(self, queue, job):
        pending = self.pending.pop(job["id"], None)
        if not pending:
            return None
        session, args, _, place = pending
        if place and self.available(queue, job["machine"]).get(job["project"]) != place:
            return None
        if self.sessions.get(job["machine"]) != session:
            return None
        along = self.files.told(job["id"])
        if along is None:
            return None
        return dict(
            along,
            id=job["id"],
            project=job["project"],
            task=job["task"],  # Display title for older workers.
            argv=args,
            location=place,
            work_session=session,
        )

    def context(self, queue, desktop="main"):
        if (
            not queue.sites.general["agent_context"]
            or queue.sites.general["desktop_access"] == "off"
        ):
            raise HTTPException(
                403, "Live context is disabled under Settings → General."
            )
        state = queue.snapshot()
        for machine in state["machines"]:
            machine.pop("screen", None)
            machine["desktop"] = machine["id"] in queue.screens or (
                machine["id"] == "vm" and bool(queue.storage.roots)
            )
            machine["system"] = (
                queue.systems.get(machine["id"], {}) if machine["online"] else {}
            )
            machine["work"] = machine["online"] and machine["work"]
        for job in state["jobs"]:
            job.pop("log", None)
        settings = queue.sites.general
        catalog = queue.project_catalog()
        mounted = [
            dict(
                name=p.title,
                machine=p.machine,
                kind="machine",
                filesystem="sshfs",
                available=p.mounted,
                projects=len(p.projects),
                default=False,
                path="/opt/allmachine/machine-folders/" + p.title,
            )
            for p in queue.publications.listings(desktop=True)
        ]
        return dict(
            **state,
            preferred_machine=self.preferred(queue, desktop),
            server=dict(
                **queue.details,
                name=settings["server_name"],
                url=queue.sites.network["primary"],
                commands=permitted(queue.sites),
                desktop_access=settings["desktop_access"],
                remote_access=settings["remote_access"],
                command_access=settings["command_access"],
                shares=settings["share_access"],
                updates=settings["updates"],
                notes=settings["notes_enabled"],
            ),
            storage=[
                dict(
                    name=record["name"],
                    kind=record["kind"],
                    filesystem=record["filesystem"],
                    available=record["available"],
                    projects=record["count"],
                    default=i == 0,
                    path=str(Path("/home/ubuntu/Storage") / record["name"]),
                )
                for i, record in enumerate(queue.storage.describe())
            ]
            + mounted,
            project_locations={
                k: (
                    item["folder"] + " · " + item["machine"]
                    if item["kind"] == "machine"
                    else item["folder"]
                )
                for k, item in catalog.items()
            },
            project_folders={k: item["project"] for k, item in catalog.items()},
        )

    def carry(self, queue, body, owner):
        """A piece of a file for a command, or of one that a command brought back."""
        try:
            if body["action"] == "put":
                data = body.get("data")
                if not isinstance(data, str):
                    raise ValueError("Send the piece as data, in base64.")
                try:
                    data = base64.b64decode(data, validate=True)
                except binascii.Error:
                    raise ValueError("Send the piece as data, in base64.") from None
                return self.files.add(owner, data, body.get("file"), body.get("offset"))
            at = body.get("offset", 0)
            data, size = self.files.result(body.get("id"), owner, body.get("name"), at)
            end = at + len(data)
            return dict(
                data=base64.b64encode(data).decode(), size=size, next=end if end < size else None
            )
        except Full as exc:
            raise HTTPException(507, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    def request(self, queue, body, who="Agent", owner="desktops"):
        desktop = body.get("desktop_id", "main") if isinstance(body, dict) else "main"
        if isinstance(body, dict) and body.get("action") == "context":
            return self.context(queue, desktop)
        if isinstance(body, dict) and body.get("action") == "chat":
            # Desktops made from an older image still have the command, and a service
            # that asks which responders to run: with none it stops those it started.
            if body.get("op") == "responders":
                return dict(responders=[])
            raise HTTPException(410, "The chat was removed from Allmachine.")
        if isinstance(body, dict) and body.get("action") == "notes":
            # Notes run nothing, so they do not need agent commands to be on.
            exists = getattr(queue, "desktop_exists", lambda key: key == "main")
            if not label(desktop) or not exists(desktop):
                raise HTTPException(403, "Unknown desktop.")
            return queue.notes.handle(body, "desktop", desktop)
        if isinstance(body, dict) and body.get("action") == "agents":
            # Neither does this: who is there, and the message for everybody.
            exists = getattr(queue, "desktop_exists", lambda key: key == "main")
            if not label(desktop) or not exists(desktop):
                raise HTTPException(403, "Unknown desktop.")
            return queue.agents_there(body, "desktop", desktop)
        if not permitted(queue.sites):
            raise HTTPException(
                403,
                "Check agent command and desktop permissions in Settings → General.",
            )
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected an action.")
        action = body.get("action")
        if action == "stop":
            return self.cancel(queue, body.get("id"))
        if action in ("put", "get"):
            return self.carry(queue, body, owner)
        if action in ("run", "list"):
            project = body.get("project")
            queue.storage.refresh(
                force=bool(label(project) and project not in queue.storage.directories)
            )
        now = int(time.time())
        with transaction(queue.path) as db:
            self.expire(db)
            online = {
                key: dict(
                    id=key,
                    name=queue.machines[key]["name"],
                    description=queue.machines[key].get("description", ""),
                    projects=sorted(folders) if mounted else [],
                    on_demand=sorted(self.available(queue, key)),
                    usage=queue.metrics.get(key, {}),
                    system=queue.systems.get(key, {}),
                )
                for key, (seen, folders, mounted) in queue.live.items()
                if key in self.sessions
                and key in queue.machines
                and now - seen < queue.sites.general["offline_seconds"]
            }
            if action == "list":
                return dict(
                    machines=list(online.values()),
                    preferred_machine=self.preferred(queue, desktop),
                )
            if action == "status" and type(body.get("id")) is int:
                item = db.execute(
                    "SELECT jobs.id,machine,project,task AS title,status,log,exit_code FROM jobs JOIN agent_jobs USING(id) WHERE jobs.id=?",
                    (body["id"],),
                ).fetchone()
                if item:
                    back = self.files.results(item["id"], owner)
                    return dict(item, **(dict(files=back) if back else {}))
                raise HTTPException(404, "Unknown agent job.")
            machine = body.get("machine")
            project = body.get("project", "")
            argv = body.get("argv")
            if (
                action != "run"
                or not label(machine)
                or (project != "" and not label(project))
                or not isinstance(argv, list)
                or not 1 <= len(argv) <= 256
                or any(not isinstance(s, str) or "\0" in s for s in argv)
                or not argv[0]
                or len(json.dumps(argv)) > 24000
            ):
                raise HTTPException(
                    400, "Choose a machine and supply an executable and arguments."
                )
            if machine not in online:
                raise HTTPException(409, "This machine is offline or work mode is off.")
            place = self.available(queue, machine).get(project)
            if project and not place and project not in online[machine]["projects"]:
                raise HTTPException(
                    409, "This project is not connected on the selected machine."
                )
            active = [
                dict(row)
                for row in db.execute(
                    "SELECT id,machine,project FROM jobs WHERE status IN ('queued','running') ORDER BY id"
                )
            ]
            busy = sum(row["machine"] == machine for row in active)
            if busy and machine not in self.parallel:
                raise HTTPException(
                    409,
                    "This machine already has a job, and its client is too old to run more than one at a time. Wait, or update it first.",
                )
            if busy >= JOBS:
                raise HTTPException(409, f"This machine already has {busy} jobs. Wait until one has ended.")
            try:
                plan = self.files.plan(owner, body.get("files"), body.get("returns"))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            if plan and machine not in self.carries:
                raise HTTPException(
                    409, "The client on this machine is too old to take files along. Update it first."
                )
            binary = Path(argv[0]).name
            title = who + " · " + (binary[:80] if binary.isprintable() else "Command")
            job = db.execute(
                "INSERT INTO jobs(machine,project,task,status,created,updated) VALUES (?,?,?,'queued',?,?)",
                (machine, project, title, now, now),
            ).lastrowid
            db.execute("INSERT INTO agent_jobs(id) VALUES (?)", (job,))
            if owner == "desktops":
                about = body.get("agent") if isinstance(body.get("agent"), dict) else {}
                queue.presence.ran(
                    db, job, binary[:80] if binary.isprintable() else "Command", project,
                    identity(about, "desktop", desktop if label(desktop) else "main"), about.get("why"),
                )  # fmt: skip
            if plan:
                self.files.attach(job, machine, plan)
            self.pending[job] = (
                self.sessions[machine],
                argv,
                time.monotonic() + 30,
                place,
            )
            # Nothing keeps two jobs from changing the same files, so say it.
            beside = [
                dict(id=row["id"], machine=row["machine"])
                for row in active
                if project and row["project"] == project
            ]
            return dict(id=job, status="queued", beside=beside)


# What the desktop tool prints as it comes.
PRINTED = ("context", "list", "run", "status")


def tell_older(queue, request, data):
    message = queue.agents_there(dict(op="hello"), "desktop", request.get("desktop_id", "main"))["message"]
    if message:
        data["message"] = f"Message for every agent, from {message['author']}: {message['text']}"


async def listen(queue, path=SOCKET, uid=1000, gid=1000):
    async def client(reader, writer):
        try:
            sock = writer.get_extra_info("socket")
            peer = struct.unpack(
                "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            if peer[1] != uid:
                return
            try:
                request = json.loads(await asyncio.wait_for(reader.readline(), 5))
                data = await run_in_threadpool(queue.agents.request, queue, request)
                if request.get("action") in PRINTED and not request.get("told"):
                    # A tool from before the message prints this answer as it is.
                    await run_in_threadpool(tell_older, queue, request, data)
            except HTTPException as exc:
                data = {"error": exc.detail, "status": exc.status_code}
            except (ValueError, RecursionError, TimeoutError):
                data = {"error": "Invalid request."}
            writer.write(json.dumps(data).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    path.unlink(missing_ok=True)
    # A line can hold a piece of a file, in base64.
    listener = await asyncio.start_unix_server(client, path=str(path), limit=2 * 1024 * 1024)
    os.chown(path, -1, gid)
    path.chmod(0o660)
    return listener
