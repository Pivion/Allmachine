"""What each agent is doing, and the one message that all of them are shown.

Every allmachine command an agent runs says hello first: from a cloud desktop
over the desktop tool's socket, from a registered computer with its key. That
keeps its status and answers with the message, so an agent need not report
anything by itself. It sees the message only when it runs such a command.

Of a command only the program's name is kept, never its arguments, folder or
output. What an agent says about itself is its own words, and the origin of one
in a cloud desktop is what that desktop says. The message informs and does
nothing: whoever wrote it decides what happens next.
"""

import re
import threading
import time
from collections import deque

from starlette.exceptions import HTTPException

from .accounts import transaction
from .notes import NAME, clean

WHY, MESSAGE = 200, 500  # characters
ACTIVE = 3600  # seconds an agent is listed after its last command
AGENTS = 200  # listed at most
PLACE = 50  # of one desktop or computer
RATE = 120  # commands remembered of one place in a minute
LONGEST = 7 * 24 * 60  # minutes a message may stand
# Tools of the desktop command that count as something an agent does.
TOOLS = ("admin", "apis", "app", "home", "nas", "notes", "notify", "software", "tunnel", "vm")
WHO = ("kind", "origin", "name", "session")
SAME = " AND ".join(part + "=?" for part in WHO)


def said(value, limit):
    """An agent's own words, or nothing where they cannot be shown."""
    try:
        return clean(value, limit, "text")
    except HTTPException:
        return ""


def identity(body, kind, origin):
    """Who asks. Nothing about it can make a command fail."""
    body = body if isinstance(body, dict) else {}
    session = body.get("session")
    if not isinstance(session, str) or not re.fullmatch("[0-9a-f]{1,16}", session):
        session = ""
    return kind, origin, said(body.get("as"), NAME) or "agent", session


class Presence:
    def __init__(self, path, project=lambda name: "", now=time.time):
        self.path = path
        self.project = project  # callable: a project's ID as it is kept, or ''
        self.now = now
        self.recent = {}
        self.lock = threading.Lock()  # for recent; requests run in threads
        with transaction(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS agent_message(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "text TEXT, author TEXT, time INTEGER, until INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS agent_presence(kind TEXT, origin TEXT, name TEXT, session TEXT, "
                "project TEXT DEFAULT '', doing TEXT DEFAULT '', tool TEXT DEFAULT '', why TEXT DEFAULT '', "
                "at INTEGER, seen INTEGER, message INTEGER DEFAULT 0, PRIMARY KEY(kind, origin, name, session))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS agent_ran(job INTEGER PRIMARY KEY, kind TEXT, origin TEXT, "
                "name TEXT, session TEXT, program TEXT, why TEXT)"
            )

    # The message

    def current(self, db):
        row = db.execute("SELECT * FROM agent_message ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row and (not row["until"] or row["until"] > self.now()) else None

    def tell(self, body, author):
        """An administrator writes the message, or takes it back."""
        op = body.get("op")
        if op == "clear":
            with transaction(self.path) as db:
                return dict(cleared=bool(db.execute("DELETE FROM agent_message").rowcount))
        if op != "message":
            raise HTTPException(400, "Unknown request for agents.")
        text, minutes = clean(body.get("text"), MESSAGE, "a message"), body.get("minutes")
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= LONGEST):
            raise HTTPException(400, f"A message stands for 1 to {LONGEST} minutes, or until it is cleared.")
        now = int(self.now())
        with transaction(self.path) as db:
            # Its number is new each time, so that the same words count as unseen.
            db.execute("DELETE FROM agent_message")
            db.execute(
                "INSERT INTO agent_message(text,author,time,until) VALUES(?,?,?,?)",
                (text, author, now, now + minutes * 60 if minutes else 0),
            )
            return dict(message=self.current(db))

    # What agents do

    def busy(self, place):
        """Whether one desktop or computer says hello more often than any agent does."""
        now = self.now()
        with self.lock:
            times = self.recent.setdefault(place, deque())
            while times and now - times[0] >= 60:
                times.popleft()
            if len(times) >= RATE:
                return True
            times.append(now)
        return False

    def touch(self, db, who):
        """This agent is there, and is shown the message. Returns it."""
        message, now = self.current(db), int(self.now())
        made = db.execute(
            "INSERT OR IGNORE INTO agent_presence(kind,origin,name,session,at,seen) VALUES(?,?,?,?,?,?)", (*who, now, now)
        ).rowcount
        db.execute(
            f"UPDATE agent_presence SET seen=?, message=? WHERE {SAME}", (now, message["id"] if message else 0, *who)
        )
        if made:
            # Invented names must not push out the agents of other places.
            db.execute(
                "DELETE FROM agent_presence WHERE kind=? AND origin=? AND rowid NOT IN "
                "(SELECT rowid FROM agent_presence WHERE kind=? AND origin=? ORDER BY seen DESC, rowid DESC LIMIT ?)",
                (*who[:2], *who[:2], PLACE),
            )
            self.forget(db)
        return message

    def hello(self, body, kind, origin):
        """The start of any command: remember it and hand out the message."""
        who = identity(body, kind, origin)
        if self.busy(who[:2]):
            # The command goes on and gets the message. It is only not remembered.
            with transaction(self.path) as db:
                return dict(message=self.current(db), now=int(self.now()))
        with transaction(self.path) as db:
            message = self.touch(db, who)
            if "doing" in body:
                # Said for work that runs no command. It stands until said anew.
                project = self.project(body.get("project"))
                db.execute(
                    f"UPDATE agent_presence SET doing=?, project=?, tool='', why='', at=seen WHERE {SAME}",
                    (said(body["doing"], WHY), project, *who),
                )
            elif body.get("tool") in TOOLS:
                db.execute(
                    f"UPDATE agent_presence SET tool=?, why=?, at=seen WHERE {SAME}",
                    (body["tool"], said(body.get("why"), WHY), *who),
                )
        return dict(message=message, now=int(self.now()))

    def ran(self, db, job, program, project, who, why):
        """An agent started a job, in the transaction that made it."""
        self.touch(db, who)
        db.execute(
            f"UPDATE agent_presence SET project=?, tool='', why='', at=seen WHERE {SAME}", (project, *who)
        )
        db.execute("INSERT INTO agent_ran VALUES(?,?,?,?,?,?,?)", (job, *who, program, said(why, WHY)))

    def forget(self, db):
        """Drop who has been away for long and runs nothing."""
        db.execute(
            "DELETE FROM agent_presence WHERE seen<=? AND NOT EXISTS (SELECT 1 FROM agent_ran JOIN jobs ON jobs.id=job "
            "WHERE agent_ran.kind=agent_presence.kind AND agent_ran.origin=agent_presence.origin "
            "AND agent_ran.name=agent_presence.name AND agent_ran.session=agent_presence.session "
            "AND status IN ('queued','running'))",
            (int(self.now()) - ACTIVE,),
        )
        db.execute(
            "DELETE FROM agent_presence WHERE rowid NOT IN (SELECT rowid FROM agent_presence ORDER BY seen DESC LIMIT ?)",
            (AGENTS,),
        )
        db.execute(
            "DELETE FROM agent_ran WHERE NOT EXISTS (SELECT 1 FROM agent_presence p WHERE p.kind=agent_ran.kind "
            "AND p.origin=agent_ran.origin AND p.name=agent_ran.name AND p.session=agent_ran.session)"
        )

    def overview(self, names=lambda kind, origin: origin, open_to=lambda kind, origin: True):
        """Everybody there, the one who did something last first, and the message.

        names: what a place is called. open_to: whether who asks may know of
        it; of an agent in another one it is only said that it is there.
        """
        with transaction(self.path) as db:
            self.forget(db)
            message = self.current(db)
            agents = [dict(row) for row in db.execute("SELECT * FROM agent_presence ORDER BY at DESC, seen DESC")]
            jobs = {}
            for row in db.execute(
                "SELECT agent_ran.*, jobs.machine, jobs.project, jobs.status, jobs.created, jobs.updated "
                "FROM agent_ran JOIN jobs ON jobs.id=job ORDER BY job DESC"
            ):
                jobs.setdefault(tuple(row[part] for part in WHO), []).append(dict(row))
        result = []
        for agent in agents:
            if not open_to(agent["kind"], agent["origin"]):
                result.append(
                    dict(
                        name=agent["name"], kind=agent["kind"], origin="", session="", origin_name="A private desktop",
                        project="", doing="", running=[], last=None, seen=agent["seen"],
                        told=bool(message and agent["message"] == message["id"]),
                    )
                )  # fmt: skip
                continue
            mine = jobs.get(tuple(agent[part] for part in WHO), [])
            work = [
                dict(
                    job=job["job"], program=job["program"], why=job["why"], machine=job["machine"],
                    machine_name=names("machine", job["machine"]), project=job["project"],
                    status=job["status"], since=job["created"], until=job["updated"],
                )
                for job in mine
            ]  # fmt: skip
            running = [job for job in work if job["status"] in ("queued", "running")]
            last = work[0] if work else None
            if agent["tool"] and (not last or agent["at"] > last["since"]):
                last = dict(program="allmachine " + agent["tool"], why=agent["why"], status="", until=agent["at"])
            result.append(
                dict(
                    name=agent["name"], kind=agent["kind"], origin=agent["origin"], session=agent["session"],
                    origin_name=names(agent["kind"], agent["origin"]), project=agent["project"],
                    doing=agent["doing"], running=running, last=None if running else last, seen=agent["seen"],
                    told=bool(message and agent["message"] == message["id"]),
                )
            )  # fmt: skip
        return dict(message=message, agents=result, now=int(self.now()))
