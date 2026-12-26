import hashlib
import json
import os
import re
import ssl
import stat
import subprocess
import time
import tomllib
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

# The interface between the server and whatever talks to it as a program:
# the clients for each platform, the command line, plugins. It is one whole
# number, raised only when a change would break an older program. Versions
# of the server and of each client say what is new; this says what still
# fits together. Every request from a program carries it in this header.
PROTOCOL = 1
PROTOCOL_HEADER = "Allmachine-Protocol"

# Files that go with a command and come back from it travel in pieces.
PIECE = 512 * 1024


DEPLOYING = "The Allmachine dashboard is being deployed. Try again shortly."


def notice_active(marker):
    """Only the age of an empty directory matters. Never read a message from it."""
    try:
        info = marker.lstat()
        return stat.S_ISDIR(info.st_mode) and 0 <= time.time() - info.st_mtime < 120
    except OSError:
        return False


def notice_path(url):
    # Shared by the command and background client, separate for each server.
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Allmachine"
    else:
        root = Path.home() / ".config/allmachine"
    return root / ("deploying-" + hashlib.sha256(url.rstrip("/").encode()).hexdigest())


def cache_notice(url, active):
    marker = notice_path(url)
    try:
        if active is True:
            marker.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not marker.is_symlink():
                os.utime(marker, None)
        elif marker.exists():
            marker.rmdir()
    except OSError:
        pass  # An advisory must never interrupt a worker.


def deployment_error(url, exc):
    """Keep refusals, TLS errors and local errors distinct from downtime."""
    if isinstance(exc, HTTPError):
        if exc.code not in (502, 503, 504):
            return False
    elif isinstance(getattr(exc, "reason", exc), (ssl.SSLError, PermissionError)):
        return False
    return notice_active(notice_path(url))


def job_file_name(name):
    """Whether a file may have this name beside a command, on Linux and on Windows."""
    return (
        isinstance(name, str)
        and 0 < len(name) <= 120
        and len(name.encode("utf-8", "replace")) <= 200
        and name.isprintable()
        and not re.search(r'[/\\:*?"<>|]|^[ .]|[ .]$', name)
        and not re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name)
    )


def load(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


LAN_NETWORKS = tuple(
    IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def private_ipv4(value):
    try:
        address = IPv4Address(value)
    except ValueError:
        return False
    return any(address in block for block in LAN_NETWORKS)


def web_url(value, *, demo=False, origin=False, lan=False):
    parsed = urlsplit(value)
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Expected an HTTPS URL without credentials or query parameters"
        )
    if parsed.scheme != "https" and not (
        parsed.scheme == "http"
        and (
            (demo and parsed.hostname == "127.0.0.1")
            or (lan and private_ipv4(parsed.hostname) and parsed.port == 8790)
        )
    ):
        raise ValueError("Expected HTTPS or an explicitly enabled local address")
    if origin and parsed.path not in ("", "/"):
        raise ValueError("Use a dedicated hostname, without a URL path")
    return value.rstrip("/")


def printable(value):
    """Text from another system without what could take over a terminal."""
    if isinstance(value, str):
        return "".join(c for c in value if c.isprintable())
    if isinstance(value, dict):
        return {printable(key): printable(one) for key, one in value.items()}
    if isinstance(value, list):
        return [printable(one) for one in value]
    return value


def label(name):
    return (
        isinstance(name, str)
        and 0 < len(name) <= 128
        and name.isprintable()
        and name == name.strip()
        and not name.startswith((".", "-"))
        and "/" not in name
        and "\\" not in name
    )


def projects(config, *, demo=False):
    """Accessing the directory triggers systemd automount. Refuse a local fallback."""
    root = Path(config["root"])
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("Project root unavailable")
    if not demo and os.name == "nt":
        # A drive the client connected itself. There is no mount table to
        # compare with here: the root has to be a drive that answers.
        if root != Path(root.anchor) or not any(True for _ in os.scandir(root)):
            raise ValueError("The connected drive is not available")
    elif not demo:
        # Force traversal into the filesystem before inspecting the mount.
        with os.scandir(root) as entries:
            next(entries, None)
        result = subprocess.run(
            [
                "findmnt",
                "--json",
                "--target",
                str(root),
                "--output",
                "FSTYPE,SOURCE,TARGET",
            ],
            check=True,
            capture_output=True,
            timeout=5,
            text=True,
        )
        fs = json.loads(result.stdout)["filesystems"][0]
        if (
            fs["fstype"]
            not in (
                ("fuse.sshfs",)
                if config.get("kind") == "share"
                else ("nfs", "nfs4", "cifs", "smb3")
            )
            or fs["target"] != config.get("mount", str(root))
            or fs["source"] != config["source"]
        ):
            raise ValueError("Expected NAS share is not mounted at the project root")
    return {
        p.name: p
        for p in sorted(root.iterdir())
        if label(p.name) and not p.is_symlink() and p.is_dir()
    }


# Only these scalar options may cross the device management boundary.
DEVICE_SWITCHES = ("worker", "metrics", "commands", "terminal", "desktop", "autostart")
DEVICE_GRANTS = ("remote_config", "remote_updates")


# Services that came later. An older client or server refuses a list of settings
# with one it does not know, so these travel beside the list and not in it.
LATER_SERVICES = ("folders", "tunnels")


def later_services(values, kind):
    """The later services chosen for a new client. A headless one has no switch for folders."""
    known = LATER_SERVICES if kind == "client" else ("tunnels",)
    if not isinstance(values, dict) or not set(values) <= set(known) or any(
        type(value) is not bool for value in values.values()
    ):
        raise ValueError("Check the client's services.")
    return dict(values)


def device_settings(values, kind, *, install=False, grants=None):
    if kind not in ("client", "cli", "temporary") or not isinstance(values, dict):
        raise ValueError("Choose a Linux client.")
    flags = DEVICE_SWITCHES + (DEVICE_GRANTS if install else ())
    if set(values) != {*flags, "timeout"} or any(
        type(values[k]) is not bool for k in flags
    ):
        raise ValueError("Check the client options.")
    if type(values["timeout"]) is not int or not 0 <= values["timeout"] <= 86400:
        raise ValueError("Choose a command time limit from 0 to 86400 seconds.")
    if kind == "cli" and values["desktop"]:
        raise ValueError("Headless servers do not support remote desktop.")
    if kind == "temporary" and any(
        values.get(k) for k in ("autostart", *DEVICE_GRANTS)
    ):
        # Nothing about a temporary machine outlives its run or is changed
        # from the dashboard afterwards.
        raise ValueError("A temporary machine cannot start by itself or be reconfigured.")
    # A registered client is always present while it runs. The old switch stays
    # in the settings for older clients and is always on.
    values = dict(values, worker=True)
    if grants is not None and grants.get("remote_config") is not True:
        raise ValueError("This exceeds the permissions approved on the machine.")
    return dict(values)
