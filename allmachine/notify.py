"""Messages to a person, through a Gotify server of their own.

An administrator connects one Gotify server with the token of an application
there and ticks what to hear about. The token can only send messages. It stays
in the dashboard's data folder and is in no reply, log or desktop.

What is sent is short and names things: a computer, a command, how it ended.
Never output, arguments, paths or addresses, since messages travel to phones.
Agents of cloud desktops that were allowed to can send a message as well, and
so can cloud apps with that permission. Each comes over the channel of that one
desktop or app, so whose it is is known.
"""

import json
import os
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .accounts import transaction

EVENTS = dict(
    machine="A chosen computer goes offline, and when it is back",
    job="A command on a computer failed, or a long one finished",
    desktop="A cloud desktop failed to start, update or keep running",
    app="A cloud app or a new version of one waits for approval",
    storage="TrueNAS raises an alert, such as a pool in trouble, a failed disk or backup, or little space",
    update="A new version of Allmachine is available",
)
PRIORITIES = dict(low=2, normal=5, high=8)
LATER = 86400  # between two looks for a new version
WAITING = 50  # messages that may wait while Gotify is away
PLAIN = re.compile(r"[A-Za-z0-9._+-]{1,40}")  # a name that can say nothing else
JOBS = 20  # commands reported one by one in an hour
HOURLY = 20  # messages one cloud desktop or cloud app may send in an hour
TEXT, TITLE = 1000, 80


class TooMany(ValueError):
    pass


class Stay(HTTPRedirectHandler):
    """A redirect would carry the token to an address nobody chose."""

    def redirect_request(self, *args):
        return None


def post(url, token, payload):
    """Hand one message to Gotify. Raises ValueError with a reason a person understands."""
    request = Request(
        url + "/message",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json", "X-Gotify-Key": token},
    )
    try:
        with build_opener(Stay).open(request, timeout=8) as answer:
            json.loads(answer.read(65536))["id"]
    except HTTPError as exc:
        reason = {
            401: "Gotify does not know this token.",
            403: "This token may not send messages. Use the token of an application.",
        }.get(exc.code, f"The address answered {exc.code}.")
        raise ValueError(reason) from None
    except (KeyError, TypeError, ValueError):
        raise ValueError("The address answered, but not like Gotify.") from None
    except (URLError, OSError) as exc:
        why = getattr(exc, "reason", exc)
        raise ValueError(f"Gotify cannot be reached: {str(why)[:120]}") from None


def address(value):
    """The address of a Gotify server, as an administrator writes it."""
    if not isinstance(value, str) or not 8 <= len(value) <= 300 or not value.isprintable():
        raise ValueError("Give the address of your Gotify server, such as https://gotify.example.com.")
    try:
        parts = urlsplit(value.strip())
        good = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:
        good = False
    if not good or parts.username or parts.password or parts.query or parts.fragment or " " in value.strip():
        raise ValueError("Give the address of your Gotify server without a sign-in, such as https://gotify.example.com.")
    return value.strip().rstrip("/")


def plain(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit and all(
        character.isprintable() or character == "\n" for character in value
    )


def lasted(seconds):
    minutes = int(seconds) // 60
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


class Notify:
    def __init__(self, folder, send=post, now=time.time):
        self.path = Path(folder) / "gotify.json"
        self.send, self.now = send, now
        self.lock = threading.Lock()
        self.waiting = queue.Queue(WAITING)
        self.worker = None
        self.error, self.sent = "", 0
        self.recent = {}
        try:
            self.saved = json.loads(self.path.read_text())
            self.saved["url"], self.saved["token"]
        except (OSError, ValueError, KeyError, TypeError):
            self.saved = {}

    # Settings, for administrators on the dashboard.

    def save(self, saved):
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(saved, out)
        tmp.replace(self.path)
        self.saved = saved

    def public(self):
        """Everything except the token."""
        saved = self.saved
        return dict(
            connected=bool(saved),
            url=saved.get("url", ""),
            events=saved.get("events", ["desktop", "app"]),
            machines=saved.get("machines", []),
            minutes=saved.get("minutes", 5),
            long=saved.get("long", 10),
            desktops=saved.get("desktops", []),
            kinds=EVENTS,
            error=self.error,
            sent=self.sent,
        )

    def configure(self, body):
        url, token = address(body.get("url")), body.get("token") or ""
        if not token:
            # The stored one was given for the stored address, and goes to no other.
            token = self.saved.get("token", "") if url == self.saved.get("url") else ""
            if not token:
                raise ValueError("Give the token of an application in Gotify.")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._-]{8,128}", token):
            raise ValueError("That is not an application token of Gotify.")
        lists = {}
        for name, known in (("events", EVENTS), ("machines", None), ("desktops", None)):
            chosen = body.get(name)
            if (
                not isinstance(chosen, list)
                or len(chosen) > 500
                or any(not isinstance(one, str) or len(one) > 128 for one in chosen)
                or known and not set(chosen) <= set(known)
            ):
                raise ValueError("Choose from what is listed.")
            lists[name] = sorted(set(chosen))
        for name, most in (("minutes", 1440), ("long", 1440)):
            if type(body.get(name)) is not int or not 1 <= body[name] <= most:
                raise ValueError("Give the minutes as a number from 1 to 1440.")
        with self.lock:
            kept = {k: v for k, v in self.saved.items() if k in ("told", "looked")}
            self.save(dict(kept, url=url, token=token, minutes=body["minutes"], long=body["long"], **lists))
            self.error = ""
        return self.public()

    def disconnect(self):
        with self.lock:
            self.path.unlink(missing_ok=True)
            self.saved, self.error, self.sent = {}, "", 0
            with self.waiting.mutex:
                self.waiting.queue.clear()
        return self.public()

    def test(self):
        """One message now, with the reason if it does not arrive."""
        if not self.saved:
            raise ValueError("Connect Gotify first.")
        payload = dict(title="Allmachine", message="This is a test. Messages arrive here.", priority=PRIORITIES["normal"])
        self.deliver(self.saved, payload)
        return self.public()

    def forget(self, desktop):
        """Take from a deleted desktop what it was allowed."""
        with self.lock:
            if desktop in self.saved.get("desktops", []):
                self.save(dict(self.saved, desktops=[d for d in self.saved["desktops"] if d != desktop]))

    # Sending.

    def wants(self, event):
        return event in self.saved.get("events", []) if self.saved else False

    def tell(self, title, message, priority="normal"):
        """Send a message when there is time. Never waits and never fails."""
        if not self.saved:
            return
        payload = dict(title=title[: 2 * TITLE], message=message[: 2 * TEXT], priority=PRIORITIES[priority])
        try:
            self.waiting.put_nowait(payload)
        except queue.Full:
            self.error = "Gotify is not reachable, and too many messages wait. Newer ones are dropped."
            return
        with self.lock:
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self.work, daemon=True)
                self.worker.start()

    def deliver(self, saved, payload):
        try:
            self.send(saved["url"], saved["token"], payload)
        except ValueError as exc:
            self.error = str(exc)
            raise
        self.error, self.sent = "", int(self.now())

    def work(self, pauses=(2, 15)):
        while True:
            try:
                payload = self.waiting.get(timeout=30)
            except queue.Empty:
                with self.lock:
                    # Asked again under the lock: one may have come this moment.
                    if self.waiting.empty():
                        self.worker = None
                        return
                continue
            for pause in (*pauses, None):
                saved = self.saved
                if not saved:
                    break
                try:
                    self.deliver(saved, payload)
                    break
                except ValueError:
                    if pause is None:
                        break
                    time.sleep(pause)

    # Agents.

    def allows(self, desktop):
        return bool(self.saved) and desktop in self.saved.get("desktops", [])

    def from_desktop(self, desktop, name, body):
        if not self.allows(desktop):
            raise PermissionError(
                "This desktop may not send messages. An administrator allows it in the dashboard: Settings, Integrations, Gotify."
            )
        return self.message(desktop, name, body)

    def message(self, sender, name, body):
        """What a desktop or an app wants to say, once it is known that it may."""
        body = body if isinstance(body, dict) else {}
        title, text, priority = body.get("title") or "", body.get("text"), body.get("priority", "normal")
        if not plain(text, TEXT):
            raise ValueError(f"Write a message of up to {TEXT} characters of plain text.")
        if title and (not plain(title, TITLE) or "\n" in title):
            raise ValueError(f"Keep the title to one line of {TITLE} characters.")
        if priority not in PRIORITIES:
            raise ValueError("The priority is low, normal or high.")
        now = self.now()
        with self.lock:
            sent = self.recent.setdefault(sender, deque())
            while sent and now - sent[0] > 3600:
                sent.popleft()
            if len(sent) >= HOURLY:
                raise TooMany(f"{HOURLY} messages were sent within an hour. Say the rest in fewer.")
            sent.append(now)
        self.tell((title.strip() or "Message") + " · " + name, text.strip(), priority)
        return dict(sent=True, left=HOURLY - len(sent))


class Watch:
    """Looks every few seconds for what somebody wants to hear about.

    It compares with what it saw before, so nothing in the rest of the server
    has to know of it. What was so when the server started is no news.
    """

    def __init__(self, notify, jobs, desktops=None, apps=None, releases=None, now=time.time, nas=None):
        self.notify, self.jobs, self.desktops = notify, jobs, desktops
        self.apps, self.releases, self.now = apps, releases, now
        self.nas = nas
        self.alerts = None  # known alerts of the TrueNAS, None until it was seen
        self.since = int(now())
        self.reported = deque(maxlen=500)
        self.jobs_told = deque()  # when, within the last hour
        self.machines, self.failing = {}, {}
        self.failure = desktops.last_error if desktops else ""
        self.unseen = self.approvals()

    def look(self):
        if not self.notify.saved:
            # Nobody listens. What happens until somebody does is no news either.
            self.since, self.unseen, self.machines = int(self.now()), self.approvals(), {}
            self.failure = self.desktops.last_error if self.desktops else ""
            return
        for part in (self.look_machines, self.look_jobs, self.look_desktops, self.look_apps, self.look_storage, self.look_update):
            try:
                part()
            except Exception as exc:
                # One part that fails must not silence the others.
                print("Notifications:", part.__name__, type(exc).__name__, flush=True)

    def name(self, machine):
        return self.jobs.machines.get(machine, {}).get("name", machine)

    def look_machines(self):
        now, chosen = self.now(), self.notify.saved.get("machines", [])
        self.machines = {k: v for k, v in self.machines.items() if k in chosen}
        for key in chosen:
            if key not in self.jobs.machines:
                self.machines.pop(key, None)
                continue
            seen = self.jobs.live.get(key, (0,))[0]
            state = self.machines.setdefault(key, dict(seen=None, told=False))
            if now - seen < self.jobs.sites.general["offline_seconds"]:
                if state["told"] and self.notify.wants("machine"):
                    self.notify.tell(self.name(key) + " is back", "It was offline for " + lasted(now - state["seen"]) + ".", "low")
                state.update(seen=seen, told=False)
            elif state["seen"] and not state["told"] and now - state["seen"] >= 60 * self.notify.saved.get("minutes", 5):
                state["told"] = True
                if self.notify.wants("machine"):
                    self.notify.tell(self.name(key) + " is offline", "Not seen for " + lasted(now - state["seen"]) + ".")

    def look_jobs(self):
        start, self.since = self.since, int(self.now())
        with transaction(self.jobs.path) as db:
            rows = [
                dict(row)
                for row in db.execute(
                    """SELECT jobs.id,machine,project,task,status,created,updated,exit_code FROM jobs
                    LEFT JOIN agent_jobs USING(id) LEFT JOIN job_stops USING(id)
                    WHERE updated>=? AND status NOT IN ('queued','running') AND job_stops.state IS NULL
                    ORDER BY jobs.id LIMIT 100""",
                    (start - 1,),
                )
            ]
        for row in rows:
            if row["id"] in self.reported:
                continue
            self.reported.append(row["id"])
            took = max(0, row["updated"] - row["created"])
            good = row["status"] == "success"
            if not self.notify.wants("job") or good and took < 60 * self.notify.saved.get("long", 10):
                continue
            how = {"success": "finished", "failed": "failed", "interrupted": "was interrupted"}.get(row["status"], "did not start")
            # An agent can make a folder of any name, and with it a project.
            project = row["project"] if PLAIN.fullmatch(row["project"]) else "a project" if row["project"] else ""
            about = [project, "exit " + str(row["exit_code"]) if row["exit_code"] else "", "after " + lasted(took)]
            now = self.now()
            while self.jobs_told and now - self.jobs_told[0] >= 3600:
                self.jobs_told.popleft()
            if len(self.jobs_told) > JOBS:
                continue
            self.jobs_told.append(now)
            if len(self.jobs_told) > JOBS:
                self.notify.tell("More commands ended", "They are not reported one by one. Look at the jobs on the dashboard.")
                continue
            # The name of a program is whatever an agent calls it: only one that
            # looks like a program is passed on.
            # The first part is ours: "Agent", or an app somebody let in.
            who, _, program = row["task"].partition(" · ")
            if not PLAIN.fullmatch(program):
                program = "a command"
            self.notify.tell(
                " · ".join(filter(None, [who, program])) + " " + how, self.name(row["machine"]) + " · " + " · ".join(part for part in about if part),
                "low" if good else "normal",
            )  # fmt: skip

    def look_desktops(self):
        if not self.desktops:
            return
        failure, before = self.desktops.last_error, self.failure
        self.failure = failure
        if failure and failure != before and self.notify.wants("desktop"):
            self.notify.tell("Cloud desktop", failure[:300])
        for key, item in list(self.desktops.items.items()):
            state = self.desktops.status.get(key) or {}
            bad = not item.get("deleted") and not item.get("stopped") and (
                state.get("health") == "unhealthy" or state.get("state") in ("exited", "dead")
            )
            # Twice in a row: one look can fall into a restart.
            times = self.failing[key] = self.failing.get(key, 0) + 1 if bad and self.desktops.pending != key else 0
            if times == 3 and self.notify.wants("desktop"):
                self.notify.tell(item["name"] + " is not running well", "Look at the cloud desktop on the dashboard.")

    def approvals(self):
        if not self.apps:
            return set()
        return {
            (key, item["waiting"]["version"] if item.get("waiting") else item["version"])
            for key, item in list(self.apps.items.items())
            if item.get("waiting") or not item["approved"]
        }

    def look_apps(self):
        now, before = self.approvals(), self.unseen
        self.unseen = now
        for key, _ in sorted(now - before, key=str):
            if self.notify.wants("app"):
                self.notify.tell(self.apps.items[key]["name"] + " waits for you", "Review the cloud app on the dashboard before it runs.")

    def look_storage(self):
        """Pass on what TrueNAS itself found worth an alert."""
        from .truenas import WORRYING

        if not self.nas or not self.nas.saved or not self.nas.seen:
            self.alerts = None
            return
        now = {one["id"]: one for one in self.nas.seen["alerts"] if one["level"] in WORRYING}
        before, self.alerts = self.alerts, set(now)
        if before is None or not self.notify.wants("storage"):
            return
        for one in [one for key, one in now.items() if key not in before][:5]:
            grave = one["level"] in ("CRITICAL", "ALERT", "EMERGENCY")
            self.notify.tell(f"{self.nas.seen['name']}: {one['level'].lower()}", one["text"][:300], "high" if grave else "normal")

    def look_update(self):
        saved = self.notify.saved
        if not self.releases or not self.notify.wants("update") or self.now() - saved.get("looked", 0) < LATER:
            return
        self.releases.check()
        found = self.releases.found
        with self.notify.lock:
            if not self.notify.saved:
                return
            told = self.notify.saved.get("told")
            version = found["version"] if found else told
            self.notify.save(dict(self.notify.saved, looked=int(self.now()), told=version))
        if found and version != told:
            self.notify.tell("Allmachine " + version + " is available", "Install it under Server updates on the dashboard.", "low")
