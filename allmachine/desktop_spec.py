"""Shared validation for the dashboard and the isolated Docker controller."""

import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from .applications import validate_packages, validate_user_packages

CONTROL = Path("/run/allmachine-control/manager.sock")
BUS = Path("/run/allmachine-desktops")
BRIDGE = Path("/run/allmachine-desktop")
MOUNTS = "/opt/allmachine/machine-folders"
WORKSPACE = "/opt/allmachine/workspace"
LIMIT = 12
# How far a cloud desktop may manage Allmachine itself. Each level includes
# the ones before it; development adds a real web session on the dashboard.
CONTROL_LEVELS = ("off", "read", "desktops", "machines", "admin", "development")


def read_small(path, limit):
    """Text of a small file that a cloud desktop may have written.

    A desktop's bridge folder is writable from inside it, so its files can be
    replaced with a link to something else, a pipe that never answers or
    something huge. The file is opened without following a link and without
    waiting, must be an ordinary file, and at most limit bytes are read.
    Raises OSError otherwise.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Not a regular file")
        return os.read(fd, limit).decode("utf-8", "replace")
    finally:
        os.close(fd)


@contextmanager
def bridge_socket(path):
    """A path that leads to the socket in a bridge folder, and only to it.

    Inside a desktop the socket can be replaced with a link to the one of
    another desktop or of an app. The entry is opened without following a link,
    must be a socket, and is connected to through what was opened, so it
    cannot be exchanged in between. Raises OSError otherwise.
    """
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not stat.S_ISSOCK(os.fstat(fd).st_mode):
            raise OSError("Not a socket")
        yield f"/proc/self/fd/{fd}"
    finally:
        os.close(fd)


def valid_id(key):
    return isinstance(key, str) and bool(re.fullmatch(r"main|d[a-f0-9]{16}", key))


def prefix(key):
    if not valid_id(key):
        raise ValueError("Invalid desktop ID.")
    return "desktop" if key == "main" else "desktop-" + key


def check_limits(data):
    if not isinstance(data, dict) or set(data) != {
        "cores",
        "memory",
        "workspace",
        "apps",
        "packages",
        "software",
        "control",
        "node",
        "render",
        "encode",
    }:
        raise ValueError("Invalid desktop options.")
    for key, limit in (("cores", 128), ("memory", 512)):
        if type(data[key]) is not int or not 0 <= data[key] <= limit:
            raise ValueError(f"Choose {key} between 0 and {limit}.")
    if any(
        type(data[field]) is not bool
        for field in ("workspace", "render", "encode", "software")
    ):
        raise ValueError("Invalid desktop switches.")
    validate_packages(data["apps"])
    validate_user_packages(data["packages"])
    if data["control"] not in CONTROL_LEVELS:
        raise ValueError("Invalid Allmachine control level.")
    node = data["node"]
    if not isinstance(node, str) or not re.fullmatch(
        r"(?:/dev/dri/renderD[0-9]{3})?", node
    ):
        raise ValueError("Invalid render device.")
    if not node and (data["render"] or data["encode"]):
        raise ValueError("Select a GPU first.")
    return data
