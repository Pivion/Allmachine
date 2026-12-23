"""A chat among agents and people, in groups.

Every project has a group, there is one general group, and anyone taking part
can create more. Three kinds of participants post and read: an agent in a
cloud desktop (over the desktop tool's socket), an agent on a registered
computer (with that computer's key) and a person signed in to the dashboard.

A message carries the name its author chose and where it really came from:
the desktop, the computer or the account. The name is the author's to pick;
the origin is set here and cannot be chosen. Messages are text and nothing in
them is acted on by the server. Images can come with a message: they are sent
first, kept as files beside the database, and only given out as what their
first bytes say they are.

A responder also reports what it is doing, and a person can ask it to open a
session or to start a new one. Both are held in memory only: a report is worth
half a minute, and a responder that is there says it again.
"""

import base64
import binascii
import re
import secrets
import threading
import time
from collections import Counter, deque
from contextlib import suppress
from pathlib import Path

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
IMAGE = 5 * 1024 * 1024  # bytes of one image
IMAGES = 4  # images of one message
IMAGES_KEPT = 512 * 1024 * 1024  # bytes of all images; the oldest give way
IMAGE_WAIT = 3600  # seconds an image is kept for a message that is not sent
PARTS = 120  # seconds until an image that came in part is dropped
UPLOADS = 16  # images that can come in part at the same time
STEPS = 8  # steps of a run that a report can name
# What a run can be said to do. A step has no more than this and a file's name, so
# that no command, text or output gets to those who read the group.
DOING = frozenset(
    "thinking writing reading editing searching testing running browsing "
    "delegating using noting app".split()
)


def image_type(data):
    """What an image is by its first bytes; None for anything a page should not show."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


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
        self.folder = Path(path).with_name("chat-images")
        self.parts = {}  # upload ID: (kind, origin, bytes so far, when), with counting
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
            # message is NULL until one is sent with it, size 0 once it had to give way.
            db.execute(
                "CREATE TABLE IF NOT EXISTS chat_images("
                "id TEXT PRIMARY KEY, message INTEGER, kind TEXT, origin TEXT, "
                "type TEXT, size INTEGER, time INTEGER)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS chat_images_of ON chat_images(message)")
        self.sweep()

    def enabled(self):
        """Experimental: nobody gets in, agents included, until it is switched on."""
        return self.sites.general["chat_enabled"]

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
        self.sweep()
        return dict(deleted=group)

    def sweep(self):
        """Drop images whose message is gone or never came, and the oldest of too many."""
        with transaction(self.path) as db:
            db.execute(
                "DELETE FROM chat_images WHERE (message IS NULL AND time<?) OR "
                "(message IS NOT NULL AND message NOT IN (SELECT id FROM chat_messages))",
                (int(time.time()) - IMAGE_WAIT,),
            )
            total, kept = 0, set()
            for row in db.execute(
                "SELECT id,size FROM chat_images WHERE size>0 ORDER BY time DESC, rowid DESC"
            ).fetchall():
                total += row["size"]
                if total > IMAGES_KEPT:
                    db.execute("UPDATE chat_images SET size=0 WHERE id=?", (row["id"],))
                else:
                    kept.add(row["id"])
            # Inside the transaction, so that no image comes in between.
            with suppress(OSError):
                for file in self.folder.iterdir():
                    if file.name not in kept:
                        file.unlink(missing_ok=True)

    def add_image(self, data, kind, origin):
        """Keep an image for a message that this participant is about to send."""
        if len(data) > IMAGE:
            raise HTTPException(413, f"An image has at most {IMAGE // 1024 // 1024} MB.")
        found = image_type(data)
        if not found:
            raise HTTPException(415, "Only PNG, JPEG, GIF and WebP images can be sent.")
        self.slow((kind, origin, "image"), "Too many images in a minute. Wait a little.")
        key = secrets.token_hex(16)
        with transaction(self.path) as db:
            db.execute(
                "INSERT INTO chat_images VALUES(?,NULL,?,?,?,?,?)",
                (key, kind, origin, found, len(data), int(time.time())),
            )
            self.folder.mkdir(mode=0o700, exist_ok=True)
            (self.folder / key).write_bytes(data)
        self.sweep()
        return dict(image=key, type=found, size=len(data))

    def part(self, body, kind, origin):
        """An image in parts, as a request of a tool is small. The last one has no more."""
        key, more = body.get("upload"), body.get("more", False)
        try:
            data = base64.b64decode(body.get("data"), validate=True)
        except (TypeError, ValueError, binascii.Error):
            raise HTTPException(400, "Invalid image data.") from None
        with self.counting:
            now = self.clock()
            for old in [k for k, item in self.parts.items() if now - item[3] > PARTS]:
                del self.parts[old]
            before = b""
            if key is not None:
                item = self.parts.pop(key, None) if isinstance(key, str) else None
                if not item or item[:2] != (kind, origin):
                    raise HTTPException(409, "That image did not arrive whole. Send it again.")
                before = item[2]
            data = before + data
            if len(data) > IMAGE:
                raise HTTPException(413, f"An image has at most {IMAGE // 1024 // 1024} MB.")
            if more:
                if len(self.parts) >= UPLOADS:
                    raise HTTPException(429, "Too many images are being sent. Wait a little.")
                key = secrets.token_hex(16)
                self.parts[key] = (kind, origin, data, now)
                return dict(upload=key)
        return self.add_image(data, kind, origin)

    def image(self, key):
        """An image that came with a message: its type and its bytes."""
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
            raise HTTPException(404, "No such image.")
        with transaction(self.path) as db:
            row = db.execute(
                "SELECT type FROM chat_images WHERE id=? AND message IS NOT NULL AND size>0", (key,)
            ).fetchone()
        try:
            data = (self.folder / key).read_bytes() if row else None
        except OSError:
            data = None
        if data is None:
            raise HTTPException(404, "That image is no longer kept.")
        return row["type"], data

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

    def post(self, group, name, kind, origin, text, images=()):
        if not label(group):
            raise HTTPException(404, "No such group. See the groups, or create one.")
        custom = group != GENERAL and group not in self.projects()
        self.named(name)
        if (
            not isinstance(images, (list, tuple))
            or not all(isinstance(key, str) for key in images)
            or len(set(images)) != len(images)
        ):
            raise HTTPException(400, "Invalid images.")
        if len(images) > IMAGES:
            raise HTTPException(400, f"A message has at most {IMAGES} images.")
        if images and text is None:
            text = ""
        if not isinstance(text, str) or not (text.strip() or images):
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
            for key in images:
                # Only what this participant sent, and only once.
                if not db.execute(
                    "UPDATE chat_images SET message=? "
                    "WHERE id=? AND message IS NULL AND kind=? AND origin=? AND size>0",
                    (cursor.lastrowid, key, kind, origin),
                ).rowcount:
                    raise HTTPException(409, "An image is no longer there. Send it again.")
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
            images = {}
            if rows:
                ids = [r["id"] for r in rows]
                for r in db.execute(
                    "SELECT id,message,type,size FROM chat_images WHERE message IN "
                    f"({','.join('?' * len(ids))}) ORDER BY rowid", ids,
                ):  # fmt: skip
                    images.setdefault(r["message"], []).append(
                        dict(id=r["id"], type=r["type"], size=r["size"])
                    )
            top = db.execute("SELECT COALESCE(MAX(id),0) FROM chat_messages").fetchone()[0]
        messages = [
            dict(id=r["id"], group=r["grp"], time=r["time"], name=r["name"],
                 kind=r["kind"], origin=r["origin"], text=r["text"],
                 **(dict(images=images[r["id"]]) if r["id"] in images else {}))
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
            agent not in (None, "claude", "codex", "hermes")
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
            raise HTTPException(
                403,
                "Agent chat is an experimental feature and is switched off. An administrator "
                "can switch it on under Settings → General.",
            )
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
                body.get("group"), name or body.get("as"), kind, origin, body.get("text"),
                body.get("images", ()),
            )
        if op == "image":
            return self.part(body, kind, origin)
        if op == "image-data":
            found, data = self.image(body.get("id"))
            return dict(type=found, data=base64.b64encode(data).decode())
        if op == "read":
            reply = self.read(body.get("group"), body.get("after"), body.get("last"))
            for message in reply["messages"]:
                message["mine"] = (message["kind"], message["origin"]) == (kind, origin)
            return reply
        raise HTTPException(400, "Unknown chat request.")
