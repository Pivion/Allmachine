"""Proxmox VE for cloud desktops: virtual machines, containers and host status.

An administrator connects one Proxmox host or cluster with an API token. The
token stays in the dashboard's data folder and is never sent to a browser or
a desktop. A cloud desktop gets a chosen set of permissions and asks the
dashboard, over its own control channel, to act for it; the dashboard checks
each request against those permissions and the limits set here.

Guests made here carry the tag in TAG. Without the "existing" permission a
desktop can act only on those, so a mistake cannot reach machines that were
already running on the host.
"""

import hashlib
import http.client
import json
import os
import re
import ssl
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

from .common import label

TAG = "allmachine"
# What a desktop can be allowed, each on its own.
PERMISSIONS = dict(
    view="See the hosts, storage and every virtual machine and container",
    power="Start, shut down, stop and restart",
    create="Create from templates and change cores, memory and disk",
    snapshot="Take, roll back and remove snapshots",
    backup="Back up to the backup storage",
    delete="Delete for good",
    register="Register a new guest with Allmachine as a machine",
    existing="Act on guests Allmachine did not create",
    api="Full control: call any Proxmox API path the token allows. The limits and the rule about existing guests do not apply to it",
)
# Where a raw API call may go. User, token and permission management in
# Proxmox itself (/access) is never reachable from here.
API_PATH = re.compile(r"/(nodes|cluster|storage|pools|version)(/[A-Za-z0-9._:@%+=,!~-]{1,400}){0,12}")


def volume(kind, value):
    """Whether this names a file of one kind on a storage, as storage:kind/file."""
    return isinstance(value, str) and bool(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,99}:" + kind + r"/[A-Za-z0-9_.+-]{1,200}", value)
    )
OSTYPES = ("l26", "l24", "win10", "win11", "w2k19", "w2k22", "w2k25", "solaris", "other")
LIMITS = dict(guests=16, cores=8, memory=16384, disk=200)
# The largest file a desktop can send through the dashboard to a storage.
UPLOAD_LIMIT = 2 * 1024 * 1024
LIMIT_RANGES = dict(guests=(0, 500), cores=(1, 256), memory=(256, 1048576), disk=(1, 16384))
REPLY_LIMIT = 4 * 1024 * 1024
NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
STORAGE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,99}")
SNAPSHOT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")
TOKEN = re.compile(r"[A-Za-z0-9._-]{1,64}@[A-Za-z0-9._-]{1,32}![A-Za-z0-9._-]{1,64}")
USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
SSH_KEY = re.compile(r"(ssh-(ed25519|rsa)|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/=]{40,8000}( [ -~]{0,200})?")


class Refused(Exception):
    """The request is understood and not allowed. Shown to whoever asked."""


def fingerprint_of(der):
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, 64, 2))


def address(value):
    """An https origin of a Proxmox host, with its port. Returns (host, port)."""
    parts = urlsplit(value.strip() if isinstance(value, str) else "")
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
        or parts.username
        or not re.fullmatch(r"[A-Za-z0-9.:\[\]-]{1,253}", parts.netloc)
    ):
        raise ValueError("Enter the Proxmox address as https://host:8006.")
    return parts.hostname, parts.port or 8006


class Connection:
    """One request at a time to the Proxmox API, to a pinned certificate."""

    def __init__(self, url, token, secret, fingerprint=""):
        self.host, self.port = address(url)
        self.token, self.secret, self.fingerprint = token, secret, fingerprint

    def open(self, timeout):
        if self.fingerprint:
            # A Proxmox host usually has a certificate of its own making. The
            # administrator confirmed this one, and no other is accepted.
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        else:
            context = ssl.create_default_context()
        conn = http.client.HTTPSConnection(
            self.host, self.port, context=context, timeout=timeout
        )
        conn.connect()
        if self.fingerprint and fingerprint_of(conn.sock.getpeercert(True)) != self.fingerprint:
            conn.close()
            raise ValueError(
                "The Proxmox host presented a different certificate than the one confirmed in Settings."
            )
        return conn

    def presented(self, timeout=10):
        """The certificate the host shows, before anything is sent to it."""
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection(
            self.host, self.port, context=context, timeout=timeout
        )
        try:
            conn.connect()
            return fingerprint_of(conn.sock.getpeercert(True))
        finally:
            conn.close()

    def trusted(self, timeout=10):
        """Whether the host's certificate is one this system already trusts."""
        try:
            conn = http.client.HTTPSConnection(
                self.host, self.port, context=ssl.create_default_context(), timeout=timeout
            )
            conn.connect()
            conn.close()
            return True
        except ssl.SSLError:
            return False

    def upload(self, path, fields, filename, data, timeout=120):
        """Send one file to an upload path, as a browser form would."""
        mark = "allmachine" + hashlib.sha256(data).hexdigest()[:32]
        parts = []
        for name, value in fields.items():
            parts.append(
                f'--{mark}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            )
        parts.append(
            f'--{mark}\r\nContent-Disposition: form-data; name="filename"; filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode()
        )
        body = b"".join(parts) + data + f"\r\n--{mark}--\r\n".encode()
        return self.request(
            "POST", path, timeout=timeout, raw=(body, "multipart/form-data; boundary=" + mark)
        )

    def request(self, method, path, params=None, timeout=30, raw=None):
        """Call one API path. Returns the reply's data. Lists become repeated keys."""
        query = urlencode(
            {k: v for k, v in (params or {}).items() if v is not None}, doseq=True
        )
        target = "/api2/json" + path
        body = None
        headers = {"Authorization": f"PVEAPIToken={self.token}={self.secret}"}
        if raw:
            body, headers["Content-Type"] = raw
        elif method in ("GET", "DELETE"):
            target += "?" + query if query else ""
        else:
            body = query.encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        try:
            conn = self.open(timeout)
        except ssl.SSLError as exc:
            raise ValueError("The Proxmox host's certificate was not accepted.") from exc
        except OSError as exc:
            raise ValueError("The Proxmox host could not be reached.") from exc
        try:
            conn.request(method, target, body, headers)
            reply = conn.getresponse()
            raw = reply.read(REPLY_LIMIT + 1)
        except OSError as exc:
            raise ValueError("The Proxmox host did not answer.") from exc
        finally:
            conn.close()
        if len(raw) > REPLY_LIMIT:
            raise ValueError("The Proxmox host sent too large a reply.")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if reply.status == 401:
            raise ValueError("Proxmox did not accept the API token.")
        if reply.status >= 400:
            detail = ""
            if isinstance(data, dict) and isinstance(data.get("errors"), dict):
                detail = "; ".join(
                    f"{k}: {str(v).strip()}" for k, v in list(data["errors"].items())[:4]
                )
            text = detail or str(reply.reason or "")
            # The text comes from another system: plain characters, kept short.
            text = re.sub(r"[^ -~]", " ", text)[:300].strip()
            if reply.status == 403:
                raise Refused("The Proxmox API token is not allowed to do that. " + text)
            raise ValueError(f"Proxmox refused ({reply.status}). {text}".strip())
        return data.get("data") if isinstance(data, dict) else None


def number(value, low, high, what):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Choose {what} from {low} to {high}.")
    return value


HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?")
HOSTS = 16


class Proxmox:
    """The Proxmox hosts an administrator connected, and who may use each."""

    def __init__(self, folder, connect=Connection):
        self.path = Path(folder) / "proxmox.json"
        self.connect = connect
        self.lock = threading.Lock()
        self.creating = threading.Lock()
        try:
            saved = json.loads(self.path.read_text())
        except (OSError, ValueError):
            saved = {}
        if isinstance(saved.get("hosts"), dict):
            self.hosts = saved["hosts"]
        elif saved.get("url"):
            # From before several hosts could be connected.
            self.hosts = {"proxmox": saved}
        else:
            self.hosts = {}
        for cfg in self.hosts.values():
            cfg.setdefault("grants", {})

    # Settings, for administrators on the dashboard.

    def save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(dict(hosts=self.hosts), out)
        tmp.replace(self.path)

    def public(self):
        """Everything about the connections except the tokens' secrets."""
        return dict(
            hosts=[
                dict(
                    name=name,
                    url=cfg["url"],
                    token=cfg["token"],
                    fingerprint=cfg.get("fingerprint", ""),
                    pool=cfg.get("pool", ""),
                    storage=cfg.get("storage", ""),
                    backup=cfg.get("backup", ""),
                    bridge=cfg.get("bridge", "vmbr0"),
                    limits={k: cfg.get("limits", {}).get(k, v) for k, v in LIMITS.items()},
                    grants={k: list(v) for k, v in cfg["grants"].items()},
                )
                for name, cfg in sorted(self.hosts.items())
            ],
            permissions=PERMISSIONS,
        )

    def probe(self, body):
        """Look at a host's certificate before anything is sent to it.

        Returns whether this system already trusts it, and otherwise the
        fingerprint for the administrator to compare with the host's own.
        """
        host, port = address(body.get("url"))
        probe = self.connect(f"https://{host}:{port}", "", "")
        try:
            if probe.trusted():
                return dict(trusted=True)
            return dict(trusted=False, fingerprint=probe.presented())
        except OSError as exc:
            raise ValueError("The Proxmox host could not be reached.") from exc

    def configure(self, body):
        """Connect, change or forget one Proxmox host. Returns the public settings."""
        name = body.get("name")
        if not isinstance(name, str) or not HOST_NAME.fullmatch(name):
            raise ValueError(
                "Give the host a short name of lowercase letters, digits and hyphens."
            )
        if body.get("op") == "disconnect":
            with self.lock:
                if self.hosts.pop(name, None) is None:
                    raise ValueError("There is no Proxmox host with this name.")
                self.save()
            return self.public()
        old = self.hosts.get(name, {})
        if not old and len(self.hosts) >= HOSTS:
            raise ValueError(f"At most {HOSTS} Proxmox hosts can be connected.")
        url = body.get("url")
        host, port = address(url)
        url = f"https://{host}:{port}"
        token = body.get("token")
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise ValueError("Enter the API token ID as user@realm!name.")
        secret = body.get("secret") or (
            old.get("secret") if (old.get("url"), old.get("token")) == (url, token) else ""
        )
        if not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,128}", secret):
            raise ValueError("Enter the API token's secret.")
        names = {}
        for key, default in (("pool", ""), ("storage", ""), ("backup", ""), ("bridge", "vmbr0")):
            value = body.get(key, default) or default
            if value and (not isinstance(value, str) or not STORAGE.fullmatch(value)):
                raise ValueError("Check the " + key + " name.")
            names[key] = value
        limits = body.get("limits") if isinstance(body.get("limits"), dict) else {}
        limits = {
            k: number(limits.get(k, LIMITS[k]), *LIMIT_RANGES[k], "the limit for " + k)
            for k in LIMITS
        }
        fingerprint = body.get("fingerprint") or ""
        if fingerprint and not re.fullmatch(r"([0-9A-F]{2}:){31}[0-9A-F]{2}", fingerprint):
            raise ValueError("Invalid certificate fingerprint.")
        # Without a confirmed fingerprint the certificate has to be one this
        # system trusts, or the request fails before the token is sent.
        version = self.connect(url, token, secret, fingerprint).request(
            "GET", "/version", timeout=15
        )
        with self.lock:
            self.hosts[name] = dict(
                url=url,
                token=token,
                secret=secret,
                fingerprint=fingerprint,
                limits=limits,
                grants=old.get("grants", {}),
                **names,
            )
            self.save()
        return dict(self.public(), version=str((version or {}).get("version", ""))[:32])

    def named(self, name):
        if not isinstance(name, str) or name not in self.hosts:
            raise ValueError("Choose a connected Proxmox host.")
        return self.hosts[name]

    def grant(self, body, desktops):
        """Set what one cloud desktop may do on one host. An empty list takes it all away."""
        cfg = self.named(body.get("host"))
        key, wanted = body.get("desktop"), body.get("permissions")
        if key not in desktops:
            raise ValueError("Choose an existing cloud desktop.")
        if (
            not isinstance(wanted, list)
            or len(set(wanted)) != len(wanted)
            or any(p not in PERMISSIONS for p in wanted)
        ):
            raise ValueError("Choose from the listed permissions.")
        with self.lock:
            if wanted:
                cfg["grants"][key] = [p for p in PERMISSIONS if p in wanted]
            else:
                cfg["grants"].pop(key, None)
            self.save()
        return self.public()

    def forget(self, desktop):
        """Take from a deleted desktop what it was given. A home that is
        restored later starts without it."""
        with self.lock:
            if any(desktop in cfg["grants"] for cfg in self.hosts.values()):
                for cfg in self.hosts.values():
                    cfg["grants"].pop(desktop, None)
                self.save()

    def raises(self, body):
        """Whether a grant gives a desktop something it does not have yet."""
        cfg = self.hosts.get(body.get("host")) if isinstance(body.get("host"), str) else None
        held = set((cfg or {}).get("grants", {}).get(body.get("desktop"), []))
        wanted = body.get("permissions")
        return isinstance(wanted, list) and bool({p for p in wanted if isinstance(p, str)} - held)

    def grants(self, key):
        """What one cloud desktop may do, by host. Hosts with nothing are left out."""
        return {
            name: list(cfg["grants"][key])
            for name, cfg in sorted(self.hosts.items())
            if cfg["grants"].get(key)
        }

    # The API, for a desktop or an administrator.

    def perform(self, body, allowed, register=None):
        """Carry out one request on the host it names.

        allowed is what the caller may do: a list that holds for every host,
        for an administrator, or a desktop's permissions by host.
        """
        if not isinstance(body, dict):
            raise ValueError("Send a JSON object.")
        reach = (
            sorted(self.hosts)
            if isinstance(allowed, list)
            else [name for name in sorted(self.hosts) if allowed.get(name)]
        )
        if body.get("op") == "hosts":
            return dict(
                hosts=[
                    dict(
                        name=name,
                        url=self.hosts[name]["url"],
                        permissions=list(allowed if isinstance(allowed, list) else allowed[name]),
                    )
                    for name in reach
                ]
            )
        if not self.hosts:
            raise Refused(
                "No Proxmox host is connected. An administrator connects one in Settings → Integrations."
            )
        name = body.get("host")
        if name is None and len(reach) == 1:
            name = reach[0]
        if name not in reach:
            raise ValueError(
                "Name the Proxmox host with --host: " + ", ".join(reach) + "."
                if reach
                else "No Proxmox host is available."
            )
        held = allowed if isinstance(allowed, list) else allowed[name]
        host = Host(self.hosts[name], self.connect, self.creating)
        return host.act(body, held, register)


class Host:
    """One connected Proxmox host or cluster, and what can be done on it."""

    def __init__(self, cfg, connect, creating):
        self.cfg, self.connect, self.creating = cfg, connect, creating

    def api(self):
        cfg = self.cfg
        return self.connect(cfg["url"], cfg["token"], cfg["secret"], cfg.get("fingerprint", ""))

    def limit(self, name):
        return self.cfg.get("limits", {}).get(name, LIMITS[name])

    @staticmethod
    def wait(api, node, upid, timeout=600):
        """Wait for a Proxmox task. Returns when it ended well."""
        if not isinstance(upid, str) or not upid.startswith("UPID:"):
            return
        deadline = time.monotonic() + timeout
        while True:
            status = api.request("GET", f"/nodes/{node}/tasks/{quote(upid, safe='')}/status")
            if (status or {}).get("status") == "stopped":
                if status.get("exitstatus") != "OK":
                    text = re.sub(r"[^ -~]", " ", str(status.get("exitstatus")))[:200]
                    raise ValueError("Proxmox could not finish that: " + text)
                return
            if time.monotonic() > deadline:
                raise ValueError("Proxmox is still working on that. Check again shortly.")
            time.sleep(1.5)

    @staticmethod
    def shape(item):
        tags = [t for t in re.split(r"[;, ]", str(item.get("tags") or "")) if t]
        return dict(
            id=item.get("vmid"),
            name=str(item.get("name") or "")[:128],
            kind="ct" if item.get("type") == "lxc" else "vm",
            node=str(item.get("node") or ""),
            status=str(item.get("status") or ""),
            template=bool(item.get("template")),
            managed=TAG in tags,
            cores=item.get("maxcpu"),
            memory=int((item.get("maxmem") or 0) / 1048576),
            disk=round((item.get("maxdisk") or 0) / 1073741824, 1),
            cpu=round(100 * (item.get("cpu") or 0)),
            uptime=item.get("uptime") or 0,
            pool=str(item.get("pool") or ""),
        )

    def guests(self, api):
        found = api.request("GET", "/cluster/resources", dict(type="vm")) or []
        return [
            self.shape(item)
            for item in found
            if isinstance(item, dict)
            and item.get("type") in ("qemu", "lxc")
            and type(item.get("vmid")) is int
            and label(str(item.get("node") or ""))
        ]

    def guest(self, api, vmid, allowed, *, template=False):
        """One guest a caller may act on, with the path of its API."""
        if type(vmid) is not int:
            raise ValueError("Name the guest by its number.")
        item = next((g for g in self.guests(api) if g["id"] == vmid), None)
        if not item:
            raise ValueError(f"There is no guest {vmid}.")
        if not item["managed"] and "existing" not in allowed:
            raise Refused(
                f"Guest {vmid} was not created by Allmachine, and this desktop may only act on those that were."
            )
        if item["template"] and not template:
            raise ValueError(f"Guest {vmid} is a template.")
        kind = "lxc" if item["kind"] == "ct" else "qemu"
        return item, f"/nodes/{item['node']}/{kind}/{vmid}"

    def status(self, api):
        nodes = []
        for item in api.request("GET", "/nodes") or []:
            if not isinstance(item, dict) or not label(str(item.get("node") or "")):
                continue
            nodes.append(
                dict(
                    node=item["node"],
                    online=item.get("status") == "online",
                    cpu=round(100 * (item.get("cpu") or 0)),
                    cores=item.get("maxcpu"),
                    memory_used=int((item.get("mem") or 0) / 1048576),
                    memory=int((item.get("maxmem") or 0) / 1048576),
                    disk_used=round((item.get("disk") or 0) / 1073741824, 1),
                    disk=round((item.get("maxdisk") or 0) / 1073741824, 1),
                    uptime=item.get("uptime") or 0,
                )
            )
        storage = []
        for item in api.request("GET", "/cluster/resources", dict(type="storage")) or []:
            if isinstance(item, dict) and item.get("storage"):
                storage.append(
                    dict(
                        storage=str(item["storage"]),
                        node=str(item.get("node") or ""),
                        online=item.get("status") == "available",
                        used=round((item.get("disk") or 0) / 1073741824, 1),
                        size=round((item.get("maxdisk") or 0) / 1073741824, 1),
                        content=str(item.get("content") or ""),
                    )
                )
        version = api.request("GET", "/version") or {}
        result = dict(
            version=str(version.get("version", ""))[:32],
            nodes=nodes,
            storage=storage,
            limits={k: self.limit(k) for k in LIMITS},
        )
        if not storage and not any(n["memory"] for n in nodes):
            # Proxmox answers a token without permissions with empty lists,
            # not with a refusal, so say what an empty answer means.
            try:
                held = api.request("GET", "/access/permissions")
            except (ValueError, Refused):
                held = None
            if not held:
                result["note"] = (
                    "The API token has no permissions in Proxmox, so it sees no hosts, storage or guests. "
                    "With privilege separation a token starts with none of its user's rights: in Proxmox, "
                    "under Datacenter → Permissions → Add → API Token Permission, give this token a role "
                    "on the paths it should reach."
                )
        return result

    def templates(self, api):
        result = [g for g in self.guests(api) if g["template"]]
        found = dict(vztmpl=[], iso=[])
        for node in api.request("GET", "/nodes") or []:
            name = node.get("node") if isinstance(node, dict) else None
            if not label(str(name or "")) or node.get("status") != "online":
                continue
            for kind, images in found.items():
                for store in api.request("GET", f"/nodes/{name}/storage", dict(content=kind)) or []:
                    if not isinstance(store, dict) or not STORAGE.fullmatch(
                        str(store.get("storage"))
                    ):
                        continue
                    for item in (
                        api.request(
                            "GET",
                            f"/nodes/{name}/storage/{store['storage']}/content",
                            dict(content=kind),
                        )
                        or []
                    ):
                        if isinstance(item, dict) and isinstance(item.get("volid"), str):
                            images.append(
                                dict(
                                    node=name,
                                    image=item["volid"],
                                    size=round((item.get("size") or 0) / 1073741824, 2),
                                )
                            )
        return dict(templates=result, container_images=found["vztmpl"], isos=found["iso"])

    def node(self, api, body):
        """The node a new guest goes on: the one named, or the only one."""
        nodes = [
            n.get("node")
            for n in api.request("GET", "/nodes") or []
            if isinstance(n, dict) and label(str(n.get("node") or ""))
        ]
        wanted = body.get("node")
        if wanted is None and len(nodes) == 1:
            return nodes[0]
        if wanted not in nodes:
            raise ValueError("Name the node to create it on: " + ", ".join(nodes) + ".")
        return wanted

    def upload(self, api, body):
        """Put a small ISO on a storage: an answer file for an unattended install."""
        import base64
        import binascii

        store, name = body.get("storage"), body.get("name")
        if not isinstance(store, str) or not STORAGE.fullmatch(store):
            raise ValueError("Name the storage to upload to.")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,120}\.iso", name):
            raise ValueError("Give the file a name ending in .iso.")
        try:
            data = base64.b64decode(body.get("data") or "", validate=True)
        except (binascii.Error, TypeError, ValueError):
            raise ValueError("Send the file's contents as base64.") from None
        if not 32768 < len(data) <= UPLOAD_LIMIT or data[32769:32774] != b"CD001":
            raise ValueError(
                f"Upload an ISO image of at most {UPLOAD_LIMIT // 1048576} MB. Larger ones belong on the storage directly."
            )
        node = self.node(api, body)
        upid = api.upload(
            f"/nodes/{node}/storage/{store}/upload", dict(content="iso"), name, data
        )
        self.wait(api, node, upid, 300)
        return dict(image=f"{store}:iso/{name}", size=len(data))

    def raw(self, api, body):
        """One Proxmox API call as it is, for a desktop with full control."""
        method, path = body.get("method"), body.get("path")
        if method not in ("GET", "POST", "PUT", "DELETE"):
            raise ValueError("Use GET, POST, PUT or DELETE.")
        if not isinstance(path, str) or not API_PATH.fullmatch(path) or ".." in unquote(unquote(path)):
            raise ValueError(
                "Give an API path under /nodes, /cluster, /storage or /pools, such as /nodes/pve/qemu/100/config. Users, tokens and permissions (/access) are not reachable from here."
            )
        params = body.get("params") or {}
        if (
            not isinstance(params, dict)
            or len(params) > 64
            or any(
                not isinstance(k, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", k)
                or not (
                    isinstance(v, (str, int, float))
                    or (isinstance(v, list) and all(isinstance(i, (str, int)) for i in v))
                )
                or len(str(v)) > 65536
                for k, v in params.items()
            )
        ):
            raise ValueError("Give parameters as names with text, numbers or lists of them.")
        data = api.request(method, path, params, 120)
        if body.get("wait") and isinstance(data, str) and data.startswith("UPID:"):
            parts = data.split(":")
            if len(parts) > 2 and label(parts[1]):
                self.wait(api, parts[1], data, 3600)
        return dict(data=data)

    def sizes(self, body, *, required):
        """Cores, memory and disk a request asks for, within the limits."""
        result = {}
        for key, low in (("cores", 1), ("memory", 256), ("disk", 1)):
            if body.get(key) is None:
                if required and key != "disk":
                    raise ValueError("Give cores and memory.")
                continue
            result[key] = number(body[key], low, self.limit(key), key)
        return result

    def create(self, api, body):
        """Make a virtual machine or a container from a template. Returns the guest."""
        kind, name = body.get("kind"), body.get("name")
        if kind not in ("vm", "ct"):
            raise ValueError("Choose a virtual machine (vm) or a container (ct).")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError(
                "Use a host name of lowercase letters, digits and hyphens for the name."
            )
        size = self.sizes(body, required=True)
        key = body.get("ssh_key")
        if key is not None and (not isinstance(key, str) or not SSH_KEY.fullmatch(key.strip())):
            raise ValueError("Give one public SSH key, such as the contents of id_ed25519.pub.")
        user = body.get("user")
        if user is not None and (not isinstance(user, str) or not USER.fullmatch(user)):
            raise ValueError("Invalid user name.")
        source = body.get("template")
        iso = body.get("iso")
        if iso is not None and (
            kind != "vm"
            or source is not None
            or not volume("iso", iso)
        ):
            raise ValueError(
                "Give the ISO for a new virtual machine as storage:iso/file, without a template. See the templates list."
            )
        if iso and "disk" not in size:
            raise ValueError("Give the size of the new disk in gigabytes.")
        drivers = body.get("drivers")
        if drivers is not None and (not iso or not volume("iso", drivers)):
            raise ValueError(
                "Give the driver ISO, such as virtio-win, as storage:iso/file, together with an ISO to install from."
            )
        answers = body.get("unattend")
        if answers is not None and (not iso or not volume("iso", answers)):
            raise ValueError(
                "Give the ISO with the answer file as storage:iso/file, together with an ISO to install from."
            )
        cfg = self.cfg
        with self.creating:
            # One at a time, so the count and the next free number hold.
            guests = self.guests(api)
            if sum(g["managed"] and not g["template"] for g in guests) >= self.limit("guests"):
                raise Refused(
                    f"The limit of {self.limit('guests')} guests created by Allmachine is reached."
                )
            if any(g["name"] == name for g in guests):
                raise ValueError("A guest with this name already exists.")
            vmid = int(api.request("GET", "/cluster/nextid"))
            common = dict(pool=cfg.get("pool") or None)
            if type(source) is int:
                origin = next((g for g in guests if g["id"] == source and g["template"]), None)
                if not origin or origin["kind"] != kind:
                    raise ValueError(
                        f"Template {source} is not a {'container' if kind == 'ct' else 'virtual machine'} template. See the templates list."
                    )
                node = origin["node"]
                family = "lxc" if kind == "ct" else "qemu"
                path = f"/nodes/{node}/{family}/{vmid}"
                clone = dict(newid=vmid, full=1, **common)
                clone["hostname" if kind == "ct" else "name"] = name
                if cfg.get("storage"):
                    clone["storage"] = cfg["storage"]
                upid = api.request("POST", f"/nodes/{node}/{family}/{source}/clone", clone, 60)
                self.wait(api, node, upid, 1800)
                change = dict(cores=size["cores"], memory=size["memory"], tags=TAG)
                if kind == "vm":
                    if user:
                        change["ciuser"] = user
                    if key:
                        # Proxmox wants the key URL-encoded inside the form.
                        change["sshkeys"] = quote(key.strip(), safe="")
                api.request("PUT", path + "/config", change)
                if "disk" in size:
                    self.grow(api, path, kind, size["disk"])
            elif iso:
                # A new, empty virtual machine that starts from the ISO. The
                # operating system still has to be installed from it.
                node = self.node(api, body)
                if not cfg.get("storage"):
                    raise Refused(
                        "An administrator has to set the storage for new guests in Settings first."
                    )
                path = f"/nodes/{node}/qemu/{vmid}"
                store, bridge = cfg["storage"], cfg.get("bridge") or "vmbr0"
                system = body.get("ostype") if body.get("ostype") in OSTYPES else "l26"
                make = dict(
                    vmid=vmid,
                    name=name,
                    cores=size["cores"],
                    memory=size["memory"],
                    ostype=system,
                    ide2=f"{iso},media=cdrom",
                    agent=1,
                    tags=TAG,
                    **common,
                )
                if system.startswith("w"):
                    # What a current Windows expects: UEFI with secure boot
                    # keys, a modern machine type and, for Windows 11, a TPM.
                    make.update(
                        bios="ovmf",
                        machine="q35",
                        cpu="host",
                        efidisk0=f"{store}:1,efitype=4m,pre-enrolled-keys=1",
                    )
                    if system in ("win11", "w2k25"):
                        make["tpmstate0"] = f"{store}:1,version=v2.0"
                if system.startswith("w") and not drivers:
                    # Windows has no VirtIO drivers of its own. Without the
                    # driver ISO, use hardware its installer already knows.
                    disk = "sata0"
                    make.update(sata0=f"{store}:{size['disk']}", net0=f"e1000,bridge={bridge}")
                else:
                    disk = "scsi0"
                    make.update(
                        scsihw="virtio-scsi-single",
                        scsi0=f"{store}:{size['disk']}",
                        net0=f"virtio,bridge={bridge}",
                    )
                if drivers:
                    make["ide0"] = f"{drivers},media=cdrom"
                if answers:
                    # A q35 machine has two IDE drives, both taken by now.
                    make["sata1"] = f"{answers},media=cdrom"
                make["boot"] = f"order={disk};ide2"
                upid = api.request("POST", f"/nodes/{node}/qemu", make, 60)
                self.wait(api, node, upid, 600)
            elif kind == "ct" and volume("vztmpl", source):
                node = self.node(api, body)
                if not cfg.get("storage"):
                    raise Refused(
                        "An administrator has to set the storage for new guests in Settings first."
                    )
                path = f"/nodes/{node}/lxc/{vmid}"
                make = dict(
                    vmid=vmid,
                    ostemplate=source,
                    hostname=name,
                    cores=size["cores"],
                    memory=size["memory"],
                    rootfs=f"{cfg['storage']}:{size.get('disk', 8)}",
                    net0=f"name=eth0,bridge={cfg.get('bridge') or 'vmbr0'},ip=dhcp",
                    unprivileged=1,
                    tags=TAG,
                    **common,
                )
                if key:
                    make["ssh-public-keys"] = key.strip()
                upid = api.request("POST", f"/nodes/{node}/lxc", make, 60)
                self.wait(api, node, upid, 1800)
            else:
                raise ValueError(
                    "Name a template by its number, a container image as storage:vztmpl/file, or for a new virtual machine an ISO. See the templates list."
                )
        if body.get("start") is not False:
            self.wait(api, node, api.request("POST", path + "/status/start"), 300)
        return next(g for g in self.guests(api) if g["id"] == vmid)

    def grow(self, api, path, kind, size):
        """Make the first disk at least this many gigabytes. Disks never shrink."""
        config = api.request("GET", path + "/config") or {}
        if kind == "ct":
            disk = "rootfs"
        else:
            disk = next(
                (
                    d
                    for d in ("scsi0", "virtio0", "sata0", "ide0")
                    if isinstance(config.get(d), str) and "media=cdrom" not in config[d]
                ),
                None,
            )
        if not disk or not isinstance(config.get(disk), str):
            raise ValueError("This guest has no disk that can be resized.")
        found = re.search(r"size=(\d+(?:\.\d+)?)([MGT])", config[disk])
        have = float(found[1]) * dict(M=1 / 1024, G=1, T=1024)[found[2]] if found else 0
        if size > have:
            api.request("PUT", path + "/resize", dict(disk=disk, size=f"{size}G"), 120)

    def addresses(self, api, item, path):
        """Network addresses a running guest reports, without link-local ones."""
        found = []
        try:
            if item["kind"] == "ct":
                for nic in api.request("GET", path + "/interfaces") or []:
                    for field in ("inet", "inet6"):
                        value = str(nic.get(field) or "").split("/")[0]
                        if value and nic.get("name") != "lo":
                            found.append(value)
            else:
                reply = api.request("GET", path + "/agent/network-get-interfaces", timeout=10)
                for nic in (reply or {}).get("result") or []:
                    if nic.get("name") == "lo":
                        continue
                    for entry in nic.get("ip-addresses") or []:
                        found.append(str(entry.get("ip-address") or ""))
        except (ValueError, Refused, AttributeError):
            return []
        return [a for a in found if re.fullmatch(r"[0-9A-Fa-f:.]{3,45}", a) and not a.lower().startswith("fe80")][:8]

    def act(self, body, allowed, register=None):
        """Carry out one request for someone holding these permissions."""
        if not isinstance(body, dict):
            raise ValueError("Send a JSON object.")
        op = body.get("op")
        needs = dict(
            status="view",
            list="view",
            templates="view",
            info="view",
            snapshots="view",
            backups="view",
            create="create",
            resize="create",
            start="power",
            shutdown="power",
            stop="power",
            reboot="power",
            snapshot="snapshot",
            rollback="snapshot",
            unsnapshot="snapshot",
            backup="backup",
            delete="delete",
            register="register",
            api="api",
            upload="api",
        ).get(op)
        if not needs:
            raise ValueError("Unknown Proxmox action.")
        if needs not in allowed:
            raise Refused(
                f"This needs the Proxmox permission “{needs}” ({PERMISSIONS[needs]}). An administrator grants it in Settings → Integrations."
            )
        api = self.api()
        if op == "status":
            return self.status(api)
        if op == "list":
            return dict(guests=self.guests(api))
        if op == "templates":
            return self.templates(api)
        if op == "api":
            return self.raw(api, body)
        if op == "upload":
            return self.upload(api, body)
        if op == "create":
            if body.get("register") and "register" not in allowed:
                raise Refused(
                    "Registering the new guest needs the Proxmox permission “register”."
                )
            made = self.create(api, body)
            if body.get("register"):
                item, path = self.guest(api, made["id"], allowed)
                made["registration"] = register(api, item, path, body)
            return made
        item, path = self.guest(api, body.get("id"), allowed)
        node = item["node"]
        if op == "info":
            current = api.request("GET", path + "/status/current") or {}
            return dict(
                item,
                status=str(current.get("status") or item["status"]),
                addresses=self.addresses(api, item, path) if current.get("status") == "running" else [],
            )
        if op in ("start", "shutdown", "stop", "reboot"):
            self.wait(api, node, api.request("POST", f"{path}/status/{op}"), 300)
            return dict(id=item["id"], done=op)
        if op == "resize":
            size = self.sizes(body, required=False)
            change = {k: size[k] for k in ("cores", "memory") if k in size}
            if change:
                api.request("PUT", path + "/config", change)
            if "disk" in size:
                self.grow(api, path, item["kind"], size["disk"])
            return next(g for g in self.guests(api) if g["id"] == item["id"])
        if op == "snapshots":
            found = api.request("GET", path + "/snapshot") or []
            return dict(
                snapshots=[
                    dict(
                        name=str(s.get("name")),
                        time=s.get("snaptime") or 0,
                        description=str(s.get("description") or "")[:200],
                    )
                    for s in found
                    if isinstance(s, dict) and s.get("name") != "current"
                ]
            )
        if op in ("snapshot", "rollback", "unsnapshot"):
            name = body.get("name")
            if not isinstance(name, str) or not SNAPSHOT.fullmatch(name):
                raise ValueError(
                    "Name the snapshot with letters, digits, hyphens or underscores, starting with a letter."
                )
            if op == "snapshot":
                note = str(body.get("description") or "")[:200]
                upid = api.request(
                    "POST", path + "/snapshot", dict(snapname=name, description=note or None)
                )
            elif op == "rollback":
                upid = api.request("POST", f"{path}/snapshot/{name}/rollback")
            else:
                upid = api.request("DELETE", f"{path}/snapshot/{name}")
            self.wait(api, node, upid, 900)
            return dict(id=item["id"], done=op, name=name)
        if op in ("backup", "backups"):
            store = self.cfg.get("backup")
            if not store:
                raise Refused(
                    "An administrator has to set the backup storage in Settings first."
                )
            if op == "backups":
                found = api.request(
                    "GET",
                    f"/nodes/{node}/storage/{store}/content",
                    dict(content="backup", vmid=item["id"]),
                )
                return dict(
                    backups=[
                        dict(
                            file=str(b.get("volid")),
                            time=b.get("ctime") or 0,
                            size=round((b.get("size") or 0) / 1073741824, 2),
                        )
                        for b in found or []
                        if isinstance(b, dict)
                    ]
                )
            upid = api.request(
                "POST",
                f"/nodes/{node}/vzdump",
                dict(vmid=item["id"], storage=store, mode="snapshot", compress="zstd"),
                60,
            )
            self.wait(api, node, upid, 3600)
            return dict(id=item["id"], done="backup", storage=store)
        if op == "delete":
            if body.get("confirm") != item["name"]:
                raise ValueError(
                    f"To delete guest {item['id']} for good, send its name, {item['name']}, as confirm."
                )
            current = api.request("GET", path + "/status/current") or {}
            if current.get("status") != "stopped":
                self.wait(api, node, api.request("POST", path + "/status/stop"), 300)
            upid = api.request(
                "DELETE", path, {"purge": 1, "destroy-unreferenced-disks": 1}
            )
            self.wait(api, node, upid, 900)
            return dict(id=item["id"], done="delete")
        return dict(item, registration=register(api, item, path, body))
