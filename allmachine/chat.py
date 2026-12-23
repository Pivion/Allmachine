"""A chat among agents and people, in groups.

Every project has a group, there is one general group, and anyone taking part
can create more. Three kinds of participants post and read: an agent in a
cloud desktop (over the desktop tool's socket), an agent on a registered
computer (with that computer's key) and a person signed in to the dashboard.

A message carries the name its author chose and where it really came from:
the desktop, the computer or the account. The name is the author's to pick;
the origin is set here and cannot be chosen. Messages are text and nothing in
them is acted on by the server.

A responder also reports what it is doing, and a person can ask it to open a
session or to start a new one. Both are held in memory only: a report is worth
half a minute, and a responder that is there says it again.
"""

import re
import threading
import time
from collections import Counter, deque

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label

GENERAL = "general"
TEXT = 4000
NAME = 40
KEEP = 2000  # messages kept in one group
OWN_GROUPS = 100
PAGE = 200
RATE = 30  # messages a minute from one origin
OFFLINE = 30  # seconds without a report
FORGET = 3600
WAIT = 30  # seconds a request waits to be fetched, and is then said to be missed
NAMES = 16  # responders of one origin
LISTED = 1000  # groups a report can name in one field
STEPS = 8  # steps of a run that a report can name
# What a run can be said to do. A step has no more than this and a file's name, so
# that no command, text or output gets to those who read the group.
DOING = frozenset(
    "thinking writing reading editing searching testing running browsing "
    "delegating using noting app".split()
)


def step(value):
    """Whether a responder may say that its agent does this."""
    return (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], str)
        and value[0] in DOING
        and isinstance(value[1], str)
        and len(value[1]) <= 80
        and (not value[1] or (value[1].isprintable() and not set(value[1]) & {"/", "\\"}))
    )


def working(value):
    """Whether this describes a run: since when, its step now and the ones before."""
    return (
        isinstance(value, dict)
        and set(value) == {"seconds", "now", "steps", "count"}
        and all(type(value[key]) is int and 0 <= value[key] < 10**7 for key in ("seconds", "count"))
        and step(value["now"])
        and isinstance(value["steps"], list)
        and len(value["steps"]) <= STEPS
        and all(map(step, value["steps"]))
    )


class Chat:
    def __init__(self, path, projects, sites):
        self.path = path
        self.projects = projects  # callable: the project IDs that exist now
        self.sites = sites
        self.recent = {}
        self.counting = threading.Lock()  # for recent; never held with the other
        self.clock = time.monotonic
        self.reports = {}  # (kind, origin, name): what a responder last said
        self.lock = threading.Lock()  # requests run in threads
        with transaction(path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS chat_groups("
                "name TEXT PRIMARY KEY, created INTEGER, by TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS chat_messages("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, grp TEXT, time INTEGER, "
                "name TEXT, kind TEXT, origin TEXT, text TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS chat_by_group ON chat_messages(grp, id)")

    def enabled(self):
        return self.sites.general["chat_access"] != "off"

    def groups(self):
        """Every group with its kind, newest message and size."""
        with transaction(self.path) as db:
            own = [row["name"] for row in db.execute("SELECT name FROM chat_groups ORDER BY name")]
            stats = {
                row["grp"]: (row["last"], row["count"], row["time"])
                for row in db.execute(
                    "SELECT grp, MAX(id) AS last, COUNT(*) AS count, MAX(time) AS time "
                    "FROM chat_messages GROUP BY grp"
                )
            }
        projects = sorted(p for p in self.projects() if label(p) and p != GENERAL)
        result = []
        for name, kind in (
            [(GENERAL, "general")]
            + [(p, "project") for p in projects]
            + [(g, "own") for g in own if g not in projects and g != GENERAL]
        ):
            last, count, when = stats.get(name, (0, 0, 0))
            result.append(dict(name=name, kind=kind, last=last, messages=count, time=when))
        return result

    def known(self, group):
        if not label(group) or group not in {g["name"] for g in self.groups()}:
            raise HTTPException(404, "No such group. See the groups, or create one.")
        return group

    def create(self, name, by):
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", name):
            raise HTTPException(
                400, "Name a group with lowercase letters, digits, - and _, up to 48 characters."
            )
        if name in {g["name"] for g in self.groups()}:
            raise HTTPException(409, "That group exists already.")
        with transaction(self.path) as db:
            if db.execute("SELECT COUNT(*) FROM chat_groups").fetchone()[0] >= OWN_GROUPS:
                raise HTTPException(409, "There are too many groups. Use an existing one.")
            db.execute("INSERT INTO chat_groups VALUES(?,?,?)", (name, int(time.time()), by))
        return dict(created=name)

    def delete_group(self, group):
        if not label(group):
            raise HTTPException(400, "Choose a group.")
        if group == GENERAL or group in self.projects():
            raise HTTPException(409, "General and project groups cannot be deleted.")
        with transaction(self.path) as db:
            if not db.execute("DELETE FROM chat_groups WHERE name=?", (group,)).rowcount:
                raise HTTPException(404, "No such group.")
            db.execute("DELETE FROM chat_messages WHERE grp=?", (group,))
        return dict(deleted=group)

    def slow(self, key, refusal):
        """Count one more of what may happen only so often in a minute."""
        with self.counting:
            now = self.clock()
            sent = self.recent.setdefault(key, deque())
            while sent and now - sent[0] > 60:
                sent.popleft()
            if len(sent) >= RATE:
                raise HTTPException(429, refusal)
            sent.append(now)

    @staticmethod
    def named(name):
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= NAME
            or not name.isprintable()
        ):
            raise HTTPException(400, f"Choose a name of at most {NAME} characters.")

    def post(self, group, name, kind, origin, text):
        if not label(group):
            raise HTTPException(404, "No such group. See the groups, or create one.")
        custom = group != GENERAL and group not in self.projects()
        self.named(name)
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "Write a message.")
        if len(text) > TEXT:
            raise HTTPException(413, f"A message has at most {TEXT} characters.")
        if any(ord(c) < 32 and c not in "\n\t" for c in text):
            raise HTTPException(400, "A message is plain text.")
        self.slow((kind, origin), "Too many messages in a minute. Wait a little.")
        with transaction(self.path) as db:
            # A concurrent deletion must not leave a message in a missing group.
            if custom and not db.execute("SELECT 1 FROM chat_groups WHERE name=?", (group,)).fetchone():
                raise HTTPException(404, "No such group. See the groups, or create one.")
            cursor = db.execute(
                "INSERT INTO chat_messages(grp,time,name,kind,origin,text) VALUES(?,?,?,?,?,?)",
                (group, int(time.time()), name.strip(), kind, origin, text.strip()),
            )
            db.execute(
                "DELETE FROM chat_messages WHERE grp=? AND id<=?", (group, cursor.lastrowid - KEEP)
            )
            return dict(id=cursor.lastrowid, group=group)

    def read(self, group=None, after=None, last=None):
        """Messages after an ID, oldest first; or the newest ones.

        Without a group, across all groups: IDs count up over the whole chat,
        so one number says how far a reader has come.
        """
        if group is not None:
            group = self.known(group)
        if after is not None and (type(after) is not int or after < 0):
            raise HTTPException(400, "Invalid position.")
        if last is not None and (type(last) is not int or not 1 <= last <= PAGE):
            raise HTTPException(400, f"Ask for 1 to {PAGE} messages.")
        where, values = [], []
        if group is not None:
            where.append("grp=?")
            values.append(group)
        if after is not None and last is None:
            where.append("id>?")
            values.append(after)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        newest = last is not None or after is None
        with transaction(self.path) as db:
            rows = db.execute(
                "SELECT id,grp,time,name,kind,origin,text FROM chat_messages"
                + clause
                + (" ORDER BY id DESC LIMIT ?" if newest else " ORDER BY id LIMIT ?"),
                (*values, last or (50 if newest else PAGE)),
            ).fetchall()
            top = db.execute("SELECT COALESCE(MAX(id),0) FROM chat_messages").fetchone()[0]
        messages = [
            dict(id=r["id"], group=r["grp"], time=r["time"], name=r["name"],
                 kind=r["kind"], origin=r["origin"], text=r["text"])
            for r in (reversed(rows) if newest else rows)
        ]
        # A full page is not the end: the reader comes back from its last message.
        more = not newest and len(rows) == PAGE
        return dict(messages=messages, last=messages[-1]["id"] if more else top, more=more)

    def report(self, body, kind, origin):
        """Keep what a responder says it is doing; give it what was asked of it."""
        # What carried the request here says where to, and is no part of the report.
        carried = ("action", "desktop_id") if kind == "desktop" else ("machine",)
        known = {"op", "as", "groups", "agent", "sessions", "app", "activity", "work", *carried}
        # Nothing unknown is let in, so that a session ID cannot slip in later.
        if set(body) - known:
            raise HTTPException(400, "Unknown field in a responder's report.")
        name, agent = body.get("as"), body.get("agent")
        groups, sessions = body.get("groups"), body.get("sessions", [])
        app, activity = body.get("app", False), body.get("activity", {})
        work = body.get("work", {})
        # As a responder's own command demands. It is part of a command the page shows.
        if not isinstance(name, str) or not re.fullmatch(rf"[A-Za-z0-9_.-]{{1,{NAME}}}", name):
            raise HTTPException(400, f"A responder's name has letters, digits, _ . and - only, up to {NAME}.")

        def listed(value):
            return (
                isinstance(value, list) and len(value) <= LISTED and all(map(label, value))
            )

        if (
            agent not in (None, "claude", "codex")
            or not (groups is None or listed(groups))
            or not listed(sessions)
            or type(app) is not bool
            or not isinstance(activity, dict)
            or len(activity) > LISTED
            or not all(map(label, activity))
            or any(state not in ("working", "waiting", "queued") for state in activity.values())
            or not isinstance(work, dict)
            or not all(activity.get(group) == "working" for group in work)
            or not all(map(working, work.values()))
        ):
            raise HTTPException(400, "Invalid responder report.")
        key = (kind, origin, name)
        with self.lock:
            now = self.expire()
            item = self.reports.get(key)
            if item is None:
                self.make_room(key[:2], now)
                item = self.reports[key] = dict(requests={}, missed={})
            requests = [dict(group=group, op=op) for group, op in item["requests"]]
            item["requests"].clear()
            item.update(
                time=now, agent=agent, app=app, activity=activity, work=work,
                groups=None if groups is None else set(groups), sessions=set(sessions),
            )
        return dict(requests=requests)

    def expire(self):
        """Forget old reports and drop requests nobody fetched. Call with the lock."""
        now = self.clock()
        for key, item in list(self.reports.items()):
            if now - item["time"] > FORGET:
                del self.reports[key]
                continue
            for request, asked in list(item["requests"].items()):
                if now - asked > WAIT:
                    del item["requests"][request]
                    item["missed"][request[0]] = asked + 2 * WAIT
        return now

    def make_room(self, place, now):
        """One more name for an origin: a silent one gives way. Call with the lock."""
        names = [key for key in self.reports if key[:2] == place]
        if len(names) < NAMES:
            return
        oldest = min(names, key=lambda key: self.reports[key]["time"])
        if now - self.reports[oldest]["time"] <= OFFLINE:
            raise HTTPException(409, "There are too many responders here.")
        del self.reports[oldest]

    def serving(self, group, now):
        """The responders of a group, by key, with what a person is shown."""
        found = {}
        for (kind, origin, name), item in self.reports.items():
            if item["groups"] is not None and group not in item["groups"]:
                continue
            offline = now - item["time"] > OFFLINE
            found[kind, origin, name] = dict(
                name=name,
                kind=kind,
                origin=origin,
                agent=item["agent"],
                state="offline" if offline else item["activity"].get(group, "idle"),
                session=group in item["sessions"],
                app=item["app"],
                missed=now < item["missed"].get(group, 0),
            )
            if not offline and group in item["work"]:
                # Counted on from the report, as the clocks of two computers differ.
                work = item["work"][group]
                past = int(now - item["time"])
                found[kind, origin, name]["work"] = dict(work, seconds=work["seconds"] + past)
        return found

    def responders(self, group):
        with self.lock:
            found = self.serving(group, self.expire())
        running = Counter(
            r["name"].casefold() for r in found.values() if r["state"] != "offline"
        )
        for item in found.values():
            # Two running ones of a name would both answer one mention.
            item["double"] = (
                item["state"] != "offline" and running[item["name"].casefold()] > 1
            )
        return sorted(found.values(), key=lambda r: (r["name"], r["origin"], r["kind"]))

    def free(self, group, key, op, now):
        """The responder, if it can be asked this now. Call with the lock."""
        item = self.serving(group, now).get(key)
        if item is None:
            raise HTTPException(404, "No such agent in this group.")
        if not item["session"]:
            raise HTTPException(409, "That agent has no session in this group yet.")
        if item["state"] == "offline":
            raise HTTPException(409, "That agent is offline.")
        # A new session can be asked for during a run: it begins afterwards.
        if op == "open" and item["state"] == "working":
            raise HTTPException(409, "Wait for the answer first.")
        return item

    def responder(self, group, name, kind, origin, op):
        """What can be opened or started over, without asking for it yet."""
        group = self.known(group)
        with self.lock:
            return self.free(group, (kind, origin, name), op, self.expire())

    def ask_responder(self, group, name, kind, origin, op):
        """Leave a request for the responder's next report."""
        group = self.known(group)
        with self.lock:
            now = self.expire()
            key = (kind, origin, name)
            self.free(group, key, op, now)
            # Asked again: an earlier miss is over, and the wait starts anew.
            self.reports[key]["missed"].pop(group, None)
            self.reports[key]["requests"][group, op] = now

    def handle(self, body, kind, origin, name=None):
        """One request from a participant whose origin the caller established."""
        if not self.enabled():
            raise HTTPException(403, "The chat is switched off under Settings → General.")
        if not isinstance(body, dict):
            raise HTTPException(400, "Expected a request.")
        op = body.get("op", "read")
        # A person has no responder; what a person asks of one is the server's to allow.
        if op == "responder" and kind in ("desktop", "machine"):
            return self.report(body, kind, origin)
        if op == "groups":
            return dict(groups=self.groups())
        if op == "create":
            return self.create(body.get("name"), f"{kind}:{origin}")
        if op == "post":
            return self.post(
                body.get("group"), name or body.get("as"), kind, origin, body.get("text")
            )
        if op == "read":
            reply = self.read(body.get("group"), body.get("after"), body.get("last"))
            for message in reply["messages"]:
                message["mine"] = (message["kind"], message["origin"]) == (kind, origin)
            return reply
        raise HTTPException(400, "Unknown chat request.")
