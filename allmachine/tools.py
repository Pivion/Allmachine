"""The allmachine command that running cloud desktops use.

It is part of the desktop image, but a desktop is only made from a new image
when somebody recreates it. So the dashboard puts its own version into the
shared workspace folder, which desktops can read and nobody but the dashboard
can write, and the command there starts that one (deploy/container/command.py).

Every version has a folder named by its content and is never changed; the link
"current" says which one is used. A version published from a commit stays until
the server has another one of its own, or somebody goes back to it.
"""

import compileall
import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .desktop_spec import WORKSPACE, read_small

COMMANDS = ("admin", "agent", "app", "home", "nas", "notes", "notify", "tunnel", "vm")
LIBRARY = ("__init__", "common", "updates", "worker")  # what the commands share with the clients
# Where they are in a checkout. A published version is laid out the same way.
FILES = (
    *(f"deploy/container/{name}.py" for name in COMMANDS),
    "deploy/container/allmachine/SKILL.md",
    *(f"allmachine/{name}.py" for name in LIBRARY),
)
KEEP = 4  # versions, so that a command that runs keeps its files


def collect(root):
    """The files of a version, from a checkout or from the image."""
    root = Path(root)
    result = {}
    for name in FILES:
        path = root / name
        if not path.is_file():
            path = root / name.removeprefix("deploy/")  # as the image has them
        result[name] = path.read_bytes()
    return result


def number(files):
    whole = hashlib.sha256()
    for name in sorted(files):
        whole.update(f"{name}\0{len(files[name])}\0".encode() + files[name])
    return whole.hexdigest()[:16]


def read(folder=WORKSPACE):
    """Which version is used and which is the server's: dict(current, server, about)."""
    try:
        state = json.loads(read_small(Path(folder) / "tools/state.json", 65536))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


@contextmanager
def changing(folder, owner):
    """The state, to change in place. The dashboard and a deployment both write."""
    tools = Path(folder) / "tools"
    tools.mkdir(exist_ok=True)
    tools.chmod(0o755)
    fd = os.open(tools / ".lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        if owner:
            os.fchown(fd, *owner)
            os.chown(tools, *owner)
        fcntl.flock(fd, fcntl.LOCK_EX)
        state = read(folder)
        yield tools, state
        link = tools / ".current"
        link.unlink(missing_ok=True)
        link.symlink_to(state["current"])
        link.replace(tools / "current")
        temp = tools / ".state"
        temp.write_text(json.dumps(state))
        temp.chmod(0o644)
        temp.replace(tools / "state.json")
        if owner:
            for path in (tools / "current", tools / "state.json"):
                os.chown(path, *owner, follow_symlinks=False)
        used = {state["current"], state.get("server")}
        others = [p for p in tools.iterdir() if p.is_dir() and not p.is_symlink() and p.name not in used]
        others.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in others[KEEP - len(used) :]:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        os.close(fd)


def place(tools, files, owner):
    """Write a version into its folder, complete or not at all. Returns its name."""
    name = number(files)
    if (tools / name).is_dir():
        os.utime(tools / name)
        return name
    temp = Path(tempfile.mkdtemp(prefix=".new-", dir=tools))
    try:
        for item, content in files.items():
            path = temp / item
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        # Desktops cannot keep what they compile there, so it is done once.
        compileall.compile_dir(temp / "allmachine", quiet=2, stripdir=str(temp))
        for path in (temp, *temp.rglob("*")):
            path.chmod(0o755 if path.is_dir() else 0o644)
            if owner:
                os.chown(path, *owner)
        temp.rename(tools / name)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    return name


def publish(files, about, folder=WORKSPACE, owner=None):
    """Let running desktops use these files, such as those of a commit."""
    with changing(folder, owner) as (tools, state):
        state["current"] = place(tools, files, owner)
        state["about"] = dict(about, time=int(time.time()))


def start(version, folder=WORKSPACE, root=None):
    """At the start of the dashboard: publish its version, if it is another than last time."""
    files = collect(root or Path(__file__).resolve().parents[1])
    state = read(folder)
    if state.get("server") == number(files) and (Path(folder) / "tools/current/allmachine").is_dir():
        # Only restarted. What was published from a commit stays.
        return False
    with changing(folder, None) as (tools, state):
        state["server"] = state["current"] = place(tools, files, None)
        state["version"] = version
        state["about"] = None
    return True


def back(folder=WORKSPACE):
    """Use the server's own version again."""
    if not read(folder).get("server"):
        raise ValueError("The server has not published a version of its own yet.")
    with changing(folder, None) as (_, state):
        state["current"], state["about"] = state["server"], None
