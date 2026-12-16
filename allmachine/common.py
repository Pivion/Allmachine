import json
import os
import subprocess
import tomllib
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.parse import urlsplit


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
    if not demo:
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
