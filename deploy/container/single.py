"""The single-container layout: the manager creates the dashboard itself.

The person installing Allmachine starts one container, the manager, with one
data folder at /config and a few environment variables. Everything else is
derived here: where the dashboard keeps its data, which ports it listens on,
which storage, devices and network it gets. Nothing in this module talks to
Docker; it only turns the manager's own container description into the
description of the dashboard container.
"""

import hashlib
import json
import re

from allmachine.app_spec import app_pattern

CONFIG = "/config"
ROLE = "lt.allmachine.role"
SPEC = "lt.allmachine.spec"
SAFE_PATH = r"/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*"
# Any folder the installer maps under /storage, except the one kept in /config.
STORAGE = r"/storage/(?!local$)(?:extra/(?:local|nas)(?:/[a-zA-Z0-9_.-]+)?|[a-zA-Z0-9_.-]+)"
ADDRESS = r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}"
# Hardening the published compose file gives the manager. Its absence is
# reported, never silently accepted: this is the container with the socket.
EXPECTED = (
    "The manager has network access. Add: network_mode: none",
    "The manager's filesystem is writable. Add: read_only: true",
    "The manager keeps Docker's default capabilities. Add: cap_drop: [ALL] and cap_add: [CHOWN, DAC_OVERRIDE]",
    "The manager may gain privileges. Add: security_opt: [no-new-privileges:true]",
)


NFS = "lt.allmachine.nfs"
SHARE_LIMIT = 8


def share(project, key, server, export):
    """The Docker volume for one NFS share. Returns (volume name, payload).

    Only a server and an export path are accepted, both strictly shaped, and
    the mount options are fixed here. Nothing else reaches Docker.
    """
    if not isinstance(key, str) or not re.fullmatch("[a-z0-9][a-z0-9-]{0,30}", key):
        raise ValueError("Name the share with lowercase letters, digits and hyphens.")
    host = r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
    if not isinstance(server, str) or not re.fullmatch(host, server) or ".." in server:
        raise ValueError("Enter the NAS hostname or IPv4 address.")
    if (
        not isinstance(export, str)
        or not re.fullmatch(SAFE_PATH, export)
        or ".." in export.split("/")
        or len(export) > 512
    ):
        raise ValueError("Enter the export path, such as /tank/projects.")
    name = f"{project}_nfs-{key}"
    return name, dict(
        Name=name,
        Driver="local",
        DriverOpts=dict(
            type="nfs", o=f"addr={server},nfsvers=4,rw,hard,nosuid,nodev", device=":" + export
        ),
        Labels={
            "lt.allmachine.project": project,
            NFS: key,
            NFS + ".server": server,
            NFS + ".export": export,
        },
    )


def probe(project, key, server, export):
    """A short-lived volume for testing that a share mounts. Returns (name, payload).

    Docker mounts a share when a container using it starts, and with the
    options a real share uses it waits on an unreachable server for a very
    long time, holding that container. This volume mounts read-only and gives
    up after a few seconds, so reachability is tried here first and the
    dashboard is never the container left waiting.
    """
    name, payload = share(project, key, server, export)
    payload = dict(
        payload,
        Name=f"{project}_nfsprobe-{key}",
        DriverOpts=dict(
            type="nfs",
            o=f"addr={server},nfsvers=4,ro,soft,timeo=50,retrans=1,nosuid,nodev",
            device=":" + export,
        ),
        Labels={"lt.allmachine.project": project, NFS + ".probe": key},
    )
    return payload["Name"], payload


def is_single(me):
    """Whether this manager was started alone, with a data folder at /config."""
    return any(m["Destination"] == CONFIG for m in me.get("Mounts") or [])


def environment(me):
    return dict(v.split("=", 1) for v in me["Config"]["Env"] or [] if "=" in v)


def port(value, default):
    text = str(value or default)
    if not re.fullmatch("[0-9]{1,5}", text) or not 1 <= int(text) <= 65535:
        raise ValueError("Choose ports between 1 and 65535.")
    return text


def settings(me):
    """Validated settings from the manager's own environment."""
    env = environment(me)
    lan = env.get("LAN_IP", "")
    bind = env.get("BIND_ADDRESS", "") or "127.0.0.1"
    for value in filter(None, (lan, bind)):
        if not re.fullmatch(ADDRESS, value) or any(int(p) > 255 for p in value.split(".")):
            raise ValueError("LAN_IP and BIND_ADDRESS must be IPv4 addresses.")
    http, https = port(env.get("HTTP_PORT"), 8790), port(env.get("HTTPS_PORT"), 8791)
    desktop = port(env.get("DESKTOP_PORT"), 8792)
    if len({http, https, desktop}) < 3:
        raise ValueError("HTTP_PORT, HTTPS_PORT and DESKTOP_PORT must differ.")
    gid = env.get("PGID") or env.get("PROJECT_GID") or "1000"
    if not re.fullmatch("[0-9]{1,10}", gid) or not 1 <= int(gid) < 2**31:
        raise ValueError("PGID must be the project folders' non-root group ID.")
    gpus = env.get("GPU_DEVICES", "").replace(",", " ").split()
    if any(not re.fullmatch(r"/dev/dri/renderD[0-9]{3}", g) for g in gpus):
        raise ValueError("GPU_DEVICES lists render devices such as /dev/dri/renderD128.")
    network = env.get("PROXY_NETWORK", "")
    if network and not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", network):
        raise ValueError("PROXY_NETWORK must be the name of an existing Docker network.")
    zone = env.get("TZ", "")
    if zone and not re.fullmatch("[A-Za-z0-9_+/-]{1,64}", zone):
        raise ValueError("TZ must be a time zone name such as Europe/Vilnius.")
    public = env.get("PUBLIC_URL", "") or "http://127.0.0.1:" + http
    if not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]{1,253}(?:/)?", public):
        raise ValueError("PUBLIC_URL must be an http or https address without a path.")
    desktops = env.get("DESKTOP_URL", "")
    if "*" in desktops:
        desktops = app_pattern(desktops, "DESKTOP_URL")
    elif desktops and (
        not re.fullmatch(r"https://[A-Za-z0-9.:\[\]-]{1,253}", desktops)
        or desktops == public.rstrip("/")
    ):
        raise ValueError(
            "DESKTOP_URL must be an https address without a path that differs from PUBLIC_URL in host or port. One * in the first part of its name gives each desktop its own."
        )
    apps = env.get("APP_URL", "")
    if apps:
        apps = app_pattern(apps)
    account = env.get("DEV_ACCOUNT", "")
    if account and not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,39}:[^\x00-\x1f]{12,256}", account
    ):
        raise ValueError(
            "DEV_ACCOUNT must be name:password with a password of at least 12 characters. It is for development builds only."
        )
    return dict(
        account=account,
        apps=apps,
        desktop=desktop,
        desktops=desktops,
        public=public,
        lan=lan,
        bind=bind,
        http=http,
        https=https,
        gid=gid,
        gpus=sorted(set(gpus)),
        network=network,
        zone=zone,
        folders=env.get("MACHINE_FOLDERS", "") == "1",
    )


def config_source(me):
    """The host folder behind /config. It must be a plain folder on the host."""
    mount = next(m for m in me["Mounts"] if m["Destination"] == CONFIG)
    source = mount.get("Source", "")
    if (
        mount["Type"] != "bind"
        or not mount.get("RW")
        or not re.fullmatch(SAFE_PATH, source)
        or ".." in source.split("/")
    ):
        raise ValueError(
            "Map a writable host folder to /config, for example ./data:/config."
        )
    return source


# Folders the manager keeps under /config, and where the dashboard sees them.
LAYOUT = (
    ("data", "/var/lib/allmachine", False),
    ("projects", "/storage/local", False),
    ("workspace", "/opt/allmachine/workspace", False),
    ("run/control", "/run/allmachine-control", True),
    ("run/desktops", "/run/allmachine-desktops", True),
)
FOLDERS = "machine-folders"


def missing_hardening(me):
    """What the published compose file would have restricted and this one did not."""
    host = me.get("HostConfig") or {}
    found = []
    if host.get("NetworkMode") != "none":
        found.append(EXPECTED[0])
    if not host.get("ReadonlyRootfs"):
        found.append(EXPECTED[1])
    if "ALL" not in [c.upper() for c in host.get("CapDrop") or []]:
        found.append(EXPECTED[2])
    if not any("no-new-privileges" in s for s in host.get("SecurityOpt") or []):
        found.append(EXPECTED[3])
    return found


def dashboard(project, image, me, name, shares=()):
    """The dashboard container for this installation. Returns (name, payload, network).

    shares lists (id, volume name) for NFS shares the host allowed and an
    administrator attached.
    """
    values = settings(me)
    source = config_source(me)
    mounts = [
        dict(Type="bind", Source=source + "/" + folder, Target=target, ReadOnly=readonly)
        for folder, target, readonly in LAYOUT
    ]
    # Any other folder the installer mapped under /storage is project storage.
    # Where it comes from is the host's business.
    for mount in me["Mounts"]:
        if not re.fullmatch(STORAGE, mount["Destination"]):
            continue
        if mount["Type"] == "bind":
            item = dict(Type="bind", Source=mount["Source"], Target=mount["Destination"])
        elif mount["Type"] == "volume":
            item = dict(
                Type="volume",
                Source=mount["Name"],
                Target=mount["Destination"],
                VolumeOptions=dict(NoCopy=True),
            )
        else:
            raise ValueError("Unsupported storage mapping.")
        item["ReadOnly"] = not mount.get("RW", True)
        mounts.append(item)
    for key, volume in sorted(shares):
        mounts.append(
            dict(
                Type="volume",
                Source=volume,
                Target="/storage/extra/nas/" + key,
                ReadOnly=False,
                VolumeOptions=dict(NoCopy=True),
            )
        )
    devices = [
        dict(PathOnHost=g, PathInContainer=g, CgroupPermissions="rw")
        for g in values["gpus"]
    ]
    security = ["no-new-privileges:true"]
    capabilities = []
    if values["folders"]:
        # Mounting PC folders for cloud desktops needs FUSE and mount rights in
        # the dashboard. This is what MACHINE_FOLDERS=1 grants, and only here.
        mounts.append(
            dict(
                Type="bind",
                Source=source + "/" + FOLDERS,
                Target="/opt/allmachine/machine-folders",
                BindOptions=dict(Propagation="rshared"),
            )
        )
        devices.append(
            dict(PathOnHost="/dev/fuse", PathInContainer="/dev/fuse", CgroupPermissions="rw")
        )
        capabilities.append("SYS_ADMIN")
        security.append("apparmor=unconfined")
    listen = {"8790/tcp": [dict(HostIp=values["bind"], HostPort=values["http"])]}
    if values["lan"]:
        if values["lan"] != values["bind"]:
            listen["8790/tcp"].append(dict(HostIp=values["lan"], HostPort=values["http"]))
        listen["8791/tcp"] = [dict(HostIp=values["lan"], HostPort=values["https"])]
        listen["8792/tcp"] = [dict(HostIp=values["lan"], HostPort=values["desktop"])]
    env = dict(
        ALLMACHINE_ROLE="dashboard",
        PUBLIC_URL=values["public"],
        LAN_IP=values["lan"],
        LAN_HTTPS_PORT=values["https"],
        DESKTOP_HTTPS_PORT=values["desktop"],
        LAN_HTTP_PORT=values["http"],
        DESKTOP_URL=values["desktops"],
        BIND_ADDRESS=values["bind"],
        PROJECT_GID=values["gid"],
        MACHINE_FOLDERS="1" if values["folders"] else "0",
    )
    if values["apps"]:
        env["APP_URL"] = values["apps"]
    if values["zone"]:
        env["TZ"] = values["zone"]
    if values["account"]:
        env["DEV_ACCOUNT"] = values["account"]
    payload = dict(
        Image=image,
        Entrypoint=["/usr/bin/python3", "-m", "container.start"],
        Cmd=[],
        Env=[f"{k}={v}" for k, v in env.items()],
        ExposedPorts={key: {} for key in listen},
        HostConfig=dict(
            Init=True,
            NetworkMode="bridge",
            RestartPolicy=dict(Name="unless-stopped"),
            Mounts=mounts,
            Devices=devices,
            CapAdd=capabilities,
            SecurityOpt=security,
            PortBindings=listen,
            LogConfig=dict(Type="local", Config={"max-size": "10m", "max-file": "3"}),
        ),
    )
    mark = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    payload["Labels"] = {"lt.allmachine.project": project, ROLE: "dashboard", SPEC: mark}
    return name + "-dashboard", payload, values["network"]
