"""Single-user dashboard and pull queue. Run one server process per database."""

import hmac
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from .common import label, web_url

ASSETS = Path(__file__).with_name("web")
ONLINE = 20
MAX_LOG = 8192
MAX_BODY = 128 * 1024
SESSION_SECONDS = 12 * 3600


def matches(value, expected):
    return isinstance(value, str) and hmac.compare_digest(
        value.encode(), expected.encode()
    )


@contextmanager
def transaction(path):
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


class Queue:
    def __init__(self, path, machines):
        self.path = path
        self.machines = machines
        # A restart requires workers to announce their mounts again.
        self.live = {}
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY, machine TEXT, project TEXT, task TEXT,
                status TEXT, created INTEGER, updated INTEGER, log TEXT DEFAULT ''
            )""")

    def snapshot(self):
        now = int(time.time())
        with transaction(self.path) as db:
            machines = []
            for key, info in self.machines.items():
                seen, projects, mounted = self.live.get(key, (0, {}, False))
                machines.append(
                    dict(
                        id=key,
                        name=info["name"],
                        screen=info.get("screen"),
                        online=now - seen < ONLINE,
                        mounted=mounted,
                        projects=projects,
                    )
                )
            jobs = [
                dict(row)
                for row in db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 25")
            ]
        return dict(machines=machines, jobs=jobs)

    def start(self, body):
        now = int(time.time())
        machine, project, task = (body.get(k) for k in ("machine", "project", "task"))
        if set(body) != {"machine", "project", "task"} or not all(
            map(label, (machine, project, task))
        ):
            raise HTTPException(400, "Invalid job")
        with transaction(self.path) as db:
            seen, offered, mounted = self.live.get(machine, (0, {}, False))
            if (
                not mounted
                or now - seen >= ONLINE
                or task not in offered.get(project, [])
            ):
                raise HTTPException(409, "Machine, mount or task unavailable")
            if db.execute(
                """SELECT 1 FROM jobs WHERE project=?
                AND status IN ('queued','running')""",
                (project,),
            ).fetchone():
                raise HTTPException(409, "A job is already active for this project")
            job = db.execute(
                """INSERT INTO jobs(machine,project,task,status,created,updated)
                VALUES (?,?,?,'queued',?,?)""",
                (machine, project, task, now, now),
            )
            return {"id": job.lastrowid}

    def tick(self, body, auth):
        machine = body.get("machine")
        if (
            not label(machine)
            or machine not in self.machines
            or not matches(auth, "Bearer " + self.machines[machine]["token"])
        ):
            raise HTTPException(401, "Unknown worker")
        offered = body.get("projects")
        if not isinstance(offered, dict) or any(
            not label(p) or not isinstance(ts, list) or not all(map(label, ts))
            for p, ts in offered.items()
        ):
            raise HTTPException(400, "Invalid project list")
        now = int(time.time())
        mounted = body.get("mounted") is True
        report = body.get("report")
        with transaction(self.path) as db:
            self.live[machine] = now, offered if mounted else {}, mounted
            if report is not None:
                if (
                    not isinstance(report, dict)
                    or type(report.get("id")) is not int
                    or report.get("status") not in ("running", "success", "failed")
                    or not isinstance(report.get("log"), str)
                ):
                    raise HTTPException(400, "Invalid result")
                # Only the assigned worker can update its running job. Retries are harmless.
                db.execute(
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
                return {}
            # Never rerun an uncertain job after an interrupted request or power failure.
            db.execute(
                """UPDATE jobs SET status='interrupted', updated=?
                WHERE machine=? AND status='running'""",
                (now, machine),
            )
            item = db.execute(
                """SELECT id,project,task FROM jobs WHERE machine=?
                AND status='queued' ORDER BY id LIMIT 1""",
                (machine,),
            ).fetchone()
            if item:
                if not mounted or item["task"] not in offered.get(item["project"], []):
                    db.execute(
                        "UPDATE jobs SET status='unavailable',updated=? WHERE id=?",
                        (now, item["id"]),
                    )
                else:
                    db.execute(
                        "UPDATE jobs SET status='running',updated=? WHERE id=?",
                        (now, item["id"]),
                    )
                    return {"job": dict(item)}
            return {}


def create_app(config, db_path, *, demo=False):
    origin = web_url(config["url"], demo=demo, origin=True)
    desktop = web_url(config["desktop"]) if config.get("desktop") else None
    key = config["key"]
    machines = config["machines"]
    secrets = [key]
    for name, m in machines.items():
        if not label(name) or not label(m["name"]):
            raise ValueError("Bad machine name")
        if m.get("screen"):
            web_url(m["screen"])
        secrets.append(m["token"])
    if (
        not machines
        or len(set(secrets)) != len(secrets)
        or any(
            not s.isascii() or len(s) < 32 or s.startswith("CHANGE") for s in secrets
        )
    ):
        raise ValueError("Use separate random keys of at least 32 characters")
    queue = Queue(db_path, machines)

    def sign(expiry):
        return expiry + "." + hmac.digest(key.encode(), expiry.encode(), "sha256").hex()

    def logged_in(request):
        if demo:
            return True
        cookie = request.cookies.get("__Host-allmachine", "")
        expiry = cookie.partition(".")[0]
        return (
            expiry.isascii()
            and expiry.isdigit()
            and len(expiry) <= 12
            and int(expiry) > time.time()
            and matches(cookie, sign(expiry))
        )

    async def api(request):
        action = request.path_params["action"]
        if action == "state" and request.method == "GET":
            if not logged_in(request):
                raise HTTPException(401)
            state = await run_in_threadpool(queue.snapshot)
            return JSONResponse(dict(**state, desktop=desktop, demo=demo))
        if request.method != "POST":
            raise HTTPException(405)
        if action != "worker" and request.headers.get("origin") != origin:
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
            return JSONResponse(
                await run_in_threadpool(
                    queue.tick, body, request.headers.get("authorization")
                )
            )
        if action == "login" and not demo:
            if not matches(body.get("key"), key):
                raise HTTPException(401, "Invalid access key")
            response = JSONResponse({})
            response.set_cookie(
                "__Host-allmachine",
                sign(str(int(time.time()) + SESSION_SECONDS)),
                max_age=SESSION_SECONDS,
                httponly=True,
                secure=True,
                samesite="strict",
            )
            return response
        if not logged_in(request):
            raise HTTPException(401)
        if action == "logout":
            response = JSONResponse({})
            response.delete_cookie(
                "__Host-allmachine", secure=True, httponly=True, samesite="strict"
            )
            return response
        if action == "jobs":
            return JSONResponse(
                await run_in_threadpool(queue.start, body), status_code=201
            )
        raise HTTPException(404)

    async def asset(request):
        name = request.url.path.lstrip("/") or "index.html"
        if name not in ("index.html", "app.js", "style.css"):
            raise HTTPException(404)
        return FileResponse(ASSETS / name)

    app = Starlette(
        routes=[
            Route("/api/{action}", api, methods=["GET", "POST"]),
            Route("/{rest:path}", asset),
        ]
    )

    async def headers(request, call_next):
        if request.headers.get("host") != urlsplit(origin).netloc:
            return JSONResponse({"error": "Unexpected host"}, status_code=400)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=headers)
    return app
