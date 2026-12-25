"""What a cloud app can have Allmachine do for it, once a person allowed it.

apps.py decides whether an app may use something and calls in here with the
permission it found. Each function here is held to the target that permission
names: one project, one machine, one desktop or one host. An
app is code nobody has reviewed, so everything it sends is checked again.
"""

import base64
import binascii
import http.client
import ipaddress
import os
import re
import socket
import ssl
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException

from .accounts import transaction
from .agent import permitted
from .homeassistant import Refused as HomeRefused
from .homeassistant import TooMany as HomeBusy
from .notify import TooMany
from .registry import key_hash
from .share_fs import DIRECTORY, LIMIT, Folder

PIECE = 1024 * 1024  # bytes of a file, an image or a web answer in one reply
ENTRIES = 5000  # names of one folder in one reply
KEEP = 100  # lines kept of what one app read, and as many of what it did
DEADLINE = 25  # seconds a web request may take in all
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
# Set here, or able to change where one request ends and the next begins.
OWN_HEADERS = frozenset(
    "host connection content-length transfer-encoding te trailer upgrade expect "
    "keep-alive proxy-authorization proxy-connection".split()
)


class Refused(Exception):
    """An answer other than success that an app can act on."""

    def __init__(self, status, **data):
        super().__init__(data.get("detail", ""))
        self.status, self.data = status, data


def content(raw):
    """Bytes in a JSON reply: as text where that is what they are."""
    try:
        text = raw.decode("utf-8")
        if not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
            return dict(text=text)
    except UnicodeDecodeError:
        pass
    return dict(data=base64.b64encode(raw).decode())


def given(body, *, optional=False):
    """The bytes an app sent, as text or as data in base64."""
    text, data = body.get("text"), body.get("data")
    if text is None and data is None and optional:
        return None
    if (text is None) == (data is None) or not isinstance(data if text is None else text, str):
        raise ValueError("Send either text, or data in base64.")
    try:
        return base64.b64decode(data, validate=True) if text is None else text.encode()
    except (binascii.Error, ValueError):
        raise ValueError("That is not valid base64 or text.") from None


# Files


def good(result):
    """A result of share_fs.py, which answers with a number where it refused."""
    if isinstance(result, int) and result:
        raise ValueError(
            "There is no such file or folder." if result == 2 else "That file or folder cannot be used that way."
        )
    return result


def place(value):
    if not isinstance(value, str):
        raise ValueError("Send a path inside the project.")
    return value


def position(value):
    if type(value) is not int or not 0 <= value < 2**62:
        raise ValueError("offset is a number of bytes.")
    return value


def read_files(folder, body):
    op, path = body.get("op"), place(body.get("path", ""))
    if op == "list":
        found = good(folder.list_folder(path))
        entries = [
            dict(
                name=item.filename, type="folder" if stat.S_ISDIR(item.st_mode) else "file",
                size=item.st_size, modified=int(item.st_mtime),
            )
            for item in sorted(found, key=lambda item: item.filename)[:ENTRIES]
        ]  # fmt: skip
        return dict(entries=entries, more=len(found) > ENTRIES)
    if op != "read":
        raise ValueError("files.read can list a folder or read a file.")
    offset = position(body.get("offset", 0))
    file = good(folder.open(path, os.O_RDONLY, SimpleNamespace(st_mode=None)))
    try:
        size, raw = good(file.stat()).st_size, b""
        while len(raw) < PIECE:
            piece = good(file.read(offset + len(raw), min(LIMIT, PIECE - len(raw))))
            if not piece:
                break
            raw += piece
    finally:
        file.close()
    end = offset + len(raw)
    return dict(content(raw), size=size, next=end if raw and end < size else None)


def write_files(folder, body):
    op, path = body.get("op"), place(body.get("path"))
    if op == "write":
        raw, offset = given(body), body.get("offset")
        if offset is not None:
            position(offset)
        flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if offset is None else 0)
        file = good(folder.open(path, flags, SimpleNamespace(st_mode=None)))
        try:
            if offset and offset > good(file.stat()).st_size:
                raise ValueError("offset is past the end of the file.")
            good(file.write(offset or 0, raw))
        finally:
            file.close()
    elif op == "mkdir":
        good(folder.mkdir(path, SimpleNamespace(st_mode=None)))
    elif op == "rename":
        good(folder.rename(path, place(body.get("to"))))
    elif op == "remove":
        found = good(folder.stat(path))
        good(folder.rmdir(path) if stat.S_ISDIR(found.st_mode) else folder.remove(path))
    else:
        raise ValueError("files.write can write, mkdir, rename and remove.")
    return {}


# The web


def public(address):
    """Whether an address is on the internet, and not in this or any private network."""
    ip = ipaddress.ip_address(address)
    if ip.version == 4:
        return ip.is_global and not ip.is_multicast
    # Ordinary addresses only. Those that carry an IPv4 address inside could
    # lead to a private one by way of a gateway.
    return (
        ip in ipaddress.ip_network("2000::/3")
        and ip.is_global
        and ip.sixtofour is None
        and ip.teredo is None
    )


def reach(host):
    """A connection to a host, made to the very address that was checked."""
    try:
        found = [item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    except OSError:
        raise ValueError(f"{host} was not found.") from None
    if not found or not all(map(public, found)):
        raise ValueError(f"{host} leads into a private network, which apps cannot reach.")
    for address in found[:4]:
        try:
            return socket.create_connection((address, 443), 5)
        except OSError:
            continue
    raise ValueError(f"{host} did not answer.")


def asked_host(url):
    """The host an address names, or None. What else is wrong with it, fetch says."""
    try:
        return urlsplit(url).hostname if isinstance(url, str) else None
    except ValueError:
        return None


def fetch(host, body):
    """One HTTPS request to the one host an app may talk to."""
    url, method = body.get("url"), body.get("method", "GET")
    headers, raw = body.get("headers", {}), given(body, optional=True)
    try:
        parts = urlsplit(url if isinstance(url, str) else "")
        fits = (
            re.fullmatch(r"[!-~]{1,4000}", url or "")
            and parts.scheme == "https"
            and parts.hostname == host
            and parts.port in (None, 443)
            and parts.username is None
            and parts.password is None
        )
    except (TypeError, ValueError):
        fits = False
    if not fits:
        raise ValueError(f"Send an address that starts with https://{host}/.")
    if method not in METHODS:
        raise ValueError("Use one of the methods " + ", ".join(METHODS) + ".")
    if (
        not isinstance(headers, dict)
        or len(headers) > 50
        or not all(
            re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}", name)
            and name.lower() not in OWN_HEADERS
            and isinstance(value, str)
            and re.fullmatch(r"[\t -~]{0,8000}", value)
            for name, value in headers.items()
        )
    ):
        raise ValueError("headers is an object of plain names and values. Host and length are set here.")
    sock = reach(host)
    timer = None
    try:
        sock.settimeout(10)
        sock = ssl.create_default_context().wrap_socket(
            sock, server_hostname=host, do_handshake_on_connect=False
        )
        ended = threading.Event()

        def end(sock=sock):
            # A server that sends a little now and then never runs into a
            # timeout of one read. Past the methods of the encrypted socket,
            # which are in use in the other thread.
            ended.set()
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(DEADLINE, end)
        timer.daemon = True
        timer.start()
        sock.do_handshake()
        conn = http.client.HTTPSConnection(host)
        conn.sock = sock
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        conn.request(method, path, raw, headers)
        answer = conn.getresponse()
        got = answer.read(PIECE + 1)
        if ended.is_set():
            raise TimeoutError()
        if len(got) > PIECE:
            raise ValueError("The answer is larger than 1 MB.")
        # A redirect is not followed: it can lead to a host nobody allowed.
        return dict(content(got), status=answer.status, headers=[list(h) for h in answer.getheaders()])
    except ssl.SSLCertVerificationError:
        raise ValueError(f"The certificate of {host} is not valid.") from None
    except (OSError, http.client.HTTPException):
        raise ValueError(f"{host} did not answer in time or broke off.") from None
    finally:
        if timer:
            timer.cancel()
        sock.close()


class Calls:
    def __init__(self, queue, desktops):
        self.queue, self.desktops = queue, desktops
        self.notify = None  # notify.Notify, set by the server
        self.home = None  # homeassistant.Home, likewise
        self.nas = None  # truenas.TrueNAS, likewise
        self.path = queue.path
        with transaction(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS app_jobs(id INTEGER PRIMARY KEY, app TEXT)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS app_log(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "app TEXT, time INTEGER, action TEXT, status INTEGER, count INTEGER)"
            )
            if "reading" not in [row["name"] for row in db.execute("PRAGMA table_info(app_log)")]:
                db.execute("ALTER TABLE app_log ADD COLUMN reading INTEGER DEFAULT 0")

    def bind(self, item):
        """What a permission's target is right now, beyond its name.

        Kept when a person allows it and compared at every use, so that a
        machine, a desktop or a folder that later gets the same name does not
        get the permission with it.
        """
        use = item["use"]
        if use.startswith("files."):
            found = self.queue.storage.directories.get(item["project"])
            if not found:
                raise ValueError(f"There is no project {item['project']} on the server's storage now.")
            path, location = found
            mark = location.get("marker") or f"{location['kind']}/{location['folder']}"
            return f"{mark}/{path.name}"
        if use == "commands.run":
            machine = self.queue.machines.get(item["machine"])
            if not machine:
                raise ValueError(f"There is no machine {item['machine']}. A manifest names its ID.")
            return key_hash(machine.get("key_hash") or machine.get("token") or "")[:16]
        if use == "desktops.control":
            for key, desktop in self.desktops.items.items():
                if desktop["name"] == item["desktop"] and not desktop.get("deleted"):
                    return key
            raise ValueError(f"There is no cloud desktop {item['desktop']}.")
        return ""

    def problem(self, item):
        """Why a permission would do nothing at the moment, for the person who decides."""
        if item["use"] == "commands.run" and not permitted(self.queue.sites):
            return "Agent commands are off under Settings → General, so this has no effect for now."
        if item["use"] == "notify" and not (self.notify and self.notify.saved):
            return "Gotify is not connected under Settings → Integrations, so this has no effect for now."
        if item["use"].startswith("nas.") and not (self.nas and self.nas.saved):
            return "TrueNAS is not connected under Settings → Integrations, so this has no effect for now."
        if item["use"].startswith("home."):
            if not self.home or not self.home.saved:
                return "Home Assistant is not connected under Settings → Integrations, so this has no effect for now."
            level = self.home.level(item["device"])
            if not level or level == "read" and item["use"] == "home.switch":
                return f"{item['device']} is not chosen for this under Settings → Integrations → Home Assistant, so it has no effect for now."
        try:
            self.bind(item)
        except ValueError as exc:
            return str(exc)
        return ""

    # What an app did

    def record(self, app, action, status, reading=False):
        action = re.sub(r"[^\w .,:/+()-]", "?", action)[:160]
        now = int(time.time())
        with transaction(self.path) as db:
            last = db.execute(
                "SELECT id,action,status FROM app_log WHERE app=? ORDER BY id DESC LIMIT 1", (app,)
            ).fetchone()
            if last and (last["action"], last["status"]) == (action, status):
                db.execute("UPDATE app_log SET count=count+1,time=? WHERE id=?", (now, last["id"]))
                return
            db.execute(
                "INSERT INTO app_log(app,time,action,status,count,reading) VALUES(?,?,?,?,1,?)",
                (app, now, action, status, reading),
            )
            # Counted apart, so that an app cannot read until what it changed is gone.
            db.execute(
                "DELETE FROM app_log WHERE app=? AND reading=? AND id NOT IN "
                "(SELECT id FROM app_log WHERE app=? AND reading=? ORDER BY id DESC LIMIT ?)",
                (app, reading, app, reading, KEEP),
            )

    def history(self, app):
        with transaction(self.path) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT time,action,status,count FROM app_log WHERE app=? ORDER BY id DESC", (app,)
                )
            ]

    def forget(self, app):
        """Drop what is kept about an app that was deleted."""
        with transaction(self.path) as db:
            db.execute("DELETE FROM app_log WHERE app=?", (app,))
            db.execute("DELETE FROM app_jobs WHERE app=?", (app,))
        self.queue.agents.files.forget("app " + app)

    # What an app can do

    def perform(self, app, name, item, body):
        """Use one permission. Returns the answer. Recorded without contents."""
        use, op = item["use"], body.get("op")
        reading = use in ("machines.read", "files.read", "home.read", "nas.read") or (
            use in ("commands.run", "desktops.control") and op in ("status", "get")
        )
        said = str(op)[:12]
        if use == "machines.read":
            action, work = "", self.machines
        elif use == "files.read":
            action, work = f" {said} in {item['project']}", self.read
        elif use == "files.write":
            action, work = f" {said} in {item['project']}", self.write
        elif use == "commands.run":
            program = body.get("argv")
            program = Path(str(program[0])).name if isinstance(program, list) and program else ""
            what = {
                "stop": "stop a command", "status": "status", "put": "send a file", "get": "take a file",
            }.get(op, program[:60])  # fmt: skip
            action, work = f" {what} on {item['machine']}", self.command
        elif use == "desktops.control":
            action, work = f" {said} {item['desktop']}", self.desktop
        elif use == "internet":
            action, work = f" {str(body.get('method', 'GET'))[:12]} {item['host']}", self.web
        elif use.startswith("nas."):
            action, work = f" {item['dataset']}" if use == "nas.snapshot" else "", self.storage
        elif use.startswith("home."):
            what = str(body.get("action"))[:20] + " " if use == "home.switch" else ""
            action, work = f" {what}{item['device']}", self.household
        elif use == "notify":
            action, work = "", self.message
        else:
            raise ValueError("That cannot be called.")
        status = 200
        try:
            return work(app, name, item, body)
        except HTTPException as exc:
            status = exc.status_code
            raise
        except ValueError:
            status = 400
            raise
        finally:
            self.record(app, use + action, status, reading)

    def machines(self, app, name, item, body):
        return dict(
            machines=[
                dict(
                    id=item["id"], name=item["name"], online=item["online"],
                    **{key: item["metrics"].get(key) for key in ("cpu", "memory", "disk")},
                )
                for item in self.queue.snapshot()["machines"]
            ]
        )  # fmt: skip

    @contextmanager
    def project(self, item):
        self.queue.storage.refresh()
        found = self.queue.storage.directories.get(item["project"])
        try:
            root = os.open(found[0], DIRECTORY) if found else None
        except OSError:
            root = None
        if root is None:
            raise HTTPException(409, "This project cannot be reached now.")
        try:
            yield Folder(None, root)
        finally:
            os.close(root)

    def read(self, app, name, item, body):
        with self.project(item) as folder:
            return read_files(folder, body)

    def write(self, app, name, item, body):
        with self.project(item) as folder:
            return write_files(folder, body)

    def web(self, app, name, item, body):
        return fetch(item["host"], body)

    def storage(self, app, name, item, body):
        """The state of the TrueNAS, or a snapshot of the dataset a person allowed."""
        if not self.nas or not self.nas.saved:
            raise HTTPException(409, "TrueNAS is not connected.")
        return self.nas.for_app(app, item)

    def household(self, app, name, item, body):
        """A device a person allowed this app, where it is chosen for use at all."""
        if not self.home or not self.home.saved:
            raise HTTPException(409, "Home Assistant is not connected.")
        try:
            if item["use"] == "home.read":
                return self.home.read(item["device"])
            return self.home.switch("app " + app, item["device"], body.get("action"), body.get("values"))
        except HomeRefused as exc:
            raise HTTPException(409, str(exc)) from None
        except HomeBusy as exc:
            raise HTTPException(429, str(exc)) from None

    def message(self, app, name, item, body):
        if not self.notify or not self.notify.saved:
            raise HTTPException(409, "Gotify is not connected.")
        try:
            # Marked as an app, whose name could be that of a desktop.
            return self.notify.message("app " + app, name + " (app)", body)
        except TooMany as exc:
            raise HTTPException(429, str(exc)) from None

    def job(self, app, body, op):
        number = body.get("id")
        with transaction(self.path) as db:
            if type(number) is not int or not db.execute(
                "SELECT 1 FROM app_jobs WHERE id=? AND app=?", (number, app)
            ).fetchone():
                raise ValueError("This app started no command with that ID.")
        return self.queue.agents.request(
            self.queue, dict(action=op, id=number, name=body.get("name"), offset=body.get("offset", 0)), owner="app " + app
        )

    def command(self, app, name, item, body):
        op = body.get("op", "run")
        if op in ("status", "stop", "get"):
            return self.job(app, body, op)
        if op == "put":
            piece = {part: body.get(part) for part in ("data", "file", "offset")}
            return self.queue.agents.request(self.queue, dict(piece, action="put"), owner="app " + app)
        if op != "run":
            raise ValueError("commands.run can run, status, stop, put and get.")
        started = self.queue.agents.request(
            self.queue,
            dict(
                action="run", machine=item["machine"], project=item["project"], argv=body.get("argv"),
                files=body.get("files"), returns=body.get("returns"),
            ),
            name + " (app)",
            owner="app " + app,
        )  # fmt: skip
        with transaction(self.path) as db:
            db.execute("INSERT OR REPLACE INTO app_jobs VALUES(?,?)", (started["id"], app))
        # Whose other jobs run in the project is not the app's business.
        return {k: v for k, v in started.items() if k != "beside"}

    def stop_commands(self, app):
        """End what an app started, when it may not start anything any more."""
        with transaction(self.path) as db:
            left = db.execute(
                "SELECT jobs.id FROM jobs JOIN app_jobs USING(id) "
                "WHERE app=? AND status IN ('queued','running')", (app,)
            ).fetchall()  # fmt: skip
        for row in left:
            self.queue.agents.cancel(self.queue, row["id"])

    def desktop(self, app, name, item, body):
        op = body.get("op")
        if op == "status":
            state = self.desktops.status.get(self.bind(item)) or {}
            return dict(state=state.get("state", "missing"), health=state.get("health", ""))
        if op not in ("start", "stop", "restart"):
            raise ValueError("desktops.control can start, stop, restart and status.")
        self.desktops.change(dict(op=op, id=self.bind(item)))
        return {}
