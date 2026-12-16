"""Only storage roots explicitly attached by the administrator can be selected."""

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from starlette.exceptions import HTTPException

from .accounts import transaction
from .common import label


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
        # Recommend an attached NAS. A new deployment with only local storage
        # can finish setup without supplying network credentials or a mount.
        if "nas" in self.roots and not Path(self.roots["nas"]).is_mount():
            self.roots["nas"] = self.roots.pop("nas")
        self.link = config.get("link")
        self.lock = threading.RLock()
        self.checked = 0
        self.selected = None
        self.directories = {}
        with transaction(path) as db:
            row = db.execute(
                "SELECT value FROM preferences WHERE name='storage'"
            ).fetchone()
            if row:
                self.selected = json.loads(row[0])
        if self.selected:
            self.refresh()

    def inspect(self, choice):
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
        if not path.is_dir() or not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            raise HTTPException(
                400, "Choose an existing, readable and writable folder."
            )
        with os.scandir(path) as entries:
            next(entries, None)
        fs = mount(path)
        if key == "nas":
            if fs["fstype"] not in ("nfs", "nfs4", "cifs", "smb3") or fs[
                "target"
            ] != str(base):
                raise HTTPException(
                    400,
                    "No NAS mount detected. Attach your NFS or SMB share at /storage/nas.",
                )
            if choice.get("source") and choice["source"] != fs["source"]:
                raise HTTPException(
                    400, "The mounted NAS share has changed. Check storage settings."
                )
        elif fs["fstype"] in ("nfs", "nfs4", "cifs", "smb3"):
            raise HTTPException(400, "Use the NAS option for a network share.")
        info = dict(
            kind=key,
            folder=folder,
            source=fs["source"] if key == "nas" else "",
            filesystem=fs["fstype"],
        )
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

    def probe(self, choice):
        _, info, dirs = self.resolve(choice)
        return dict(**info, count=len(dirs))

    def _activate(self, path, info, dirs):
        if self.link:
            link = Path(self.link)
            if not link.is_symlink() or link.readlink() != path:
                temp = link.with_suffix(".new")
                temp.unlink(missing_ok=True)
                temp.symlink_to(path)
                temp.replace(link)
        self.selected = info
        self.directories = dirs
        self.checked = time.monotonic()
        self.available = True

    def save(self, db, location):
        path, info, dirs = location
        if db.execute(
            "SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"
        ).fetchone():
            raise HTTPException(
                409, "Wait for active jobs to finish before changing storage."
            )
        db.execute(
            "INSERT OR REPLACE INTO preferences VALUES ('storage',?)",
            (json.dumps(info),),
        )
        self._activate(path, info, dirs)
        return info

    def select(self, choice):
        with self.lock:
            location = self.resolve(choice)
            with transaction(self.path) as db:
                return self.save(db, location)

    def check_project(self, project):
        try:
            path = self.directories[project]
            if path.is_symlink() or not path.is_dir():
                raise OSError()
            with os.scandir(path) as entries:
                next(entries, None)
            info = mount(path)
            if (
                self.selected["kind"] == "nas"
                and info["source"] != self.selected["source"]
            ):
                raise OSError()
            return "Project filesystem is " + info["fstype"]
        except (OSError, KeyError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, "Cannot verify project storage.") from exc

    def refresh(self):
        with self.lock:
            if not self.selected:
                return {}, False
            if time.monotonic() - self.checked >= 3 or not hasattr(self, "available"):
                try:
                    self._activate(*self.inspect(self.selected))
                except (HTTPException, OSError, subprocess.SubprocessError):
                    self.directories = {}
                    self.available = False
                    self.checked = time.monotonic()
                    if self.link:
                        Path(self.link).unlink(missing_ok=True)
            return {p: ["Check storage"] for p in self.directories}, self.available
