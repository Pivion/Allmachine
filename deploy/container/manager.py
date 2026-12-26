"""Local-only desktop controller. No HTTP listener or user-specified Docker options."""

import fcntl
import http.client
import json
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from allmachine import deploys
from allmachine.desktop_spec import (
    BRIDGE,
    BUS,
    CONTROL,
    LIMIT,
    MOUNTS,
    WORKSPACE,
    check_limits,
    read_small,
    valid_id,
)

from . import single
from .app_control import AppControl

PROJECT = "com.docker.compose.project"
SERVICE = "com.docker.compose.service"
OWNER = "lt.allmachine.project"
DESK = "lt.allmachine.desktop"
DEPLOY = "lt.allmachine.deploy"
WORKDIR = "com.docker.compose.project.working_dir"
API = "/v1.47"
PROFILE = Path("/opt/allmachine/chromium-seccomp.json")


class LocalEngine(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(35)
        self.sock.connect("/var/run/docker.sock")


def engine(method, path, body=None, *, missing=False):
    conn = LocalEngine("localhost")
    try:
        conn.request(
            method,
            API + path,
            None if body is None else json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        raw = response.read()
        if response.status == 404 and missing:
            return None
        if response.status not in (200, 201, 204, 304):
            # Keep raw engine errors and config out of the web response.
            print(
                "Docker",
                method,
                path.split("?")[0],
                response.status,
                raw[:320],
                flush=True,
            )
            raise RuntimeError(
                f"Docker returned {response.status}. Check the manager logs."
            )
        return json.loads(raw) if raw else {}
    finally:
        conn.close()


def transfer(method, path, body=None, size=0):
    """What is not JSON: an app's archive on its way in, its output on the way out."""
    conn = LocalEngine("localhost")
    try:
        headers = {}
        if body is not None:
            headers = {"Content-Type": "application/x-tar", "Content-Length": str(size)}
            conn.connect()
            # Docker answers once everything is unpacked.
            conn.sock.settimeout(300)
        conn.request(method, API + path, body and Portion(body, size), headers)
        response = conn.getresponse()
        raw = response.read(4 * 1024 * 1024)
        if response.status != 200:
            print("Docker", method, path.split("?")[0], response.status, raw[:320], flush=True)
            raise RuntimeError(
                f"Docker returned {response.status}. Check the manager logs."
            )
        return raw
    finally:
        conn.close()


class Portion:
    """The next size bytes of a stream, for a request that sends them on."""

    def __init__(self, stream, size):
        self.stream, self.left = stream, size

    def read(self, limit=65536):
        data = self.stream.read(min(limit, self.left)) if self.left else b""
        if self.left and not data:
            raise RuntimeError("The app did not arrive whole. Publish it again.")
        self.left -= len(data)
        return data


def series(labels):
    filters = json.dumps({"label": [k + "=" + v for k, v in labels.items()]})
    return engine(
        "GET", "/containers/json?" + urlencode({"all": 1, "filters": filters})
    )


def dashboards(containers):
    """The running dashboard among containers carrying its Compose service label.

    An image built by Compose carries that label, and every desktop created
    from the image inherits it. A desktop is never the dashboard, whatever
    labels its image gave it.
    """
    return [
        c
        for c in containers
        if c["State"] == "running"
        and DESK not in (c.get("Labels") or {})
        and OWNER not in (c.get("Labels") or {})
    ]


def starter(name):
    """Who asked for a deployment, as the history shows it. Only ever text."""
    if not isinstance(name, str) or len(name) > 80 or not name.isprintable():
        raise ValueError("Invalid name of who started this.")
    return ["DEPLOY_BY=" + name] if name else []


SAFE_PATH = r"/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*"


def release_runner(project, image, server, me, settings, bus, label, env, extra=()):
    """The one-off container that replaces the dashboard and manager.

    Everything comes from the installation: the host operator's settings, the
    Compose labels and the dashboard's own environment. It is the only
    container besides the manager that receives the Docker socket.
    """
    workdir = (me["Config"]["Labels"] or {}).get(WORKDIR, "")
    # Where Docker's own packages put these. The host can name other places.
    tools = [
        settings.get("SELF_DEPLOY_DOCKER") or "/usr/bin/docker",
        settings.get("SELF_DEPLOY_PLUGINS") or "/usr/libexec/docker/cli-plugins",
    ]
    for path in (workdir, *tools):
        if not re.fullmatch(SAFE_PATH, path) or ".." in path.split("/"):
            raise ValueError("Unsafe deployment path in the host settings.")
    config = dict(v.split("=", 1) for v in server["Config"]["Env"] if "=" in v)
    return dict(
        Image=image,
        User="0:0",
        Entrypoint=["/opt/allmachine/venv/bin/python", "-m", "container.self_deploy"],
        Cmd=[],
        WorkingDir="/opt/allmachine",
        Env=[
            *env,
            "DEPLOY_WORKDIR=" + workdir,
            "PROJECT_GID=" + config.get("PROJECT_GID", "1000"),
            "PYTHONUNBUFFERED=1",
        ],
        Labels={OWNER: project, DEPLOY: label},
        HostConfig=dict(
            Init=True,
            NetworkMode="bridge",
            RestartPolicy=dict(Name="no"),
            SecurityOpt=["no-new-privileges:true"],
            LogConfig=dict(Type="local", Config={"max-size": "10m", "max-file": "2"}),
            Mounts=[
                *extra,
                dict(Type="bind", Source="/var/run/docker.sock", Target="/var/run/docker.sock"),
                # Compose records these paths, so the folder keeps its host path.
                dict(Type="bind", Source=workdir, Target=workdir),
                dict(Type="bind", Source=tools[0], Target="/usr/local/bin/docker", ReadOnly=True),
                dict(
                    Type="bind",
                    Source=tools[1],
                    Target="/usr/local/lib/docker/cli-plugins",
                    ReadOnly=True,
                ),
                # Where the result is reported. A host folder in the
                # single-container layout, a volume otherwise.
                dict(Type="bind", Source=bus, Target="/run/allmachine-desktops")
                if bus.startswith("/")
                else dict(
                    Type="volume",
                    Source=bus,
                    Target="/run/allmachine-desktops",
                    VolumeOptions=dict(NoCopy=True),
                ),
            ],
        ),
    )


def updating(project, image, server, me, manifest, signature, settings, bus):
    """Install a published release. Only on a host that set SELF_UPDATE=1.

    The manifest and signature are passed through untouched. The runner
    verifies them itself against the keys in its image and takes the image
    name from the manifest, so the dashboard cannot choose what is installed.
    """
    if settings.get("SELF_UPDATE", "") != "1":
        raise ValueError(
            "Updating from the dashboard is off on this host. Set SELF_UPDATE=1 on the container."
        )
    for value, limit in ((manifest, 5600), (signature, 100)):
        if (
            not isinstance(value, str)
            or len(value) > limit
            or not re.fullmatch("[A-Za-z0-9+/]+={0,2}", value)
        ):
            raise ValueError("Invalid release information.")
    return release_runner(
        project,
        image,
        server,
        me,
        settings,
        bus,
        "update",
        ["UPDATE_MANIFEST=" + manifest, "UPDATE_SIGNATURE=" + signature],
    )


def deployment(project, image, server, me, commit, settings, bus):
    """Rebuild from a commit of the host's own checkout. Only with SELF_DEPLOY_SOURCE."""
    source = settings.get("SELF_DEPLOY_SOURCE", "")
    if not source:
        raise ValueError(
            "Redeploying from a cloud desktop is off on this host. Set SELF_DEPLOY_SOURCE on the container."
        )
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Name the full 40-character commit to deploy.")
    if not re.fullmatch(SAFE_PATH, source) or ".." in source.split("/"):
        raise ValueError("Unsafe deployment path in the host settings.")
    # The source is read through the same storage mapping the dashboard has.
    origin = next(
        (
            m
            for m in server["Mounts"]
            if re.fullmatch(
                r"/storage/(?:local|nas|extra/(?:local|nas)(?:/[a-zA-Z0-9_.-]+)?)",
                m["Destination"],
            )
            and (source + "/").startswith(m["Destination"] + "/")
        ),
        None,
    )
    if origin is None:
        raise ValueError("SELF_DEPLOY_SOURCE is not inside the dashboard's storage.")
    if origin["Type"] == "volume":
        storage = dict(
            Type="volume",
            Source=origin["Name"],
            Target=origin["Destination"],
            ReadOnly=True,
            VolumeOptions=dict(NoCopy=True),
        )
    elif origin["Type"] == "bind":
        storage = dict(
            Type="bind",
            Source=origin["Source"],
            Target=origin["Destination"],
            ReadOnly=True,
        )
    else:
        raise ValueError("Unsupported storage mapping.")
    return release_runner(
        project,
        image,
        server,
        me,
        settings,
        bus,
        commit,
        ["DEPLOY_COMMIT=" + commit, "DEPLOY_SOURCE=" + source],
        [storage],
    )


def tools_only(payload, server):
    """The deployment container for just the desktops' command.

    It reads the same commit, but gets no Docker socket, release folder or
    Docker programs: only the source, the folder desktops read the command
    from, and the one it reports to.
    """
    place = next((m for m in server["Mounts"] if m["Destination"] == WORKSPACE), None)
    if place is None or place["Type"] not in ("volume", "bind"):
        raise ValueError("Shared workspace volume missing.")
    mounts = payload["HostConfig"]["Mounts"]
    # The source is the storage that is only read. A release folder can lie
    # under /storage too, at the same path as on the host.
    keep = [
        m
        for m in mounts
        if m["Target"].startswith("/storage/") and m.get("ReadOnly") or m["Target"] == "/run/allmachine-desktops"
    ]
    keep.append(
        volume(place["Name"], WORKSPACE, NoCopy=True)
        if place["Type"] == "volume"
        else dict(Type="bind", Source=place["Source"], Target=WORKSPACE)
    )
    payload["HostConfig"]["Mounts"] = keep
    payload["HostConfig"]["NetworkMode"] = "none"
    payload["Env"].append("DEPLOY_TOOLS=1")
    return payload


def volume(source, target, **options):
    return dict(Type="volume", Source=source, Target=target, VolumeOptions=options)


def safe_mounts(server, workspace):
    out = []
    if not workspace:
        return out
    for m in server["Mounts"]:
        dest = m["Destination"]
        if dest == MOUNTS:
            if m["Type"] != "bind" or m["Propagation"] != "rshared":
                raise ValueError("Check desktop folder propagation.")
            out.append(
                dict(
                    Type="bind",
                    Source=m["Source"],
                    Target=dest,
                    BindOptions=dict(Propagation="rslave"),
                )
            )
        elif dest == WORKSPACE or re.fullmatch(
            r"/storage/(?:extra/(?:local|nas)(?:/[a-zA-Z0-9_.-]+)?|[a-zA-Z0-9_.-]+)",
            dest,
        ):
            if m["Type"] == "volume":
                item = volume(m["Name"], dest, NoCopy=True)
            elif m["Type"] == "bind":
                # The single-container layout keeps the workspace in /config.
                item = dict(Type="bind", Source=m["Source"], Target=dest)
            else:
                raise ValueError("Unsupported workspace mapping.")
            item["ReadOnly"] = dest == WORKSPACE or not m["RW"]
            out.append(item)
    if not any(m["Target"] == WORKSPACE for m in out):
        raise ValueError("Shared workspace volume missing.")
    return out


def specification(project, image, server, key, params, home, bus, profile):
    """Only operator-configured mounts, devices and the manager's own image."""
    if not valid_id(key):
        raise ValueError("Invalid desktop ID.")
    check_limits(params)
    config = dict(v.split("=", 1) for v in server["Config"]["Env"] if "=" in v)
    gpu = params["node"]
    devices = []
    if gpu:
        if not any(
            d["PathOnHost"] == d["PathInContainer"] == gpu
            for d in server["HostConfig"]["Devices"] or []
        ):
            raise ValueError("GPU is not attached to the server.")
        devices = [dict(PathOnHost=gpu, PathInContainer=gpu, CgroupPermissions="rw")]
    mounts = safe_mounts(server, params["workspace"])
    mounts.extend(
        [
            volume(home, "/home/ubuntu"),
            # A volume in the two-service layout, a host folder otherwise.
            dict(Type="bind", Source=bus + "/" + key, Target=str(BRIDGE))
            if bus.startswith("/")
            else volume(bus, str(BRIDGE), Subpath=key, NoCopy=True),
        ]
    )
    environment = dict(
        ALLMACHINE_ROLE="desktop",
        DESKTOP_ID=key,
        PROJECT_GID=config["PROJECT_GID"],
        PUBLIC_URL=config["PUBLIC_URL"],
        MACHINE_FOLDERS="1" if any(m["Target"] == MOUNTS for m in mounts) else "0",
        SHARED_WORKSPACE="1" if params["workspace"] else "0",
        DESKTOP_APPS=json.dumps(params["apps"]),
        DESKTOP_PACKAGES=json.dumps(params["packages"]),
        DESKTOP_SOFTWARE="1" if params["software"] else "0",
        DESKTOP_CONTROL=params["control"],
        ENABLE_HERMES="1" if "hermes" in params["apps"] else "0",
        GRAPHICS=json.dumps({k: params[k] for k in ("node", "render", "encode")}),
    )
    if re.fullmatch("[A-Za-z0-9_+/-]{1,64}", config.get("TZ", "")):
        environment["TZ"] = config["TZ"]  # the clock of the server, also here
    host = dict(
        Init=True,
        NetworkMode="bridge",
        RestartPolicy=dict(Name="unless-stopped"),
        ShmSize=2 * 1024**3,
        Mounts=mounts,
        Devices=devices,
        PidsLimit=4096,
        SecurityOpt=["no-new-privileges:true", "seccomp=" + profile],
        LogConfig=dict(Type="local", Config={"max-size": "10m", "max-file": "3"}),
    )
    if params["cores"]:
        host["NanoCpus"] = params["cores"] * 10**9
    if params["memory"]:
        host["Memory"] = params["memory"] * 1024**3
    return dict(
        Image=image,
        Entrypoint=["/usr/bin/python3", "-m", "container.desktop"],
        Env=[f"{k}={v}" for k, v in environment.items()],
        HostConfig=host,
        Labels={OWNER: project, DESK: key},
    )


class Controller:
    def __init__(self):
        me = engine("GET", f"/containers/{socket.gethostname()}/json")
        self.image = me["Image"]
        self.single = single.is_single(me)
        self.container = me["Name"].lstrip("/")
        # In the single-container layout everything is named after the one
        # container the installer started, whatever folder Compose ran in.
        self.project = (
            self.container
            if self.single
            else (me["Config"]["Labels"] or {}).get(PROJECT) or self.container
        )
        if not re.fullmatch("[a-z0-9][a-z0-9_-]*", self.project):
            raise ValueError("Invalid Compose project name.")
        if self.single:
            self.bus = single.config_source(me) + "/run/desktops"
            self.warnings = single.missing_hardening(me)
            if os.environ.get("DEV_ACCOUNT"):
                self.warnings.append(
                    "DEV_ACCOUNT is set: this installation has a preset administrator account and is for development and testing only"
                )
            # NFS shares that would not mount, left out until someone retries.
            self.unreachable = {}
            self.detaching = set()
            self.kick = threading.Event()
            for line in self.warnings:
                print("Warning:", line, flush=True)
        else:
            self.bus = next(
                m["Name"] for m in me["Mounts"] if m["Destination"] == str(BUS)
            )
            self.warnings = []
        self.profile = json.dumps(
            json.loads(PROFILE.read_text()), separators=(",", ":")
        )
        self.apps = AppControl(
            self.project, self.image, self.bus, BUS, engine, transfer
        )

    def dashboard(self):
        """The one running dashboard of this installation, inspected."""
        if self.single:
            found = [
                c
                for c in series({OWNER: self.project})
                if (c.get("Labels") or {}).get(single.ROLE) == "dashboard"
                and c["State"] == "running"
            ]
        else:
            found = dashboards(series({PROJECT: self.project, SERVICE: "allmachine"}))
        if len(found) != 1:
            raise RuntimeError("Expected one running Allmachine dashboard.")
        return engine("GET", "/containers/" + found[0]["Id"] + "/json")

    def shares(self):
        """NFS shares attached to this installation, from their volumes' labels."""
        filters = json.dumps({"label": [OWNER + "=" + self.project]})
        found = engine("GET", "/volumes?" + urlencode({"filters": filters}))
        result = []
        for item in found.get("Volumes") or []:
            tags = item.get("Labels") or {}
            if single.NFS in tags and item["Name"] == f"{self.project}_nfs-{tags[single.NFS]}":
                result.append(
                    dict(
                        id=tags[single.NFS],
                        volume=item["Name"],
                        server=tags.get(single.NFS + ".server", ""),
                        export=tags.get(single.NFS + ".export", ""),
                    )
                )
        return sorted(result, key=lambda item: item["id"])

    def nfs(self, request):
        """Attach or detach one NFS share. Only where the host allowed it."""
        if not self.single:
            raise ValueError("NFS shares need the single-container layout.")
        if os.environ.get("ALLOW_NFS_MOUNTS", "") != "1":
            raise ValueError(
                "Attaching NFS shares is off on this host. Set ALLOW_NFS_MOUNTS=1 on the allmachine container."
            )
        current = {item["id"]: item for item in self.shares()}
        key = request.get("id")
        if request["op"] == "nfs-attach":
            name, payload = single.share(
                self.project, key, request.get("server"), request.get("export")
            )
            if key in current:
                raise ValueError("A share with this name is already attached.")
            if len(current) >= single.SHARE_LIMIT:
                raise ValueError("Share limit reached.")
            engine("POST", "/volumes/create", payload)
            self.detaching.discard(key)
        else:
            if key not in current:
                raise ValueError("No share has this name.")
            self.detaching.add(key)
        # Every change is a reason to try unreachable shares again.
        self.unreachable.clear()
        self.kick.set()
        return {}

    def reachable(self, item):
        """Whether a share mounts, tried in a throwaway container that gives up quickly."""
        volume, payload = single.probe(
            self.project, item["id"], item["server"], item["export"]
        )
        box = f"{self.project}-nfs-probe-{item['id']}"

        def clear():
            for path in ("/containers/" + box + "?force=1", "/volumes/" + volume):
                try:
                    engine("DELETE", path, missing=True)
                except (RuntimeError, OSError):
                    pass  # Still held by Docker. Cleared before the next try.

        clear()
        try:
            engine("POST", "/volumes/create", payload)
            new = engine(
                "POST",
                "/containers/create?name=" + box,
                dict(
                    Image=self.image,
                    Entrypoint=["/bin/true"],
                    Cmd=[],
                    Labels={OWNER: self.project, single.ROLE: "probe"},
                    HostConfig=dict(
                        NetworkMode="none",
                        Mounts=[
                            dict(
                                Type="volume",
                                Source=volume,
                                Target="/mnt",
                                ReadOnly=True,
                                VolumeOptions=dict(NoCopy=True),
                            )
                        ],
                    ),
                ),
            )["Id"]
            engine("POST", "/containers/" + new + "/start")
            return True
        except (RuntimeError, OSError):
            return False
        finally:
            clear()

    def usable(self, item, tried):
        """Probe one share once per look, remembering failures for five minutes."""
        key = item["id"]
        if key in tried:
            return tried[key]
        failed = self.unreachable.get(key)
        if failed is not None and time.monotonic() - failed < 300:
            tried[key] = False
        else:
            tried[key] = self.reachable(item)
            if tried[key]:
                self.unreachable.pop(key, None)
            else:
                if failed is None:
                    print("NFS share could not be mounted:", key, flush=True)
                self.unreachable[key] = time.monotonic()
        return tried[key]

    def ensure_dashboard(self):
        """Create, replace or start the dashboard so it matches this installation."""
        me = engine("GET", f"/containers/{socket.gethostname()}/json")
        current = [
            c
            for c in series({OWNER: self.project})
            if (c.get("Labels") or {}).get(single.ROLE) == "dashboard"
        ]
        mounted = {
            m.get("Name")
            for c in current
            if c["State"] == "running"
            for m in c.get("Mounts") or []
        }
        shares = [s for s in self.shares() if s["id"] not in self.detaching]
        tried = {}
        # A share the running dashboard already has is kept. Any other is
        # tried first, so the dashboard never waits on an unreachable NAS.
        attached = [
            (s["id"], s["volume"])
            for s in shares
            if s["volume"] in mounted or self.usable(s, tried)
        ]

        def describe():
            return single.dashboard(
                self.project, self.image, me, self.container, attached
            )

        name, payload, network = describe()
        mark = payload["Labels"][single.SPEC]
        keep = None
        for item in current:
            same = (
                item["Labels"].get(single.SPEC) == mark
                and item["ImageID"] == self.image
                and keep is None
            )
            if same:
                keep = item
        if keep is None:
            # A new dashboard mounts every share afresh: try them all first.
            by_id = {s["id"]: s for s in shares}
            attached = [
                (key, volume)
                for key, volume in attached
                if self.usable(by_id[key], tried)
            ]
            name, payload, network = describe()
        for item in current:
            if item is keep:
                continue
            # Settings, shares or the image changed. The data lives in /config.
            if item["State"] not in ("created", "exited", "dead"):
                engine("POST", "/containers/" + item["Id"] + "/stop?t=15")
            engine("DELETE", "/containers/" + item["Id"])
        if keep is None:
            source = single.config_source(me)
            for folder, _, _ in single.LAYOUT:
                (CONFIG / folder).mkdir(parents=True, exist_ok=True)
            # Local projects belong to the desktop account and the project
            # group, with new folders inheriting the group.
            projects = CONFIG / "projects"
            if projects.stat().st_uid == 0:
                projects.chmod(0o2770)
                os.chown(projects, 1000, int(single.settings(me)["gid"]))
            if any(m.get("BindOptions") for m in payload["HostConfig"]["Mounts"]):
                (CONFIG / single.FOLDERS).mkdir(exist_ok=True)
            new = engine("POST", "/containers/create?name=" + name, payload)["Id"]
            if network:
                engine(
                    "POST",
                    "/networks/" + network + "/connect",
                    dict(Container=new, EndpointConfig=dict(Aliases=[self.container])),
                )
            engine("POST", "/containers/" + new + "/start")
            print("Dashboard started from", source, flush=True)
        elif keep["State"] != "running":
            engine("POST", "/containers/" + keep["Id"] + "/start")
        # A detached share's volume goes once nothing uses it any more.
        for item in self.shares():
            if item["id"] in self.detaching:
                try:
                    engine("DELETE", "/volumes/" + item["volume"])
                    self.detaching.discard(item["id"])
                except (RuntimeError, OSError):
                    pass  # A cloud desktop still has it. Tried again later.

    def supervise(self):
        """Keep the dashboard present. Errors are reported and tried again."""
        last = ""
        while True:
            try:
                self.ensure_dashboard()
                last = ""
            except Exception as exc:
                text = type(exc).__name__ + ": " + str(exc)[:200]
                if text != last:
                    print("Dashboard not started.", text, flush=True)
                last = text
            # A storage change asks for an immediate look, after a moment for
            # the dashboard to answer the request that caused it.
            if self.kick.wait(15):
                self.kick.clear()
                time.sleep(2)

    def owned(self):
        result = {}
        for obj in series({OWNER: self.project}):
            key = obj["Labels"].get(DESK)
            if valid_id(key) and "/" + self.name(key) in obj["Names"]:
                result[key] = obj
        return result

    def name(self, key):
        return f"{self.project}-desktop-{key}"

    def home(self, key, *, create=True):
        if not valid_id(key):
            raise ValueError("Invalid desktop ID.")
        name = self.project + ("_agent-home" if key == "main" else "_home-" + key)
        current = engine("GET", "/volumes/" + name, missing=True)
        if current is None:
            if not create:
                return None
            current = engine(
                "POST",
                "/volumes/create",
                dict(
                    Name=name, Driver="local", Labels={OWNER: self.project, DESK: key}
                ),
            )
        tags = current.get("Labels") or {}
        migrated = (
            key == "main"
            and tags.get(PROJECT) == self.project
            and tags.get("com.docker.compose.volume") == "agent-home"
        )
        if (
            current["Driver"] != "local"
            or current.get("Options")
            or not (
                migrated or (tags.get(OWNER) == self.project and tags.get(DESK) == key)
            )
        ):
            raise ValueError("Desktop home volume belongs to another installation.")
        return name

    def remove_desktop(self, key):
        # Remove only the container with our project, ID and canonical name.
        # Never pass Docker's volume removal flag, including on partial retries.
        old = self.owned().get(key)
        if old is not None:
            path = "/containers/" + old["Id"]
            if old["State"] not in ("created", "exited", "dead"):
                engine("POST", path + "/stop?t=10")
            engine("DELETE", path)
        directory = BUS / key
        if directory.is_dir() and not directory.is_symlink():
            for child in (
                "password",
                "selkies.sock",
                "graphics-status.json",
                "install.txt",
                "install.tmp",
                "packages.json",
                "packages.json.tmp",
                "control.sock",
            ):
                (directory / child).unlink(missing_ok=True)
            try:
                (directory / "deploying").rmdir()
            except OSError:
                pass
            try:
                directory.rmdir()
            except OSError:
                # A nonempty directory is never recursively deleted.
                pass
        return {}

    def spec(self, key, params):
        server = self.dashboard()
        folder = BUS / key
        folder.mkdir(exist_ok=True, mode=0o711)
        if folder.is_symlink() or folder.stat().st_uid != 0:
            raise ValueError("Unsafe desktop socket directory.")
        folder.chmod(0o711)
        return specification(
            self.project,
            self.image,
            server,
            key,
            params,
            self.home(key),
            self.bus,
            self.profile,
        )

    def release(self, build, by="", replaces=True):
        """Start the one release container. build receives the dashboard and this container."""
        named = starter(by)
        me = engine("GET", f"/containers/{socket.gethostname()}/json")
        server = self.dashboard()
        payload = build(server, me)
        payload["Env"] += named
        if self.single and replaces:
            # One container to replace: this one. The runner rebuilds the image
            # this container was started from, under the same name, and asks
            # Compose to start it again. The new manager replaces the dashboard.
            name = me["Config"]["Image"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,200}", name) or "@" in name:
                raise ValueError("This container was not started from a named image.")
            payload["Env"] += [
                "DEPLOY_SINGLE=1",
                "DEPLOY_IMAGE=" + name,
                "DEPLOY_DASHBOARD=" + self.container + "-dashboard",
            ]
            payload["HostConfig"]["Mounts"].append(
                dict(Type="bind", Source=single.config_source(me), Target="/config")
            )
        for old in series({OWNER: self.project}):
            if DEPLOY not in (old.get("Labels") or {}):
                continue
            if old["State"] in ("running", "created", "restarting"):
                raise ValueError("A deployment is already running.")
            engine("DELETE", "/containers/" + old["Id"])
        remember(deploys.settle, BUS)
        (BUS / "deploy.json").unlink(missing_ok=True)
        name = self.project + "-deploy"
        new = engine("POST", "/containers/create?name=" + name, payload)["Id"]
        engine("POST", "/containers/" + new + "/start")
        return {}

    def deploy(self, commit, by="", tools=False):
        def build(server, me):
            made = deployment(self.project, self.image, server, me, commit, os.environ, self.bus)
            return tools_only(made, server) if tools else made

        result = self.release(build, by, replaces=not tools)
        print("Deployment started for", commit, flush=True)
        return result

    def update(self, manifest, signature, by=""):
        result = self.release(
            lambda server, me: updating(
                self.project,
                self.image,
                server,
                me,
                manifest,
                signature,
                os.environ,
                self.bus,
            ),
            by,
        )
        print("Update started", flush=True)
        return result

    def perform(self, request, stream=None):
        if not isinstance(request, dict):
            raise ValueError("Invalid desktop request.")
        if str(request.get("op")).startswith("app-"):
            return self.apps.perform(request, stream)
        if request.get("op") == "deploy" and set(request) - {"by", "tools"} == {"op", "commit"}:
            if request.get("tools", False) not in (True, False):
                raise ValueError("Invalid deployment request.")
            return self.deploy(request["commit"], request.get("by", ""), request.get("tools", False))
        if request.get("op") == "update" and set(request) - {"by"} == {
            "op",
            "manifest",
            "signature",
        }:
            return self.update(request["manifest"], request["signature"], request.get("by", ""))
        if request == {"op": "abilities"}:
            # What the host operator switched on, for the dashboard to explain.
            result = dict(
                update=os.environ.get("SELF_UPDATE", "") == "1",
                deploy=bool(os.environ.get("SELF_DEPLOY_SOURCE", "")),
                # This manager changes CPU and memory limits of a desktop in place.
                limits=True,
                # It runs cloud apps.
                apps=True,
                # It takes who started a deployment, for the history.
                history=True,
                # It publishes the desktops' command of a commit by itself.
                tools=True,
                single=self.single,
                warnings=self.warnings,
                nfs=self.single and os.environ.get("ALLOW_NFS_MOUNTS", "") == "1",
                shares=[],
            )
            if self.single:
                result["shares"] = [
                    dict(
                        id=item["id"],
                        server=item["server"],
                        export=item["export"],
                        state="detaching"
                        if item["id"] in self.detaching
                        else "unreachable"
                        if item["id"] in self.unreachable
                        else "attached",
                    )
                    for item in self.shares()
                ]
            return result
        if request.get("op") in ("nfs-attach", "nfs-detach") and set(request) <= {
            "op",
            "id",
            "server",
            "export",
        }:
            return self.nfs(request)
        if request == {"op": "list"}:
            return {
                k: dict(
                    state=item["State"],
                    health=(
                        "healthy"
                        if "(healthy)" in item["Status"]
                        else "unhealthy"
                        if "(unhealthy)" in item["Status"]
                        else "starting"
                    ),
                    outdated=item["ImageID"] != self.image,
                )
                for k, item in self.owned().items()
            }
        key = request.get("id")
        op = request.get("op")
        if valid_id(key) and set(request) == {"op", "id"}:
            if op == "delete":
                return self.remove_desktop(key)
            if op == "purge":
                if key in self.owned():
                    raise ValueError(
                        "Delete the desktop before removing its saved home."
                    )
                # Exact local volume name and ownership labels, never a path
                # supplied by the caller. Docker refuses any attached volume.
                name = self.home(key, create=False)
                if name:
                    engine("DELETE", "/volumes/" + name)
                return {}
        if (
            not valid_id(key)
            or op
            not in ("start", "stop", "restart", "apply", "restore", "update-apps", "limits")
            or set(request) != {"op", "id", "options"}
        ):
            raise ValueError("Unsupported desktop operation.")
        params = check_limits(request["options"])
        existing = self.owned()
        old = existing.get(key)
        if op == "restore":
            if old or not self.home(key, create=False):
                raise ValueError("Saved desktop home unavailable or already attached.")
        if not old and len(existing) >= LIMIT:
            raise ValueError("Desktop limit reached.")
        name = self.name(key)
        if op == "limits":
            # CPU and memory limits change on the container as it runs. A
            # limit of 0 would leave the old one in place, so the dashboard
            # recreates the desktop to take a limit away.
            limits = {}
            if params["cores"]:
                limits["NanoCpus"] = params["cores"] * 10**9
            if params["memory"]:
                limits["Memory"] = params["memory"] * 1024**3
                # Docker's own default at creation, and required alongside.
                limits["MemorySwap"] = 2 * limits["Memory"]
            if old and limits:
                engine("POST", "/containers/" + old["Id"] + "/update", limits)
            return {}
        if old:
            path = "/containers/" + old["Id"]
            if op not in ("apply", "update-apps"):
                engine("POST", path + "/" + op)
                return {}
        elif op == "stop":
            return {}
        payload = self.spec(key, params)
        if op == "update-apps":
            payload["Env"].append("DESKTOP_UPDATE_APPS=1")
        if old:
            engine("POST", path + "/stop?t=10")
            engine("POST", path + "/rename?name=" + name + "-previous")
        new = None
        try:
            progress = BUS / key / "install.txt"
            progress.unlink(missing_ok=True)
            # The new container reports its package list itself. A list left by
            # the previous one must not be read back as a change made inside it.
            (BUS / key / "packages.json").unlink(missing_ok=True)
            new = engine("POST", "/containers/create?name=" + name, payload)["Id"]
            engine("POST", "/containers/" + new + "/start")
            for _ in range(840):
                state = engine("GET", "/containers/" + new + "/json")["State"]
                if state.get("Health", {}).get("Status") == "healthy":
                    break
                try:
                    note = read_small(progress, 600)
                except OSError:
                    note = ""
                if note.startswith("Failed"):
                    raise RuntimeError(note[:145])
                if not state["Running"] or state.get("Restarting"):
                    raise RuntimeError(
                        "Desktop startup failed. Check the manager logs."
                    )
                time.sleep(1)
            else:
                raise RuntimeError("Desktop readiness timed out.")
        except Exception:
            if new:
                engine("DELETE", "/containers/" + new + "?force=1")
            if old:
                engine("POST", path + "/rename?name=" + name)
                if old["State"] == "running":
                    engine("POST", path + "/start")
            raise
        if old:
            engine("DELETE", path)
        return {}


CONFIG = Path(single.CONFIG)


def layout():
    """Use the folders under /config when this is a single-container installation."""
    global BUS, CONTROL
    me = engine("GET", f"/containers/{socket.gethostname()}/json")
    if not single.is_single(me):
        return
    single.config_source(me)
    BUS = CONFIG / "run" / "desktops"
    CONTROL = CONFIG / "run" / "control" / "manager.sock"
    for path in (BUS, CONTROL.parent):
        path.mkdir(parents=True, exist_ok=True)
        os.chown(path, 0, 0)
        path.chmod(0o755)


def remember(change, *args):
    """Change the history of deployments. Nothing depends on it."""
    try:
        change(*args)
    except Exception as exc:
        print("The history of deployments was not written:", type(exc).__name__, flush=True)


def serve():
    controller = Controller()
    if controller.single:
        # Deployments from before the history left their backups.
        remember(deploys.seed, BUS, CONFIG / "backups", "backups/")
        threading.Thread(target=controller.supervise, daemon=True).start()
    with socket.socket(socket.AF_UNIX) as server:
        CONTROL.unlink(missing_ok=True)
        server.bind(str(CONTROL))
        CONTROL.chmod(0o600)
        os.chown(CONTROL, 19001, 19001)
        server.listen(20)
        print("Desktop manager ready", flush=True)
        while True:
            peer, _ = server.accept()
            with peer:
                _, uid, _ = struct.unpack(
                    "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
                if uid != 19001:
                    continue
                try:
                    peer.settimeout(5)
                    stream = peer.makefile("rb")
                    raw = stream.readline(8193)
                    if len(raw) > 8192:
                        continue
                    # An app's archive follows its request on the same connection.
                    peer.settimeout(60)
                    result = {"result": controller.perform(json.loads(raw), stream)}
                except (ValueError, RuntimeError) as exc:
                    result = {"error": str(exc)[:155]}
                except Exception as exc:
                    print("Controller error", type(exc).__name__, flush=True)
                    result = {
                        "error": "Desktop controller unavailable. Check manager logs."
                    }
                try:
                    peer.sendall(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass


if __name__ == "__main__":
    layout()
    with open(CONTROL.parent / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        serve()
