"""What was deployed on this server when, by whom, and how it went.

The deployment itself writes here, not the dashboard: it outlives the
dashboard it replaces, and only it knows how it ended. The manager adds what
older deployments left behind. The dashboard only reads. The file lies beside
deploy.json, which holds the deployment that runs now or ran last.
"""

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from .desktop_spec import read_small

NAME = "deploys.json"
LIMIT = 500
SIZE = 2 * 1024 * 1024
# Longer than a deployment can take with every step at its time limit.
LONGEST = 2 * 3600
# A past deployment and the line in the change log that asked for it.
NEAR = 900
KEPT = ("started", "finished", "state", "step", "at", "commit", "version", "change", "backup", "by")
ENDED = ("succeeded", "failed", "rolled back")


def tidy(subject):
    """A commit's subject as one plain line, without the versions it starts with."""
    text = "".join(c for c in subject if c.isprintable())
    text = re.sub(r"^Server [0-9.]+(?:, client [0-9.]+)?: ", "", text)
    return (text[:1].upper() + text[1:])[:200]


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load(folder, name=NAME):
    try:
        data = json.loads(read_small(Path(folder) / name, SIZE))
    except (OSError, ValueError):
        return [] if name == NAME else {}
    if name != NAME:
        return data if isinstance(data, dict) and number(data.get("started")) else {}
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict) and number(e.get("started"))]


@contextmanager
def changing(folder):
    """The entries, to change in place. The manager and a deployment both write."""
    folder = Path(folder)
    fd = os.open(folder / "deploys.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        entries = load(folder)
        yield entries
        entries.sort(key=lambda e: e["started"])
        tmp = folder / "deploys.tmp"
        tmp.write_text(json.dumps(entries[-LIMIT:]))
        tmp.chmod(0o644)
        tmp.replace(folder / NAME)
    finally:
        os.close(fd)


def merge(entries, state):
    """Put a deployment's state into its own entry, or a new one."""
    new = {k: state[k] for k in KEPT if state.get(k) not in (None, "")}
    for entry in entries:
        if (
            entry["started"] == new["started"] and entry.get("commit") == new.get("commit")
            or new.get("backup")
            and entry.get("backup") == new["backup"]
        ):
            entry.update(new)
            return
    entries.append(new)


def note(folder, state):
    """Record how a deployment stands. Called at every step of it."""
    with changing(folder) as entries:
        merge(entries, state)


def settle(folder):
    """Take over the last deployment's result before the next one clears it."""
    last = load(folder, "deploy.json")
    if last:
        note(folder, last)


def seed(folder, backups, prefix=""):
    """Add deployments from before this history, by the backups they made."""
    found = []
    for path in Path(backups).iterdir() if Path(backups).is_dir() else ():
        match = re.fullmatch(r"before-(deploy|update)-(.+)\.[^.]+", path.name)
        if not match or path.is_symlink() or not path.is_dir():
            continue
        entry = dict(started=int(path.stat().st_mtime), state="unknown", backup=prefix + path.name)
        if match[1] == "update":
            entry["version"] = match[2].replace("_", "-")
        elif re.fullmatch("[0-9a-f]{8}", match[2]):
            entry["commit"] = match[2]
        else:
            continue
        found.append(entry)
    with changing(folder) as entries:
        have = {e.get("backup") for e in entries}
        entries += [e for e in found if e["backup"] not in have]


def fill(folder, lookup):
    """Say what changed in entries that only name a commit, where it is known."""
    with changing(folder) as entries:
        for entry in entries:
            if entry.get("commit") and not entry.get("change"):
                entry.update(lookup(entry["commit"]))


def describe(folder, starts=(), now=None):
    """Every deployment for people to read, newest first.

    starts are the change log's lines about deployments, as dict(time, action,
    by): they tell who asked for one from before this history.
    """
    now = time.time() if now is None else now
    entries, last = load(folder), load(folder, "deploy.json")
    if last:
        merge(entries, last)
    for entry in entries:
        if entry.get("state") == "running":
            live = last and last["started"] == entry["started"] and now - entry["started"] < LONGEST
            if not live:
                entry["state"] = "interrupted"
        elif entry.get("state") not in ENDED:
            entry["state"] = "unknown"
        if not entry.get("by") and entry.get("commit"):
            near = [
                s
                for s in starts
                if s["action"].startswith("deploy " + entry["commit"][:8])
                and abs(s["time"] - entry["started"]) < NEAR
            ]
            if near:
                entry["by"] = min(near, key=lambda s: abs(s["time"] - entry["started"]))["by"]
    return sorted(entries, key=lambda e: e["started"], reverse=True)[:LIMIT]
