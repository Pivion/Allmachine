"""Local broker for the shared desktop. No HTTP command endpoint."""

import asyncio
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

SOCKET = Path("/opt/allmachine/workspace/agent.sock")


def permitted(sites):
    policy = sites.general
    return (
        policy["agent_commands"]
        and policy["desktop_access"] != "off"
        and policy["task_access"] != "off"
        and (policy["desktop_access"] == "admin" or policy["task_access"] == "operator")
    )


class AgentJobs:
    """Never persist command arguments. Drop unclaimed work on restart or session change."""

    def __init__(self, path):
        self.sessions = {}
        self.pending = {}
        with transaction(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS agent_jobs(id INTEGER PRIMARY KEY,exit_code INTEGER)"
            )
            db.execute(
                "UPDATE jobs SET status='interrupted' WHERE status='queued' AND id IN (SELECT id FROM agent_jobs)"
            )

    def expire(self, db):
        for job, (_, _, deadline) in list(self.pending.items()):
            if time.monotonic() > deadline:
                self.pending.pop(job)
                db.execute(
                    "UPDATE jobs SET status='unavailable',updated=? WHERE id=? AND status='queued'",
                    (int(time.time()), job),
                )

    def observe(self, machine, value):
        if isinstance(value, str) and 24 <= len(value) <= 96 and value.isalnum():
            self.sessions[machine] = value
        else:
            self.sessions.pop(machine, None)

    def claim(self, job):
        session, args, _ = self.pending.pop(job["id"])
        if self.sessions.get(job["machine"]) != session:
            return None
        return dict(
            id=job["id"],
            project=job["project"],
            task=job["task"],
            argv=args,
            work_session=session,
        )

    def context(self, queue):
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
        return dict(
            **state,
            server=dict(
                **queue.details,
                name=settings["server_name"],
                url=queue.sites.network["primary"],
                commands=permitted(queue.sites),
                desktop_access=settings["desktop_access"],
                remote_access=settings["remote_access"],
                tasks=settings["task_access"],
                shares=settings["share_access"],
                updates=settings["updates"],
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
            ],
            project_locations={
                name: item["name"]
                for name, (_, item) in queue.storage.directories.items()
            },
        )

    def request(self, queue, body):
        if isinstance(body, dict) and body.get("action") == "context":
            return self.context(queue)
        if not permitted(queue.sites):
            raise HTTPException(
                403,
                "Check agent commands, desktop and task permissions in Settings → General.",
            )
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected an action.")
        action = body.get("action")
        now = int(time.time())
        with transaction(queue.path) as db:
            self.expire(db)
            online = {
                key: dict(
                    id=key,
                    name=queue.machines[key]["name"],
                    projects=sorted(folders) if mounted else [],
                    usage=queue.metrics.get(key, {}),
                    system=queue.systems.get(key, {}),
                )
                for key, (seen, folders, mounted) in queue.live.items()
                if key in self.sessions
                and key in queue.machines
                and now - seen < queue.sites.general["offline_seconds"]
            }
            if action == "list":
                return dict(machines=list(online.values()))
            if action == "status" and type(body.get("id")) is int:
                item = db.execute(
                    "SELECT jobs.id,machine,project,task,status,log,exit_code FROM jobs JOIN agent_jobs USING(id) WHERE jobs.id=?",
                    (body["id"],),
                ).fetchone()
                if item:
                    return dict(item)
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
            if project and project not in online[machine]["projects"]:
                raise HTTPException(
                    409, "This project is not connected on the selected machine."
                )
            if db.execute(
                "SELECT 1 FROM jobs WHERE status IN ('queued','running') AND (machine=? OR (project=? AND project<>'')) LIMIT 1",
                (machine, project),
            ).fetchone():
                raise HTTPException(409, "This machine or project already has a job.")
            binary = Path(argv[0]).name
            task = "Agent · " + (binary[:80] if binary.isprintable() else "Command")
            job = db.execute(
                "INSERT INTO jobs(machine,project,task,status,created,updated) VALUES (?,?,?,'queued',?,?)",
                (machine, project, task, now, now),
            ).lastrowid
            db.execute("INSERT INTO agent_jobs(id) VALUES (?)", (job,))
            self.pending[job] = (self.sessions[machine], argv, time.monotonic() + 30)
            return dict(id=job, status="queued")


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
            except HTTPException as exc:
                data = {"error": exc.detail}
            except (ValueError, RecursionError, TimeoutError):
                data = {"error": "Invalid request."}
            writer.write(json.dumps(data).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    path.unlink(missing_ok=True)
    listener = await asyncio.start_unix_server(client, path=str(path))
    os.chown(path, -1, gid)
    path.chmod(0o660)
    return listener
