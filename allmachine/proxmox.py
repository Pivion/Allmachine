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
from urllib.parse import quote, urlencode, urlsplit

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
)
LIMITS = dict(guests=16, cores=8, memory=16384, disk=200)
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

    def request(self, method, path, params=None, timeout=30):
        """Call one API path. Returns the reply's data. Lists become repeated keys."""
        query = urlencode(
            {k: v for k, v in (params or {}).items() if v is not None}, doseq=True
        )
        target = "/api2/json" + path
        body = None
        headers = {"Authorization": f"PVEAPIToken={self.token}={self.secret}"}
        if method in ("GET", "DELETE"):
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


class Proxmox:
    def __init__(self, folder, connect=Connection):
        self.path = Path(folder) / "proxmox.json"
        self.connect = connect
        self.lock = threading.Lock()
        self.creating = threading.Lock()
        try:
            self.config = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.config = {}
        self.config.setdefault("grants", {})

    # Settings, for administrators on the dashboard.

    def save(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(self.config, out)
        tmp.replace(self.path)

    def public(self):
        """Everything about the connection except the token's secret."""
        cfg = self.config
        return dict(
            connected=bool(cfg.get("url")),
            url=cfg.get("url", ""),
            token=cfg.get("token", ""),
            fingerprint=cfg.get("fingerprint", ""),
            pool=cfg.get("pool", ""),
            storage=cfg.get("storage", ""),
            backup=cfg.get("backup", ""),
            bridge=cfg.get("bridge", "vmbr0"),
            limits={k: cfg.get("limits", {}).get(k, v) for k, v in LIMITS.items()},
            grants={k: list(v) for k, v in cfg["grants"].items()},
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
        """Connect, change or forget the Proxmox host. Returns the public settings."""
        if body.get("op") == "disconnect":
            with self.lock:
                self.config = dict(grants={})
                self.save()
            return self.public()
        url = body.get("url")
        host, port = address(url)
        url = f"https://{host}:{port}"
        token = body.get("token")
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise ValueError("Enter the API token ID as user@realm!name.")
        secret = body.get("secret") or (
            self.config.get("secret")
            if (self.config.get("url"), self.config.get("token")) == (url, token)
            else ""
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
            self.config.update(
                url=url,
                token=token,
                secret=secret,
                fingerprint=fingerprint,
                limits=limits,
                **names,
            )
            self.save()
        return dict(self.public(), version=str((version or {}).get("version", ""))[:32])

    def grant(self, body, desktops):
        """Set what one cloud desktop may do. An empty list takes it all away."""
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
                self.config["grants"][key] = [p for p in PERMISSIONS if p in wanted]
            else:
                self.config["grants"].pop(key, None)
            self.save()
        return self.public()

    def raises(self, body):
        """Whether a grant gives a desktop something it does not have yet."""
        held = set(self.config["grants"].get(body.get("desktop"), []))
        wanted = body.get("permissions")
        return isinstance(wanted, list) and bool({p for p in wanted if isinstance(p, str)} - held)

    def grants(self, key):
        return list(self.config["grants"].get(key, []))

    def forget(self, key):
        with self.lock:
            if self.config["grants"].pop(key, None) is not None:
                self.save()

    # The API, for a desktop or an administrator.

    def api(self):
        cfg = self.config
        if not cfg.get("url"):
            raise Refused("No Proxmox host is connected. An administrator connects one in Settings.")
        return self.connect(cfg["url"], cfg["token"], cfg["secret"], cfg.get("fingerprint", ""))

    def limit(self, name):
        return self.config.get("limits", {}).get(name, LIMITS[name])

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
        images = []
        for node in api.request("GET", "/nodes") or []:
            name = node.get("node") if isinstance(node, dict) else None
            if not label(str(name or "")) or node.get("status") != "online":
                continue
            for store in api.request("GET", f"/nodes/{name}/storage", dict(content="vztmpl")) or []:
                if not isinstance(store, dict) or not STORAGE.fullmatch(str(store.get("storage"))):
                    continue
                for item in (
                    api.request(
                        "GET",
                        f"/nodes/{name}/storage/{store['storage']}/content",
                        dict(content="vztmpl"),
                    )
                    or []
                ):
                    if isinstance(item, dict) and isinstance(item.get("volid"), str):
                        images.append(dict(node=name, image=item["volid"]))
        return dict(templates=result, container_images=images)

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
        cfg = self.config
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
            elif kind == "ct" and isinstance(source, str) and re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_.-]{0,99}:vztmpl/[A-Za-z0-9_.+-]{1,200}", source
            ):
                node = body.get("node")
                if not label(node) or not any(
                    n.get("node") == node for n in api.request("GET", "/nodes") or []
                ):
                    raise ValueError("Name the node to create the container on.")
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
                    "Name a template by its number, or a container image as storage:vztmpl/file. See the templates list."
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

    def perform(self, body, allowed, register=None):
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
        ).get(op)
        if not needs:
            raise ValueError("Unknown Proxmox action.")
        if needs not in allowed:
            raise Refused(
                f"This needs the Proxmox permission “{needs}” ({PERMISSIONS[needs]}). An administrator grants it in Settings → Proxmox."
            )
        api = self.api()
        if op == "status":
            return self.status(api)
        if op == "list":
            return dict(guests=self.guests(api))
        if op == "templates":
            return self.templates(api)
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
            store = self.config.get("backup")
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
