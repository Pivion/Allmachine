"""TrueNAS: health and space of the storage, snapshots, and changes for those who may.

An administrator connects one TrueNAS with the key of an account there. The
key stays in the dashboard's data folder and is in no reply, log or desktop.
It is only sent over TLS, to a certificate that this system trusts or that the
administrator confirmed: TrueNAS revokes a key that arrives in the open.

A cloud desktop has a level. READ sees what this module picks out of the
answers, never the answers themselves, since those hold the passwords of
backup targets. SNAPSHOT also takes snapshots, and deletes those it took.
MANAGE calls any method except those that lead to accounts, keys and commands
on that computer, and says the name of what it destroys. Cloud apps can be
allowed to read, and to take snapshots of one dataset.
"""

import html
import json
import os
import re
import socket
import ssl
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .common import printable
from .proxmox import fingerprint_of

LEVELS = ("read", "snapshot", "manage")
FRESH = 300  # seconds until the overview is asked for again
IDLE = 600  # seconds an unused connection is kept
PACE = 20  # changes one desktop or app may make in a minute
OWN = 50  # snapshots one desktop or app may have at a time
ANSWER = 32 * 1024 * 1024
REPLY = 3_500_000  # characters one answer to a desktop may have
DATASET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.: -]*(/[A-Za-z0-9][A-Za-z0-9_.: -]*)*")
METHOD = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
# Accounts and keys, passwords for other systems, and ways to run a command.
CLOSED = (
    "auth", "api_key", "user", "group", "privilege", "keychaincredential", "certificate", "kerberos", "directoryservices",
    "cloudsync.credentials", "cronjob", "initshutdownscript", "config", "core", "ssh", "truecommand", "tn_connect",
    "webui.crypto", "filesystem.put", "filesystem.get", "filesystem.file_receive", "system.advanced.sed_global_password",
    "ups.update", "pool.dataset.export_key", "pool.dataset.export_keys", "pool.dataset.export_keys_for_replication",
)  # fmt: skip
# Of what is closed, the one that tells how long operations are doing.
OPEN = ("core.get_jobs",)
# What cannot be taken back, or stops everything: the name has to be repeated.
FINAL = re.compile(
    r".*\.(delete|destroy\w*|rollback|export|wipe|remove|detach|replace|offline|lock|shutdown|reboot|reset|restore|"
    r"rename|promote|purge|abort|delete_\w+|setperm|setacl|chown)|pool\.(create|import_pool|upgrade|dataset\.change_key)|"
    r"update\.(run|file|manual|download|update)|boot\.(attach|environment\.activate)"
)
SECRET = re.compile(
    r"(.*_)?(pass|passphrase|pw)|.*(secret|password|passphrase|passwd|pwd|bindpw|private_?key|privkey|api_?key|auth_?key|"
    r"service_?key|routing_?key|application_?key|consumer_?key|access_?key|token|credential|encryption_key|dhchap|"
    r"community|webhook).*|(.*_)?key",
    re.I,
)
# What a filter compares with, by TrueNAS's own names for it. C is for either case.
COMPARES = {c + one for c in ("", "C") for one in ("=", "!=", ">", ">=", "<", "<=", "~", "in", "nin", "rin", "rnin", "^", "!^", "$", "!$")}
WORRYING = ("WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY")


class Refused(Exception):
    """Not allowed, with a reason a person understands."""


class TooMany(ValueError):
    pass


def address(value):
    """An https address of a TrueNAS, with its port. Returns (host, port)."""
    parts = urlsplit(value.strip() if isinstance(value, str) else "")
    try:
        port = 443 if parts.port is None else parts.port
    except ValueError:
        port = 0
    if (
        parts.scheme != "https"
        or not parts.hostname
        or not port
        or parts.path not in ("", "/", "/ui", "/ui/")
        or parts.query
        or parts.fragment
        or parts.username is not None
        or not re.fullmatch(r"[A-Za-z0-9.:\[\]-]{1,253}", parts.netloc)
    ):
        raise ValueError("Enter the TrueNAS address as https://truenas.example.lan. Without HTTPS it revokes the key.")
    return parts.hostname, port


def origin(value):
    host, port = address(value)
    return "https://" + (f"[{host}]" if ":" in host else host) + ("" if port == 443 else f":{port}")


def tls(host, port, fingerprint=""):
    """A TLS connection to the one certificate that is accepted."""
    context = ssl.create_default_context()
    if fingerprint:
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    raw = socket.create_connection((host, port), 10)
    try:
        sock = context.wrap_socket(raw, server_hostname=host)
    except (OSError, ValueError):
        raw.close()
        raise
    if fingerprint and fingerprint_of(sock.getpeercert(True)) != fingerprint:
        sock.close()
        raise ValueError("The TrueNAS shows another certificate than the one you confirmed. Look why, then connect it again.")
    return sock


def presented(host, port):
    """Nothing if this system trusts the certificate, else its fingerprint."""
    try:
        tls(host, port).close()
        return ""
    except ssl.SSLCertVerificationError:
        context = ssl.create_default_context()
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        with socket.create_connection((host, port), 10) as raw, context.wrap_socket(raw, server_hostname=host) as sock:
            return fingerprint_of(sock.getpeercert(True))


class Failed(ValueError):
    """A method that TrueNAS refused, with its reason."""


class Running:
    """A method that has not answered yet: long operations do so when they are done."""


class Line:
    """A signed-in connection, kept open for a while.

    TrueNAS refuses who signs in more than about twenty times a minute, so
    not every request does.
    """

    def __init__(self, saved):
        from .wire import dial

        host, port = address(saved["url"])
        sock = tls(host, port, saved["fingerprint"])
        name = f"[{host}]" if ":" in host else host
        # Over the socket that is encrypted already, whose certificate was checked.
        self.ws = dial(f"ws://{name}:{port}/api/current", sock=sock, max_size=ANSWER)
        self.number = 0
        try:
            login = dict(mechanism="API_KEY_PLAIN", username=saved["user"], api_key=saved["key"])
            entered = self.call("auth.login_ex", [login], 15)
            if isinstance(entered, (Failed, Running)):
                raise ValueError(f"TrueNAS did not let this server sign in now: {entered or 'no answer'}. Try again in a minute.")
            if not isinstance(entered, dict) or entered.get("response_type") != "SUCCESS":
                raise ValueError("TrueNAS does not accept this user name and key.")
        except BaseException:
            self.ws.close()
            raise

    def alive(self):
        from websockets.protocol import State

        return self.ws.protocol.state is State.OPEN

    def call(self, method, params, wait=60):
        self.number += 1
        number = self.number
        self.ws.send(json.dumps(dict(jsonrpc="2.0", id=number, method=method, params=params)))
        until = time.monotonic() + wait
        while (left := until - time.monotonic()) > 0:
            try:
                answer = json.loads(self.ws.recv(timeout=left))
            except TimeoutError:
                break
            # Also passed over: the late answer to one that was not waited for.
            if isinstance(answer, dict) and answer.get("id") == number:
                if "error" not in answer:
                    return answer.get("result")
                error = answer["error"] if isinstance(answer["error"], dict) else {}
                data = error.get("data") if isinstance(error.get("data"), dict) else {}
                return Failed(str(data.get("reason") or error.get("message") or "It gave no reason.")[:600])
        return Running()


class Lines:
    """Asks over the open connection, or over one more while that is busy."""

    def __init__(self, line=Line, now=time.monotonic):
        self.line, self.now = line, now
        self.lock = threading.Lock()
        self.open, self.whose, self.used = None, None, 0

    def __call__(self, saved, calls):
        """calls is [(method, params)]. Returns a result, a Failed or a Running for each."""
        from websockets.exceptions import WebSocketException

        whose = tuple(saved[name] for name in ("url", "user", "key", "fingerprint"))
        mine = self.lock.acquire(blocking=False)
        line = None
        try:
            if mine and self.open and (self.whose != whose or self.now() - self.used > IDLE or not self.open.alive()):
                self.drop()
            line = self.open if mine and self.open else self.line(saved)
            if mine:
                self.open, self.whose = line, whose
            result = [line.call(*one) for one in calls]
            self.used = self.now()
            return result
        except (OSError, WebSocketException, json.JSONDecodeError) as exc:
            if mine:
                self.drop()
            raise ValueError(f"TrueNAS cannot be reached: {str(exc)[:120] or 'no answer in time'}") from None
        finally:
            if mine:
                self.lock.release()
            elif line:
                line.ws.close()

    def drop(self):
        old, self.open = self.open, None
        if old:
            old.ws.close()

    def close(self):
        """End the connection when the settings change or the key is forgotten."""
        with self.lock:
            self.drop()


def plain(text):
    """An alert as one line of text: TrueNAS writes them with markup."""
    return printable(" ".join(html.unescape(re.sub(r"<[^>]*>", " ", str(text or ""))).split()))[:500]


def parsed(value):
    """ZFS properties come as objects with the number under parsed."""
    value = value.get("parsed") if isinstance(value, dict) else value
    return value if isinstance(value, (int, float, str)) else None


def when(value):
    """Seconds since 1970, from the way TrueNAS writes a moment."""
    value = value.get("$date") if isinstance(value, dict) else value
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value).timestamp())
        except ValueError:
            return None
    return int(value / 1000) if isinstance(value, (int, float)) else None


def secret(name):
    """Whether a field is named like a password or key: DB_PASS, api-key and dbPass alike."""
    return bool(SECRET.fullmatch(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).replace("-", "_")))


def hidden(value, name="", more=()):
    """An answer without the passwords and keys in it, told by the names of its fields."""
    if name and (name in more or secret(name)) and value not in (None, "", False, True):
        return "(hidden)"
    if isinstance(value, dict):
        # Settings of an app come as pairs: {"name": "DB_PASSWORD", "value": ...}.
        named = next((value[k] for k in ("name", "key", "variable") if isinstance(value.get(k), str)), "")
        pair = ("value",) if "value" in value and secret(named) else ()
        return {key: hidden(one, str(key), (*more, *pair)) for key, one in value.items()}
    if isinstance(value, str):
        match = re.match(r"([A-Za-z_][A-Za-z0-9_-]*)=.", value)
        if match and secret(match[1]):
            return match[1] + "=(hidden)"
        # In a command line, and in an address: postgres://name:password@host
        value = re.sub(
            r"(?<!\S)(--?)([A-Za-z][A-Za-z0-9_-]*)=\S+", lambda m: f"{m[1]}{m[2]}=(hidden)" if secret(m[2]) else m[0], value
        )
        return re.sub(r"(\w://[^/\s:@]*:)[^/\s]+@", r"\1(hidden)@", value)
    if isinstance(value, list):
        return [hidden(one, "", more) for one in value]
    return value


def plainly(value, more=(), compared=()):
    """Refuse a question that gives a secret another name or compares with one.

    hidden() goes by names, so a field has to come back under its own, and
    nothing may lead past its name: no place in a list, and no list or object
    compared as a whole. more: other fields that are secret here. compared:
    those that can be read, blanked, but not compared with.
    """
    def field(path, also=()):
        if not isinstance(path, str):
            raise ValueError("Name fields as they are: a field cannot be given another name.")
        path = re.sub(r"^(-|nulls_first:|nulls_last:)*", "", path)
        if any(part == "*" or part.isdigit() or part in (*more, *also) or secret(part) for part in path.split(".")):
            raise Refused("Passwords and keys that TrueNAS stores cannot be asked for from a desktop.")

    if isinstance(value, dict):
        for name, one in value.items():
            if name in ("select", "order_by", "group_by") and isinstance(one, list):
                for path in one:
                    field(path, () if name == "select" else compared)
            else:
                plainly(one, more, compared)
    elif isinstance(value, list):
        if len(value) == 3 and isinstance(value[0], str) and isinstance(value[1], str) and value[1] in COMPARES:
            field(value[0], compared)
            whole = isinstance(value[2], dict) or isinstance(value[2], list) and value[1].lstrip("C") not in ("in", "nin")
            if whole or isinstance(value[2], list) and any(isinstance(one, (dict, list)) for one in value[2]):
                raise Refused("Compare a field with a single value. A list or an object can hold a password.")
        for one in value:
            plainly(one, more, compared)


def rows(value):
    return [one for one in value if isinstance(one, dict)] if isinstance(value, list) else []


OVERVIEW = [
    ("system.info", []),
    ("pool.query", []),
    ("pool.dataset.query", [[], {"extra": {"flat": True, "properties": ["used", "available", "mountpoint"]}}]),
    ("alert.list", []),
    ("disk.query", [[], {"extra": {"pools": True}}]),
    ("disk.temperatures", []),
    ("replication.query", []),
    ("cloudsync.query", []),
    ("cloud_backup.query", []),
    ("rsynctask.query", []),
    ("pool.snapshottask.query", []),
]
TASKS = dict(
    zip(("replication.query", "cloudsync.query", "cloud_backup.query", "rsynctask.query", "pool.snapshottask.query"),
        ("replication", "cloud sync", "cloud backup", "rsync", "snapshots"), strict=True)
)  # fmt: skip


def overview(answers):
    """What is worth knowing, picked from the answers to OVERVIEW field by field."""
    got = {method: answer for (method, _), answer in zip(OVERVIEW, answers, strict=True)}
    missing = [method.removesuffix(".query") for method, answer in got.items() if isinstance(answer, (Failed, Running))]
    info = got["system.info"] if isinstance(got["system.info"], dict) else {}
    datasets = [
        dict(
            name=str(one.get("name")), kind=str(one.get("type", "")).lower(), folder=one.get("mountpoint"),
            used=parsed(one.get("used")), free=parsed(one.get("available")), locked=bool(one.get("locked")),
        )
        for one in rows(got["pool.dataset.query"])
    ]  # fmt: skip
    roots = {one["name"]: one for one in datasets}
    pools = []
    for one in rows(got["pool.query"]):
        scan = one.get("scan") if isinstance(one.get("scan"), dict) else {}
        root = roots.get(one.get("name"), {})
        pools.append(
            dict(
                name=str(one.get("name")), status=str(one.get("status")), healthy=bool(one.get("healthy")),
                detail=plain(one.get("status_detail")), used=root.get("used"), free=root.get("free"),
                checked=when(scan.get("end_time")), check=scan.get("function") and str(scan.get("state")),
                errors=scan.get("errors") if isinstance(scan.get("errors"), int) else None,
            )
        )  # fmt: skip
    heat = got["disk.temperatures"] if isinstance(got["disk.temperatures"], dict) else {}
    tasks = []
    for method, kind in TASKS.items():
        for one in rows(got[method]):
            job = one.get("job") if isinstance(one.get("job"), dict) else {}
            state = one.get("state") if isinstance(one.get("state"), dict) else {}
            tasks.append(
                dict(
                    kind=kind, name=str(one.get("name") or one.get("description") or one.get("desc") or one.get("dataset") or one.get("path") or ""),
                    enabled=bool(one.get("enabled", True)), state=str(job.get("state") or state.get("state") or "").lower(),
                    ended=when(job.get("time_finished")) or when(state.get("datetime")),
                    error=plain(job.get("error") or state.get("error") or ""),
                )
            )  # fmt: skip
    return dict(
        name=str(info.get("hostname") or "TrueNAS"),
        version=str(info.get("version") or ""),
        pools=pools,
        datasets=datasets,
        disks=[
            dict(
                name=str(one.get("name")), model=str(one.get("model") or ""), size=one.get("size"),
                kind=str(one.get("type") or ""), pool=one.get("pool"), temperature=heat.get(one.get("name")),
            )
            for one in rows(got["disk.query"])
        ],
        alerts=[
            dict(id=str(one.get("uuid")), level=str(one.get("level")), text=plain(one.get("formatted") or one.get("text")), time=when(one.get("datetime")))
            for one in rows(got["alert.list"])
            if not one.get("dismissed")
        ],
        tasks=tasks,
        missing=missing,
    )  # fmt: skip


# Methods that change nothing, as far as their name says. They have a wider limit.
LOOKS = re.compile(r".*\.(query|get_\w+|config|info|version\w*|status|state|stat\w*|list\w*|details|processes|attachments|\w*choices)")


def closed(method):
    return any(method == one or method.startswith(one + ".") for one in CLOSED)


class TrueNAS:
    def __init__(self, folder, ask=None, presented=presented, now=time.time):
        self.path = Path(folder) / "truenas.json"
        self.ask, self.presented, self.now = ask or Lines(), presented, now
        self.lock = threading.Lock()
        self.asking = threading.Lock()
        self.error, self.seen, self.looked = "", None, 0
        self.recent = {}
        try:
            self.saved = json.loads(self.path.read_text())
            for name in ("url", "user", "key", "fingerprint", "desktops", "taken"):
                self.saved[name]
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
        """Everything except the key."""
        saved, seen = self.saved, self.seen or {}
        return dict(
            connected=bool(saved),
            url=saved.get("url", ""),
            user=saved.get("user", ""),
            fingerprint=saved.get("fingerprint", ""),
            desktops=saved.get("desktops", {}),
            name=seen.get("name", ""),
            version=seen.get("version", ""),
            missing=seen.get("missing", []),
            error=self.error,
        )

    def card(self):
        """The storage in a few numbers, for the home page. None until it was seen."""
        if not self.saved or not self.seen:
            return None
        return dict(
            name=self.seen["name"],
            pools=[{k: one[k] for k in ("name", "status", "healthy", "used", "free")} for one in self.seen["pools"]],
            alerts=[one["text"] for one in self.seen["alerts"] if one["level"] in WORRYING][:5],
            age=int(self.now() - self.looked),
            error=self.error,
        )

    def probe(self, body):
        """Look at the certificate before anything is sent."""
        host, port = address(body.get("url"))
        try:
            found = self.presented(host, port)
        except OSError as exc:
            raise ValueError("The TrueNAS could not be reached.") from exc
        return dict(trusted=not found, fingerprint=found)

    def raises(self, body):
        """Whether a change lets somebody do more, which takes the password."""
        if not self.saved or body.get("key") or any(body.get(k) != self.saved[k] for k in ("url", "user", "fingerprint")):
            return True
        after = body.get("desktops")
        if not isinstance(after, dict):
            return False
        before = self.saved["desktops"]
        return any(
            one not in before or level in LEVELS and LEVELS.index(level) > LEVELS.index(before[one])
            for one, level in after.items()
        )

    @staticmethod
    def levels(value, known):
        if not isinstance(value, dict) or not all(one in known and level in LEVELS for one, level in value.items()):
            raise ValueError("Choose from what is listed.")
        return dict(value)

    def configure(self, body, desktops=(), sure=True):
        """Save the settings. sure: a person confirmed that somebody may do more."""
        url, user, key = origin(body.get("url")), body.get("user"), body.get("key") or ""
        fingerprint = body.get("fingerprint") or ""
        if fingerprint and (not isinstance(fingerprint, str) or not re.fullmatch(r"([0-9A-F]{2}:){31}[0-9A-F]{2}", fingerprint)):
            raise ValueError("Invalid certificate fingerprint.")
        if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.$@\\-]{0,63}", user):
            raise ValueError("Give the user name the key belongs to.")
        if not key:
            # The stored one was given for this address and this user, and goes to no other.
            same = self.saved and (url, user) == (self.saved["url"], self.saved["user"])
            key = self.saved["key"] if same else ""
            if not key:
                raise ValueError("Give an API key of TrueNAS.")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._-]{16,512}", key):
            raise ValueError("That is not an API key of TrueNAS.")
        chosen = self.levels(body.get("desktops", self.saved.get("desktops", {})), desktops)
        saved = dict(url=url, user=user, key=key, fingerprint=fingerprint, desktops=chosen)
        # Tried before it is kept, so that a wrong key is never stored.
        seen = overview(self.ask(saved, OVERVIEW))
        with self.lock:
            if not sure and self.raises(body):
                # While it was asked, somebody took back what this would give again.
                raise PermissionError()
            if "desktops" not in body:
                saved["desktops"] = self.saved.get("desktops", {})
            saved["taken"] = self.saved.get("taken", {}) if url == self.saved.get("url") else {}
            self.save(saved)
            self.seen, self.looked, self.error = seen, self.now(), ""
        return self.public()

    def disconnect(self):
        with self.lock:
            self.path.unlink(missing_ok=True)
            self.saved, self.seen, self.error = {}, None, ""
        if isinstance(self.ask, Lines):
            self.ask.close()
        return self.public()

    def forget(self, desktop):
        """Take from a deleted desktop what it was allowed."""
        self.choose(desktop, "none", ())

    def choose(self, desktop, level, desktops):
        with self.lock:
            if not self.saved:
                return dict(chosen={})
            chosen = {k: v for k, v in self.saved["desktops"].items() if k != desktop}
            if level != "none":
                chosen = self.levels(dict(chosen, **{str(desktop): level}), {*desktops, *chosen})
            if chosen != self.saved["desktops"]:
                self.save(dict(self.saved, desktops=chosen))
        return dict(chosen=chosen)

    # Use

    def call(self, calls):
        saved = self.saved
        if not saved:
            raise Refused("TrueNAS is not connected.")
        try:
            result = self.ask(saved, calls)
        except ValueError as exc:
            self.error = str(exc)
            raise
        self.error = ""
        return result

    def one(self, method, *params):
        result = self.call([(method, list(params))])[0]
        if isinstance(result, Failed):
            raise ValueError("TrueNAS did not accept this. " + str(result))
        return result

    def finished(self, method, *params):
        result = self.one(method, *params)
        if isinstance(result, Running):
            raise ValueError("TrueNAS has not answered in time. Look whether it was done before you repeat it.")
        return result

    def look(self, fresh=False):
        """The overview, asked for again when it is old. One question at a time."""
        with self.asking:
            if fresh or not self.seen or self.now() - self.looked >= FRESH:
                # Counted from the attempt, so that one that is away is not asked without pause.
                self.looked = self.now()
                self.seen = overview(self.call(OVERVIEW))
            return self.seen

    def refresh(self):
        """Keep the overview fresh for the home page and for alerts. Never fails."""
        if self.saved and self.now() - self.looked >= FRESH:
            try:
                self.look()
            except (ValueError, Refused):
                pass  # The reason is in self.error, for the page.

    def allows(self, desktop):
        return self.saved.get("desktops", {}).get(desktop) if self.saved else None

    def pace(self, sender, limit=PACE, what="changes were made"):
        with self.lock:
            now, done = self.now(), self.recent.setdefault(sender, deque())
            while done and now - done[0] > 60:
                done.popleft()
            if len(done) >= limit:
                raise TooMany(f"{limit} {what} within a minute. Wait a little.")
            done.append(now)

    def snapshots(self, dataset=""):
        """Snapshots, newest first, and which of them were taken from here."""
        if dataset and (not isinstance(dataset, str) or not DATASET.fullmatch(dataset)):
            raise ValueError("Give a dataset such as tank/projects.")
        filters = [["dataset", "=", dataset]] if dataset else []
        found = self.finished("pool.snapshot.query", filters)
        taken = self.saved.get("taken", {})
        result = []
        for one in rows(found):
            values = one.get("properties") if isinstance(one.get("properties"), dict) else {}
            made = values.get("creation") if isinstance(values.get("creation"), dict) else {}
            raw = made.get("rawvalue")
            result.append(
                dict(
                    id=str(one.get("id")), dataset=str(one.get("dataset")), name=str(one.get("snapshot_name")),
                    time=int(raw) if str(raw).isdigit() else when(made.get("parsed")), used=parsed(values.get("used")),
                    by=taken.get(str(one.get("id"))),
                )
            )  # fmt: skip
        return sorted(result, key=lambda one: one["time"] or 0, reverse=True)

    def take(self, sender, dataset, name=""):
        """Take one snapshot and remember whose it is."""
        if not isinstance(dataset, str) or not DATASET.fullmatch(dataset):
            raise ValueError("Give a dataset such as tank/projects.")
        if name and (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", name)):
            raise ValueError("A name has letters, digits, dots, hyphens and underscores.")
        if sum(whose == sender for whose in self.saved.get("taken", {}).values()) >= OWN:
            # Some may be gone already: TrueNAS or a person can delete them too.
            there = {one["id"] for one in self.snapshots()}
            with self.lock:
                self.save(dict(self.saved, taken={k: v for k, v in self.saved["taken"].items() if k in there}))
            if sum(whose == sender for whose in self.saved["taken"].values()) >= OWN:
                raise ValueError(f"{OWN} snapshots from here exist. Delete some that are no longer needed first.")
        self.pace(sender)
        name = "allmachine-" + (name or time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now())))
        self.finished("pool.snapshot.create", dict(dataset=dataset, name=name))
        made = f"{dataset}@{name}"
        with self.lock:
            if self.saved:
                self.save(dict(self.saved, taken=dict(self.saved["taken"], **{made: sender})))
        return dict(id=made)

    def drop(self, sender, snapshot):
        """Delete a snapshot, but only one the same desktop took."""
        if self.saved.get("taken", {}).get(snapshot if isinstance(snapshot, str) else None) != sender:
            raise Refused("Only snapshots this desktop took itself can be deleted at its level.")
        self.pace(sender)
        self.finished("pool.snapshot.delete", snapshot, {})
        with self.lock:
            self.save(dict(self.saved, taken={k: v for k, v in self.saved["taken"].items() if k != snapshot}))
        return dict(deleted=snapshot)

    def manage(self, sender, method, params, confirm):
        """Any method, except those that lead to accounts, keys and commands."""
        if not isinstance(method, str) or not METHOD.fullmatch(method):
            raise ValueError("Give a method such as pool.dataset.create.")
        if not isinstance(params, list) or len(json.dumps(params)) > 262144:
            raise ValueError("Give the parameters as a JSON list.")
        if closed(method) and method not in OPEN:
            raise Refused("Accounts, keys, stored passwords and commands of TrueNAS cannot be reached from a desktop.")
        if FINAL.fullmatch(method):
            named = params[0] if params else method
            if isinstance(named, dict):
                named = named.get("name") or named.get("path")
            if type(named) not in (str, int):
                named = method
            if confirm != str(named):
                raise ValueError(f"This cannot be taken back. Ask the user, then repeat it with --confirm {named}")
        if LOOKS.fullmatch(method):
            self.pace(sender + " looking", 6 * PACE, "questions were asked")
        else:
            self.pace(sender)
        # The address of a chat's webhook is all that is needed to write there.
        more = ("url",) if method.startswith("alertservice.") else ()
        if LOOKS.fullmatch(method):
            # An app's own settings have passwords inside addresses and commands.
            plainly(params, more, ("config",) if method.startswith("app.") else ())
        result = self.one(method, *params)
        if isinstance(result, Running):
            return dict(result=None, running=True)
        return dict(result=hidden(result, more=more))

    # Cloud apps

    def for_app(self, app, item):
        """What a permission of an app gives: the overview, or one snapshot."""
        if item["use"] == "nas.read":
            seen = self.look()
            return {name: seen[name] for name in ("name", "pools", "datasets", "alerts", "tasks")}
        return self.take("app " + app, item["dataset"])

    def from_desktop(self, desktop, body):
        result = self.answer(desktop, body)
        if len(json.dumps(result)) > REPLY:
            raise ValueError("The answer is too long. Ask for less, with filters.")
        return result

    def answer(self, desktop, body):
        level = self.allows(desktop)
        if not level:
            raise Refused(
                "This desktop may not use TrueNAS. An administrator allows it in the dashboard: Settings, Integrations, TrueNAS."
            )
        body = body if isinstance(body, dict) else {}
        op, sender = body.get("op"), "desktop " + desktop
        if op == "status":
            return self.look(body.get("fresh") is True)
        if op == "snapshots":
            return dict(snapshots=[dict(one, mine=one.pop("by") == sender) for one in self.snapshots(body.get("dataset") or "")])
        if op in ("take", "drop"):
            if level == "read":
                raise Refused("This desktop may look at TrueNAS, not take snapshots.")
            return self.take(sender, body.get("dataset"), body.get("name")) if op == "take" else self.drop(sender, body.get("id"))
        if op == "call":
            if level != "manage":
                raise Refused("This desktop may not change TrueNAS.")
            return self.manage(sender, body.get("method"), body.get("params", []), body.get("confirm"))
        raise ValueError("Choose status, snapshots, take, drop or call.")
