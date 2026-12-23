#!/usr/bin/env python3
"""Compares the base image with what it was made from.

    check.py files                          inside a container: every file with
                                            its owner, rights and attributes
    check.py settings UPSTREAM.json NEW.json    two answers of docker image inspect
"""

import json
import os
import stat
import sys

# Docker puts these into every container itself.
MADE = ("/proc", "/sys", "/dev", "/etc/hosts", "/etc/hostname", "/etc/resolv.conf", "/.dockerenv", "/check.py")


def files(root="/"):
    for folder, folders, names in os.walk(root):
        folders.sort()
        folders[:] = [name for name in folders if os.path.join(folder, name) not in MADE]
        for name in sorted([*folders, *names]):
            path = os.path.join(folder, name)
            if path in MADE:
                continue
            info = os.lstat(path)
            link = os.readlink(path) if stat.S_ISLNK(info.st_mode) else ""
            size = info.st_size if stat.S_ISREG(info.st_mode) else 0
            more = {
                key: os.getxattr(path, key, follow_symlinks=False).hex()
                for key in sorted(os.listxattr(path, follow_symlinks=False))
            }
            yield f"{path} {info.st_mode:o} {info.st_uid}:{info.st_gid} {size} {link} {more or ''}".rstrip()


def differences(old, new):
    """What a program started from the new image would find changed."""
    old, new = old["Config"], new["Config"]
    found = []
    # Not the health check: the Dockerfile of Allmachine has its own.
    for key in ("User", "WorkingDir", "Entrypoint", "Cmd", "ExposedPorts", "Volumes", "StopSignal", "OnBuild"):
        if (old.get(key) or None) != (new.get(key) or None):
            found.append(f"{key}: {old.get(key)} became {new.get(key)}")
    if sorted(old.get("Env") or []) != sorted(new.get("Env") or []):
        found.append(f"Env: {sorted(set(old['Env']) ^ set(new['Env']))}")
    return found


def main():
    if sys.argv[1:] == ["files"]:
        print("\n".join(files()))
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "settings":
        images = []
        for name in sys.argv[2:]:
            with open(name) as file:
                images.append(json.load(file)[0])
        found = differences(*images)
        print("\n".join(found) or "The settings are the same.")
        return int(bool(found))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
