"""Shared validation for the dashboard and the isolated Docker controller."""

import re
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
