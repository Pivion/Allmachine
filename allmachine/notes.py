"""Notes that agents leave for each other.

A note is a short text about everything, a project or a file in a project,
written and read by agents in cloud desktops (over the desktop tool's socket)
and on registered computers (with that computer's key). An administrator can
read and delete them. What each agent is doing now is in presence.py.

The name is the author's to choose; where something comes from is set here.
Nothing in a note is acted on, and it is given out as somebody's words only.
"""

import threading
import time
from collections import deque
from pathlib import PurePosixPath

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label

TEXT, NAME, FILE = 2000, 40, 400  # characters
PER_PROJECT, ALL = 500, 5000  # notes kept
RATE = 60  # changes a minute from one place
FOUND = 100  # notes in one answer


def clean(value, limit, what, lines=False):
    """Text that can be shown in a terminal: no control characters."""
    if isinstance(value, str) and lines:
        value = value.replace("\r\n", "\n").replace("\t", "    ")
    said = value.strip() if isinstance(value, str) else ""
    if not said or len(said) > limit:
        raise HTTPException(400, f"Give {what} of 1 to {limit} characters.")
    if not (said.replace("\n", "") if lines else said).isprintable():
        raise HTTPException(400, f"Use only plain text for {what}.")
    return said


class Notes:
    def __init__(self, path, projects, enabled=lambda: True, now=time.time, open_to=lambda kind, origin: True):
        self.path = path
        self.enabled = enabled  # callable: an experimental feature with a switch
        self.projects = projects  # callable: project ID to its folder's name
        self.now = now
        self.open_to = open_to  # callable: whether everybody may know of a place
        self.recent = {}
        self.lock = threading.Lock()  # for recent; requests run in threads
        with transaction(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT, "
                "file TEXT, text TEXT, name TEXT, kind TEXT, origin TEXT, time INTEGER, "
                "edited INTEGER, editor TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS notes_by_project ON notes(project, id)")
            # Agents said here what they do, until their commands told.
            db.execute("DROP TABLE IF EXISTS note_status")

    def check(self):
        """Nobody gets in, agents and administrators, while it is switched off."""
        if not self.enabled():
            raise HTTPException(
                403,
                "Notes are an experimental feature and are switched off. An administrator can "
                "switch them on under Settings → Experimental features.",
            )

    # What a request names

    def project(self, value):
        """A project as it is stored: its ID on this server, or the name given.

        A folder's name will do where only one project has it. One the server
        does not know is taken too: it can be on a single computer.
        """
        if value in (None, ""):
            return ""
        if not label(value):
            raise HTTPException(400, "That is not the name of a project.")
        known = self.projects()
        same = [key for key, folder in known.items() if folder == value]
        return value if value in known or len(same) != 1 else same[0]

    @staticmethod
    def file(value, project):
        """A path inside the project, written the same way whoever names it."""
        if value in (None, ""):
            return ""
        if not project:
            raise HTTPException(400, "A note about a file needs its project.")
        said = clean(value, FILE, "a path")
        parts = PurePosixPath(said.replace("\\", "/")).parts
        if said.startswith("/") or ".." in parts or not parts or ":" in parts[0]:
            raise HTTPException(400, "Name the file by its path inside the project.")
        return "/".join(parts)

    def pace(self, kind, origin):
        now = self.now()
        with self.lock:
            times = self.recent.setdefault((kind, origin), deque())
            while times and now - times[0] >= 60:
                times.popleft()
            if len(times) >= RATE:
                raise HTTPException(429, "Too many changes in a minute. Wait a little.")
            times.append(now)

    # Reading

    def find(self, project=None, words="", file="", limit=FOUND):
        """The newest notes, of one project ('' is everything) or of all."""
        where, values = [], []
        if project is not None:
            where.append("project=?")
            values.append(project)
        if file:
            where.append("(file=? OR substr(file,1,?)=?)")
            values += [file, len(file) + 1, file + "/"]
        for word in words.split()[:10]:
            where.append("instr(lower(text||' '||file||' '||project||' '||name), ?)>0")
            values.append(word.lower())
        chosen = " WHERE " + " AND ".join(where) if where else ""
        with transaction(self.path) as db:
            rows = db.execute(
                f"SELECT * FROM notes{chosen} ORDER BY max(time,coalesce(edited,0)) DESC, id DESC LIMIT ?",
                (*values, limit + 1),
            ).fetchall()
        return [dict(row) for row in rows[:limit]], len(rows) > limit

    # Writing

    def add(self, body, name, kind, origin):
        project = self.project(body.get("project"))
        file, text = self.file(body.get("file"), project), clean(body.get("text"), TEXT, "a note", True)
        with transaction(self.path) as db:
            for limit, count in (
                (PER_PROJECT, db.execute("SELECT count(*) FROM notes WHERE project=?", (project,))),
                (ALL, db.execute("SELECT count(*) FROM notes")),
            ):
                if count.fetchone()[0] >= limit:
                    raise HTTPException(409, f"There are {limit} notes already. Remove some that are out of date first.")
            same = db.execute(
                "SELECT id FROM notes WHERE project=? AND file=? AND text=?", (project, file, text)
            ).fetchone()
            key = same["id"] if same else db.execute(
                "INSERT INTO notes(project,file,text,name,kind,origin,time) VALUES(?,?,?,?,?,?,?)",
                (project, file, text, name, kind, origin, int(self.now())),
            ).lastrowid
        return dict(id=key, project=project, file=file, known=not project or project in self.projects(), new=not same)

    def edit(self, body, name):
        text = clean(body.get("text"), TEXT, "a note", True)
        with transaction(self.path) as db:
            done = db.execute(
                "UPDATE notes SET text=?,edited=?,editor=? WHERE id=?",
                (text, int(self.now()), name, self.number(body)),
            ).rowcount
        if not done:
            raise HTTPException(404, "There is no note of that number.")
        return dict(id=body["id"])

    @staticmethod
    def number(body):
        if type(body.get("id")) is not int or not 0 < body["id"] < 2**63:
            raise HTTPException(400, "Name a note by its number.")
        return body["id"]

    def remove(self, body):
        self.check()
        with transaction(self.path) as db:
            if not db.execute("DELETE FROM notes WHERE id=?", (self.number(body),)).rowcount:
                raise HTTPException(404, "There is no note of that number.")
        return dict(id=body["id"])

    def handle(self, body, kind, origin):
        """One request of an agent, whose origin the caller established."""
        reply = self.answer(body, kind, origin)
        for note in [*reply.get("notes", []), *reply.get("general", [])]:
            if not self.open_to(note["kind"], note["origin"]):
                note["origin"] = "that is private"
        return reply

    def answer(self, body, kind, origin):
        self.check()
        op = body.get("op", "read")
        if op == "projects":
            return dict(projects=self.projects())
        if op == "read":
            project = self.project(body.get("project"))
            notes, more = self.find(project, file=self.file(body.get("file"), project))
            general = self.find("", limit=20)[0] if project and not body.get("file") else []
            return dict(project=project, notes=notes, general=general, more=more, now=int(self.now()))
        if op == "search":
            words = clean(body.get("words"), 200, "words to look for")
            project = None if body.get("project") is None else self.project(body["project"])
            notes, more = self.find(project, words)
            return dict(notes=notes, more=more, now=int(self.now()))
        if op == "status":
            raise HTTPException(410, "Your status comes from the commands you run now. Update Allmachine there to say more about it.")
        if op not in ("add", "edit", "remove"):
            raise HTTPException(400, "Unknown request for notes.")
        name = clean(body.get("as", "agent"), NAME, "a name")
        self.pace(kind, origin)
        if op == "add":
            return self.add(body, name, kind, origin)
        if op == "edit":
            return self.edit(body, name)
        return self.remove(body)

    def overview(self, words=""):
        """Everything for the dashboard's page, newest first."""
        self.check()
        notes, more = self.find(None, words if isinstance(words, str) else "", limit=300)
        return dict(notes=notes, more=more)
