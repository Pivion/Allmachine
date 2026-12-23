"""The manager's part of cloud apps: their containers and volumes.

An app's container is described here and nowhere else. The dashboard names an
app and a version; it cannot pass an image, a command, a path or any Docker
option. The app's code goes into a volume through Docker's own archive call,
by way of a container that has nothing but that volume and is never started.
No path on the host comes from an app or from a folder the dashboard writes.
"""

import json
import re
import time
from urllib.parse import urlencode

from allmachine.app_spec import CORES, FILES, LIMIT, MEMORY, UNPACKED, valid_app

OWNER = "lt.allmachine.project"
APP = "lt.allmachine.app"
VERSION = "lt.allmachine.app.version"
BRIDGE = "/run/allmachine-app"
OUTPUT = 12000  # characters of an app's output that are passed on
FIELDS = {
    "app-list": set(),
    "app-install": {"id", "version", "size"},
    "app-start": {"id", "version"},
    "app-stop": {"id"},
    "app-prune": {"id", "keep"},
    "app-remove": {"id"},
    "app-logs": {"id"},
}


def number(value):
    return type(value) is int and 0 < value < 10**6


def readable(raw):
    """The text in Docker's log stream, without its frames and control characters."""
    text = b""
    while len(raw) >= 8:
        size = int.from_bytes(raw[4:8], "big")
        text, raw = text + raw[8 : 8 + size], raw[8 + size :]
    text = text.decode("utf-8", "replace")
    return re.sub(r"[^\n\t -~\u00a0-\ud7ff\ue000-\uffff]", "", text)[-OUTPUT:]


class AppControl:
    def __init__(
        self, project, image, bus, folder, engine, transfer, owner=0, wait=60, pause=1
    ):
        self.project, self.image = project, image
        # Where the apps' sockets are: a host folder or a volume, and here.
        self.bus, self.folder = bus, folder
        self.engine, self.transfer = engine, transfer
        self.owner, self.wait, self.pause = owner, wait, pause
        self.failed = {}  # what a version said that did not start

    def name(self, key):
        return f"{self.project}-app-{key}"

    def labels(self, key, **more):
        return {OWNER: self.project, APP: key, **more}

    def owned(self):
        filters = json.dumps({"label": [OWNER + "=" + self.project]})
        found = self.engine(
            "GET", "/containers/json?" + urlencode({"all": 1, "filters": filters})
        )
        result = {}
        for item in found:
            key = (item.get("Labels") or {}).get(APP)
            if valid_app(key) and "/" + self.name(key) in item["Names"]:
                result[key] = item
        return result

    def drop(self, ref):
        self.engine("DELETE", "/containers/" + ref + "?force=1", missing=True)

    def volume(self, key, part, *, create=False):
        """The name of one of an app's volumes, once it is known to be the app's."""
        name = f"{self.project}_app-{key}-{part}"
        item = self.engine("GET", "/volumes/" + name, missing=True)
        if item is None:
            if not create:
                return None
            item = self.engine(
                "POST",
                "/volumes/create",
                dict(Name=name, Driver="local", Labels=self.labels(key)),
            )
        tags = item.get("Labels") or {}
        if (
            item.get("Driver") != "local"
            or item.get("Options")
            or tags.get(OWNER) != self.project
            or tags.get(APP) != key
        ):
            raise ValueError("A volume of this app belongs to another installation.")
        return name

    def install(self, key, version, size, stream):
        part = f"v{version}"
        box = self.name(key) + "-load"
        self.drop(box)
        if old := self.volume(key, part):
            # Left by an attempt that was cut off.
            self.engine("DELETE", "/volumes/" + old)
        name = self.volume(key, part, create=True)
        try:
            self.engine(
                "POST",
                "/containers/create?name=" + box,
                dict(
                    Image=self.image,
                    Entrypoint=["/bin/true"],
                    Cmd=[],
                    Labels=self.labels(key),
                    HostConfig=dict(
                        NetworkMode="none",
                        Mounts=[dict(Type="volume", Source=name, Target="/app")],
                    ),
                ),
            )
            self.transfer("PUT", f"/containers/{box}/archive?path=/app", stream, size)
        except Exception:
            self.drop(box)
            self.engine("DELETE", "/volumes/" + name, missing=True)
            raise
        self.drop(box)

    def specification(self, key, version, code, data):
        memory = MEMORY * 1024**2
        return dict(
            Image=self.image,
            User="0:0",
            Entrypoint=["/usr/bin/python3", "-m", "container.app_host"],
            Cmd=[],
            WorkingDir="/opt/allmachine",
            Env=["ALLMACHINE_ROLE=app", "PYTHONUNBUFFERED=1", "PYTHONDONTWRITEBYTECODE=1"],
            Labels=self.labels(key, **{VERSION: str(version)}),
            Healthcheck=dict(
                Test=["CMD", "/usr/bin/python3", "-m", "container.app_host", "--check"],
                Interval=20 * 10**9,
                Timeout=5 * 10**9,
                Retries=3,
                StartPeriod=60 * 10**9,
                StartInterval=10**9,
            ),
            HostConfig=dict(
                Init=True,
                NetworkMode="none",
                ReadonlyRootfs=True,
                Tmpfs={"/tmp": "rw,nosuid,nodev,size=64m,mode=1777"},
                RestartPolicy=dict(Name="unless-stopped"),
                CapDrop=["ALL"],
                # For app_host only: it gives the data and the sockets to
                # their users, starts the app as an ordinary one and ends it.
                CapAdd=["CHOWN", "SETUID", "SETGID", "KILL"],
                SecurityOpt=["no-new-privileges:true"],
                PidsLimit=256,
                NanoCpus=int(CORES * 10**9),
                Memory=memory,
                MemorySwap=memory,
                LogConfig=dict(Type="local", Config={"max-size": "5m", "max-file": "2"}),
                Mounts=[
                    dict(
                        Type="volume", Source=code, Target="/app", ReadOnly=True,
                        VolumeOptions=dict(NoCopy=True),
                    ),
                    dict(
                        Type="volume", Source=data, Target="/data",
                        VolumeOptions=dict(NoCopy=True),
                    ),
                    dict(Type="bind", Source=self.bus + "/" + key, Target=BRIDGE)
                    if self.bus.startswith("/")
                    else dict(
                        Type="volume", Source=self.bus, Target=BRIDGE,
                        VolumeOptions=dict(Subpath=key, NoCopy=True),
                    ),
                ],
            ),
        )  # fmt: skip

    def ready(self, ref):
        """Wait until the app answers on its port. Otherwise say why it does not."""
        until = time.monotonic() + self.wait
        while time.monotonic() < until:
            item = self.engine("GET", "/containers/" + ref + "/json")
            state = item["State"]
            if state.get("Health", {}).get("Status") == "healthy":
                return
            if not state["Running"] or state.get("Restarting") or item.get("RestartCount"):
                raise RuntimeError("The app ended right after it started. See its output.")
            time.sleep(self.pause)
        raise RuntimeError("The app did not answer on its port in time. See its output.")

    def output(self, ref):
        return readable(
            self.transfer("GET", f"/containers/{ref}/logs?stdout=1&stderr=1&tail=200")
        )

    def start(self, key, version):
        code = self.volume(key, f"v{version}")
        if not code:
            raise ValueError("This version of the app is not there any more.")
        data = self.volume(key, "data", create=True)
        existing = self.owned()
        old = existing.get(key)
        if not old and len(existing) >= LIMIT:
            raise ValueError("App limit reached.")
        folder = self.folder / key
        folder.mkdir(exist_ok=True, mode=0o711)
        if folder.is_symlink() or folder.stat().st_uid != self.owner:
            raise ValueError("Unsafe app socket directory.")
        folder.chmod(0o711)
        name = self.name(key)
        same = (
            old
            and old["Labels"].get(VERSION) == str(version)
            and old["ImageID"] == self.image
        )
        if same:
            new = old["Id"]
            if old["State"] == "running":
                return
        elif old:
            self.drop(name + "-previous")
            self.engine("POST", "/containers/" + old["Id"] + "/stop?t=10")
            self.engine("POST", "/containers/" + old["Id"] + "/rename?name=" + name + "-previous")
        try:
            if not same:
                new = None
                new = self.engine(
                    "POST",
                    "/containers/create?name=" + name,
                    self.specification(key, version, code, data),
                )["Id"]
            self.engine("POST", "/containers/" + new + "/start")
            self.ready(new)
        except Exception:
            if new:
                self.failed[key] = self.output(new)
                if same:
                    self.engine("POST", "/containers/" + new + "/stop?t=5")
                else:
                    self.drop(new)
            if old and not same:
                self.engine("POST", "/containers/" + old["Id"] + "/rename?name=" + name)
                if old["State"] == "running":
                    self.engine("POST", "/containers/" + old["Id"] + "/start")
            raise
        self.failed.pop(key, None)
        if old and not same:
            self.engine("DELETE", "/containers/" + old["Id"])

    def volumes(self, key):
        filters = json.dumps({"label": [f"{OWNER}={self.project}", f"{APP}={key}"]})
        found = self.engine("GET", "/volumes?" + urlencode({"filters": filters}))
        prefix = f"{self.project}_app-{key}-"
        for item in found.get("Volumes") or []:
            tags = item.get("Labels") or {}
            if (
                item["Name"].startswith(prefix)
                and tags.get(OWNER) == self.project
                and tags.get(APP) == key
            ):
                yield item["Name"], item["Name"][len(prefix) :]

    def remove(self, key):
        name = self.name(key)
        for ref in (name, name + "-previous", name + "-load"):
            self.drop(ref)
        for volume, _ in list(self.volumes(key)):
            self.engine("DELETE", "/volumes/" + volume)
        self.failed.pop(key, None)
        folder = self.folder / key
        if folder.is_dir() and not folder.is_symlink():
            for child in ("web.sock", "api.sock"):
                (folder / child).unlink(missing_ok=True)
            try:
                folder.rmdir()
            except OSError:
                pass  # Never emptied recursively.

    def perform(self, request, stream=None):
        op = request.get("op")
        fields = FIELDS.get(op)
        key = request.get("id")
        if (
            fields is None
            or set(request) != {"op", *fields}
            or ("id" in fields and not valid_app(key))
            or ("version" in fields and not number(request["version"]))
        ):
            raise ValueError("Unsupported app operation.")
        if op == "app-list":
            return {
                key: dict(
                    state=item["State"],
                    health="healthy"
                    if "(healthy)" in item["Status"]
                    else "unhealthy"
                    if "(unhealthy)" in item["Status"]
                    else "starting",
                    version=int(item["Labels"].get(VERSION, 0)),
                    outdated=item["ImageID"] != self.image,
                )
                for key, item in self.owned().items()
            }
        if op == "app-install":
            size = request["size"]
            if type(size) is not int or not 0 < size <= UNPACKED + FILES * 2048:
                raise ValueError("The app is too large.")
            self.install(key, request["version"], size, stream)
        elif op == "app-start":
            self.start(key, request["version"])
        elif op == "app-stop":
            if old := self.owned().get(key):
                self.engine("POST", "/containers/" + old["Id"] + "/stop?t=10")
        elif op == "app-prune":
            keep = request["keep"]
            if not isinstance(keep, list) or not all(map(number, keep)):
                raise ValueError("Unsupported app operation.")
            for volume, part in list(self.volumes(key)):
                if re.fullmatch(r"v[0-9]+", part) and int(part[1:]) not in keep:
                    self.engine("DELETE", "/volumes/" + volume)
        elif op == "app-remove":
            self.remove(key)
        elif op == "app-logs":
            old = self.owned().get(key)
            return dict(
                text=self.output(old["Id"]) if old else "",
                failed=self.failed.get(key, ""),
            )
        return {}
