"""What a cloud app may consist of. Shared by the dashboard, the manager and the
program that starts an app inside its container.

An app is code an agent wrote and nobody has reviewed. Its manifest is checked
here and its archive is written anew, so that what reaches Docker is a plain
list of files and folders, whatever was sent.
"""

import gzip
import json
import re
import tarfile
import tempfile
import zlib
from pathlib import Path

MANIFEST = "allmachine-app.json"
LIMIT = 20  # apps of one installation
PACKED = 100 * 1024 * 1024  # bytes of an archive as it is sent
UNPACKED = 300 * 1024 * 1024  # bytes of all files in it
FILES = 20000
ICON = 256 * 1024
# Where an app calls Allmachine from inside its container.
API_PORT = 8099
CORES = 0.5
MEMORY = 512  # megabytes
BLOCK = 512


def valid_app(key):
    return isinstance(key, str) and bool(re.fullmatch(r"a[a-f0-9]{16}", key))


def text(value, limit):
    return isinstance(value, str) and len(value) <= limit and value.isprintable()


def inside(name):
    """The parts of a relative path that stays in its folder, or an error."""
    parts = name.split("/")
    if (
        not text(name, 200)
        or "\\" in name
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError(f"The path {name[:80]!r} cannot be used.")
    return parts


def manifest(source):
    """The checked manifest of an app, with a value for everything optional."""
    if len(source) > 65536:
        raise ValueError(f"{MANIFEST} is too large.")
    try:
        data = json.loads(source)
    except (ValueError, RecursionError):
        raise ValueError(f"{MANIFEST} is not valid JSON.") from None
    if not isinstance(data, dict):
        raise ValueError(f"{MANIFEST} has to hold an object.")
    data = {"description": "", "icon": "", **data}
    for key in data:
        if key not in ("name", "description", "icon", "run", "port"):
            raise ValueError(f"{MANIFEST}: {key[:40]!r} is not known here.")
    if not text(data.get("name"), 48) or not data["name"].strip():
        raise ValueError(f"{MANIFEST}: give a name of up to 48 characters.")
    if not text(data["description"], 200):
        raise ValueError(f"{MANIFEST}: keep the description to one line of 200 characters.")
    run = data.get("run")
    if (
        not isinstance(run, list)
        or not 1 <= len(run) <= 32
        or any(not isinstance(part, str) or "\0" in part for part in run)
        or not run[0]
        or sum(map(len, run)) > 2000
    ):
        raise ValueError(f'{MANIFEST}: write run as a list, such as ["python3", "server.py"].')
    port = data.get("port")
    if type(port) is not int or not 1024 <= port <= 65535 or port == API_PORT:
        raise ValueError(f"{MANIFEST}: choose a port from 1024 to 65535, except {API_PORT}.")
    if data["icon"] != "":
        try:
            inside(data["icon"])
        except (ValueError, AttributeError):
            raise ValueError(f"{MANIFEST}: the icon is a file in the app's folder.") from None
    return data


def unzip(source, target):
    """Decompress into target, with an end to it."""
    size = 0
    try:
        with gzip.open(source) as packed:
            while chunk := packed.read(1024 * 1024):
                size += len(chunk)
                if size > UNPACKED + FILES * 2 * BLOCK:
                    raise ValueError("The app is too large.")
                target.write(chunk)
    except (OSError, EOFError, zlib.error):
        raise ValueError("The archive is damaged.") from None
    target.seek(0)


def scan(file):
    """Look at the raw entries before tarfile does.

    tarfile reads some kinds of entries whole into memory and follows their
    instructions. Only files, folders and long names get as far as that.
    """
    count = 0
    while (head := file.read(BLOCK)) and head != b"\0" * BLOCK:
        try:
            size = tarfile.nti(head[124:136])
        except (tarfile.HeaderError, IndexError):
            raise ValueError("The archive is damaged.") from None
        kind = head[156:157]
        if len(head) < BLOCK or size < 0 or kind == b"L" and size > 4096:
            raise ValueError("The archive is damaged.")
        if kind not in (b"0", b"\0", b"5", b"L"):
            raise ValueError("An app holds only files and folders, no links or devices.")
        count += kind != b"L"
        if count > FILES:
            raise ValueError(f"The app has more than {FILES} files.")
        file.seek((size + BLOCK - 1) // BLOCK * BLOCK, 1)
    file.seek(0)


def clean(name, **values):
    info = tarfile.TarInfo(name)
    for key, value in values.items():
        setattr(info, key, value)
    return info


def repack(source, target):
    """Write a sent archive anew, uncompressed. Returns the manifest and the icon.

    Only names and contents are taken over: owner, dates and special bits are
    set here, and a name that leaves the folder or comes twice is refused.
    """
    if Path(source).stat().st_size > PACKED:
        raise ValueError("The app is too large.")
    with tempfile.TemporaryFile(dir=Path(target).parent) as plain:
        unzip(source, plain)
        scan(plain)
        try:
            return _rewrite(plain, target)
        except (tarfile.TarError, EOFError):
            raise ValueError("The archive is damaged.") from None


def _rewrite(plain, target):
    known, total = {}, 0
    with (
        tarfile.open(fileobj=plain, mode="r:") as old,
        tarfile.open(target, "w:", format=tarfile.GNU_FORMAT) as new,
    ):
        for item in old:
            name = item.name.removeprefix("./").rstrip("/")
            if item.isdir() and name in ("", "."):
                continue
            parts = inside(name)
            for i in range(1, len(parts) + item.isdir()):
                folder = "/".join(parts[:i])
                if known.get(folder) == "file":
                    raise ValueError(f"{folder[:80]!r} is a file and a folder.")
                if folder not in known:
                    known[folder] = "folder"
                    new.addfile(clean(folder, type=tarfile.DIRTYPE, mode=0o755))
            if item.isdir():
                continue
            if name in known:
                raise ValueError(f"{name[:80]!r} comes twice.")
            known[name] = "file"
            total += item.size
            if total > UNPACKED:
                raise ValueError("The app is too large.")
            mode = 0o755 if item.mode & 0o111 else 0o644
            new.addfile(clean(name, size=item.size, mode=mode), old.extractfile(item))
        if known.get(MANIFEST) != "file":
            raise ValueError(f"The folder has no {MANIFEST}.")
        checked = manifest(old.extractfile(_member(old, MANIFEST)).read(65537))
        return checked, _icon(old, known, checked["icon"])


def _member(tar, name):
    return next(m for m in tar if m.isreg() and m.name.removeprefix("./") == name)


def _icon(tar, known, name):
    if not name:
        return None
    # Only the dashboard gets here; the others lack what the chat needs.
    from .chat import image_type

    if known.get(name) == "file":
        data = tar.extractfile(_member(tar, name)).read(ICON + 1)
        if len(data) <= ICON and image_type(data) in ("png", "jpeg", "webp"):
            return data
    raise ValueError("The icon has to be a PNG, JPEG or WebP file of up to 256 KB.")
