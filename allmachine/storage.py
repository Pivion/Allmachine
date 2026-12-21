"""Only storage roots explicitly attached by the administrator can be selected."""

import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from pathlib import Path

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label

# Written into a folder when it is chosen as a project location. Allmachine
# does not ask where a mapped folder comes from: a disk, a NAS mount, anything
# the host maps in. This file is how it knows the folder is still the one that
# was chosen, so an unmounted host folder never becomes an empty location.
MARKER = ".allmachine-location"


def read_marker(path):
    """The folder's marker, or nothing.

    People who can write to the folder can replace this file with anything:
    a link to another file, a pipe that never answers, something enormous.
    So it is opened without following a link and without waiting, must be an
    ordinary file, and only its first bytes are read.
    """
    try:
        fd = os.open(
            path / MARKER,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        )
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        text = os.read(fd, 80).decode("ascii", "replace").strip()
    except OSError:
        return ""
    finally:
        os.close(fd)
    return text if re.fullmatch("[0-9a-f]{32}", text) else ""


def write_marker(path):
    """Return this folder's marker, creating it on first use.

    The file is only ever created, never written over: whatever already has
    that name, a link included, is left alone and reported.
    """
    found = read_marker(path)
    if found:
        return found
    value = secrets.token_hex(16)
    try:
        fd = os.open(
            path / MARKER,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o644,
        )
    except FileExistsError as exc:
        raise HTTPException(
            400,
            "This folder has a .allmachine-location entry that is not a valid marker. Remove it on the host, then choose the folder again.",
        ) from exc
    except OSError as exc:
        raise HTTPException(
            400, "This folder cannot be written to. Check its permissions."
        ) from exc
    with os.fdopen(fd, "w") as out:
        out.write(value + "\n")
    return value


def mount(path):
    result = subprocess.run(
        ["findmnt", "-J", "-T", str(path), "-o", "FSTYPE,SOURCE,TARGET"],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    return json.loads(result.stdout)["filesystems"][0]


class Storage:
    def __init__(self, path, config):
        self.path = path
        self.roots = dict(config.get("storage", {}))
        extra = config.get("extra_storage")
        if extra and Path(extra).is_dir():
            for kind in ("nas", "local"):
                folder = Path(extra) / kind
                if folder.is_dir() and not folder.is_symlink():
                    for entry in sorted(folder.iterdir()):
                        if (
                            label(entry.name)
                            and not entry.is_symlink()
                            and entry.is_dir()
                        ):
                            self.roots[f"{kind}/{entry.name}"] = str(entry)
        # Any other folder the host mapped under the storage root.
        mapped = config.get("mapped_storage")
        if mapped and Path(mapped).is_dir():
            for entry in sorted(Path(mapped).iterdir()):
                if (
                    entry.name not in ("local", "nas", "extra")
                    and label(entry.name)
                    and not entry.is_symlink()
                    and entry.is_dir()
                ):
                    self.roots["mapped/" + entry.name] = str(entry)
        self.link = config.get("link")
        self.lock = threading.RLock()
        self.checked = None
        self.directories = {}
        self.status = {}
        self.locations = []
        with transaction(path) as db:
            row = db.execute(
                "SELECT value FROM preferences WHERE name='storage'"
            ).fetchone()
            if row:
                old = json.loads(row[0])
                self.locations = (
                    old
                    if isinstance(old, list)
                    else [dict(old, name=self.default_name(old))]
                )
        if self.locations:
            self.refresh()

    @staticmethod
    def default_name(info):
        return info["folder"].split("/")[-1] or (
            "NAS" if info["kind"].startswith("nas") else "Local"
        )

    @property
    def selected(self):
        return self.locations[0] if self.locations else None

    def describe(self):
        with self.lock:
            self.refresh()
            return [
                dict(
                    item,
                    available=item["name"] in self.status,
                    count=self.status.get(item["name"], 0),
                )
                for item in self.locations
            ]

    def inspect(self, choice, browsing=False):
        if not isinstance(choice, dict):
            raise HTTPException(400, "Choose a storage location.")
        key = choice.get("kind")
        folder = choice.get("folder", "")
        if (
            not isinstance(key, str)
            or key not in self.roots
            or not isinstance(folder, str)
        ):
            raise HTTPException(400, "Storage is not configured.")
        base = Path(self.roots[key])
        if not base.is_absolute() or base.is_symlink() or not base.is_dir():
            raise HTTPException(400, "Folder unavailable. Check your volume mapping.")
        path = base
        for part in folder.split("/") if folder else []:
            if not label(part) or (path / part).is_symlink():
                raise HTTPException(
                    400, "Choose a subfolder inside the mounted location."
                )
            path = path / part
        if not path.is_dir() or not os.access(
            path, os.R_OK | os.X_OK | (0 if browsing else os.W_OK)
        ):
            raise HTTPException(
                400, "Choose an existing, readable and writable folder."
            )
        with os.scandir(path) as entries:
            next(entries, None)
        fs = mount(path)
        network = fs["fstype"] in ("nfs", "nfs4", "cifs", "smb3")
        marker = choice.get("marker")
        if marker:
            if read_marker(path) != marker:
                raise HTTPException(
                    400,
                    "This is not the folder that was chosen for this location. Check that it is mounted on the host.",
                )
        elif choice.get("source") and choice["source"] != fs["source"]:
            # A location saved before markers existed is still tied to its share.
            raise HTTPException(
                400, "The mounted NAS share has changed. Check storage settings."
            )
        info = dict(
            kind=key,
            folder=folder,
            source=fs["source"] if network else "",
            filesystem=fs["fstype"],
        )
        if marker:
            info["marker"] = marker
        dirs = {
            p.name: p
            for p in sorted(path.iterdir())
            if label(p.name) and not p.is_symlink() and p.is_dir()
        }
        return path, info, dirs

    def resolve(self, choice):
        try:
            return self.inspect(choice)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(
                400, "Storage check failed. Verify the mount and permissions."
            ) from exc

    def browse(self, choice):
        try:
            path, info, dirs = self.inspect(choice, browsing=True)
            return dict(
                folder=info["folder"],
                folders=list(dirs),
                writable=os.access(path, os.W_OK),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(
                400, "Cannot browse this location. Check the mount and permissions."
            ) from exc

    def probe(self, choice):
        _, info, dirs = self.resolve(choice)
        return dict(**info, count=len(dirs))

    @staticmethod
    def point(link, path):
        if path is None:
            if link.is_symlink():
                link.unlink()
        elif not link.is_symlink() or link.readlink() != path:
            temp = link.parent / ".next"
            temp.unlink(missing_ok=True)
            temp.symlink_to(path)
            temp.replace(link)

    def sync_links(self, targets):
        if not self.link:
            return
        link = Path(self.link)
        folders = link.parent / "locations"
        folders.mkdir(exist_ok=True, mode=0o755)
        folders.chmod(0o755)
        for old in folders.iterdir():
            if old.is_symlink() and old.name not in targets:
                old.unlink()
        for name, path in targets.items():
            self.point(folders / name, path)
        self.point(link, targets.get(self.selected["name"]) if self.selected else None)

    def save(self, db, location):
        info = dict(location[1], marker=write_marker(location[0]))
        self.persist(db, [dict(info, name=self.default_name(info))])
        return info

    def persist(self, db, locations):
        if db.execute(
            "SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"
        ).fetchone():
            raise HTTPException(
                409, "Wait for active jobs to finish before changing storage."
            )
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES ('storage',?)",
            (json.dumps(locations),),
        )
        self.locations = locations
        self.checked = None
        self.refresh()

    def select(self, choice, op="replace", original=None):
        with self.lock:
            items = list(self.locations)
            if op in ("edit", "remove", "default"):
                index = next(
                    (i for i, item in enumerate(items) if item["name"] == original),
                    None,
                )
                if index is None:
                    raise HTTPException(
                        409, "This location has changed. Reopen Settings."
                    )
            if op in ("replace", "add", "edit"):
                path, info, _ = self.resolve(
                    {k: v for k, v in choice.items() if k not in ("marker", "source")}
                )
                info["marker"] = write_marker(path)
                name = choice.get("name") or self.default_name(info)
                if not label(name) or len(name.encode()) > 160:
                    raise HTTPException(
                        400,
                        "Choose a short location name without slashes or a leading dot.",
                    )
                item = dict(info, name=name)
                if op == "replace":
                    items = [item]
                elif op == "add":
                    items.append(item)
                else:
                    items[index] = item
                if len({x["name"].casefold() for x in items}) != len(items):
                    raise HTTPException(409, "This location name is already in use.")
                if len({(x["kind"], x["folder"]) for x in items}) != len(items):
                    raise HTTPException(409, "This folder is already listed.")
            elif op == "remove":
                items.pop(index)
            elif op == "default":
                items.insert(0, items.pop(index))
            else:
                raise HTTPException(400, "Unknown storage action.")
            with transaction(self.path) as db:
                self.persist(db, items)
            return self.selected or {}

    def refresh(self, force=False):
        with self.lock:
            if force or self.checked is None or time.monotonic() - self.checked >= 5:
                targets, projects, status = {}, {}, {}
                marked = False
                for location in self.locations:
                    try:
                        path, _, dirs = self.resolve(location)
                        if not location.get("marker"):
                            # Saved before markers existed and just verified
                            # the old way: mark it now.
                            location["marker"] = write_marker(path)
                            marked = True
                    except HTTPException:
                        continue
                    name = location["name"]
                    targets[name] = path
                    status[name] = len(dirs)
                    for project, folder in dirs.items():
                        key = project
                        suffix = 1
                        while key in projects:
                            suffix += 1
                            tag = (
                                " · "
                                + name[:45]
                                + (" " + str(suffix) if suffix > 2 else "")
                            )
                            key = project[: 128 - len(tag)].rstrip() + tag
                        projects[key] = (folder, location)
                if marked:
                    with transaction(self.path) as db:
                        db.execute(
                            "INSERT OR REPLACE INTO preferences VALUES ('storage',?)",
                            (json.dumps(self.locations),),
                        )
                self.sync_links(targets)
                self.directories = projects
                self.status = status
                self.checked = time.monotonic()
            return {p: [] for p in self.directories}, bool(self.status)
