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

from .homeassistant import DEVICE
from .truenas import DATASET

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


def app_pattern(value, setting="APP_URL"):
    """APP_URL, such as https://app-*.example.com, where * becomes an app's ID.

    Every app gets a hostname of its own that way, which is what keeps its
    pages apart from the dashboard, the desktops and each other. DESKTOP_URL
    can be one too, with a desktop's ID, which is as long at most.
    """
    found = re.fullmatch(
        r"https://([a-z0-9-]*)\*([a-z0-9-]*)((?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)(:[0-9]{1,5})?/?",
        value if isinstance(value, str) else "",
    )
    if (
        not found
        or found[1].startswith("-")
        or found[2].endswith("-")
        # An ID has 17 characters, and one name in an address at most 63.
        or len(found[1] + found[2]) > 63 - 17
    ):
        raise ValueError(
            f"{setting} must look like https://{'app' if setting == 'APP_URL' else 'desktop'}-*.example.com, with one * in the first part of the name."
        )
    return value.rstrip("/")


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


def slug(name):
    """An app's name as it is written in a command."""
    return re.sub(r"[\W_]+", "-", name.casefold()).strip("-")


def wrong(text):
    raise ValueError(f"{MANIFEST}: {text}")


def fields(item, known, what):
    if not isinstance(item, dict):
        wrong(f"{what} has to be an object.")
    for key in item:
        if key not in known:
            wrong(f"{what}: {key[:40]!r} is not known here.")


def options(about, what):
    """A choice has a list of options, and nothing else has one."""
    value = about.get("options")
    if (about["type"] == "choice") != ("options" in about) or "options" in about and (
        not isinstance(value, list)
        or not 1 <= len(value) <= 50
        or not all(text(option, 80) for option in value)
    ):
        wrong(f"{what}: a choice, and nothing else, has a list of options.")


def word(value, what, seen):
    """A name that code uses, once in its list."""
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", value):
        wrong(f"write {what} {str(value)[:40]!r} with lowercase letters, digits and _.")
    if value in seen:
        wrong(f"{what} {value} is there twice.")
    seen.add(value)
    return value


def buttons(value):
    """The checked action buttons on an app's card."""
    if not isinstance(value, list) or len(value) > 4:
        wrong("actions is a list of up to 4 buttons.")
    result, seen = [], set()
    for item in value:
        fields(item, ("id", "label", "confirm"), "a button in actions")
        key = word(item.get("id"), "the button", seen)
        if not text(item.get("label"), 30) or not item["label"].strip():
            wrong(f"give the button {key} a label of up to 30 characters.")
        if not text(item.get("confirm", ""), 200):
            wrong(f"the button {key}: confirm is a question in one line.")
        result.append(dict(id=key, label=item["label"], confirm=item.get("confirm", "")))
    return result


EMPTY = dict(text="", number=0, switch=False, secret="")


def fits(field, value):
    """Whether a setting can have this value."""
    kind = field["type"]
    if kind == "switch":
        return type(value) is bool
    if kind == "number":
        return type(value) in (int, float) and abs(value) < 10**15
    if kind == "choice":
        return value in field["options"]
    return isinstance(value, str) and len(value) <= 4000 and "\0" not in value


def preferences(value):
    """The checked settings an app asks an administrator for."""
    if not isinstance(value, list) or len(value) > 20:
        wrong("settings is a list of up to 20 fields.")
    result, seen = [], set()
    for item in value:
        fields(
            item, ("key", "label", "type", "description", "default", "options"), "a field in settings"
        )
        key = word(item.get("key"), "the setting", seen)
        what = f"the setting {key}"
        if item.get("type") not in ("text", "number", "switch", "choice", "secret"):
            wrong(f"{what} needs the type text, number, switch, choice or secret.")
        if not text(item.get("label"), 60) or not item["label"].strip():
            wrong(f"{what} needs a label of up to 60 characters.")
        if not text(item.get("description", ""), 200):
            wrong(f"{what}: description is one line.")
        options(item, what)
        first = item["options"][0] if item["type"] == "choice" else EMPTY[item["type"]]
        item = {"description": "", "default": first, **item}
        if not fits(item, item["default"]) or item["type"] == "secret" and item["default"]:
            wrong(f"{what}: that default does not fit. A secret has none.")
        result.append(item)
    return result


# What an app can ask for: what it is limited to, and whether it is high risk,
# which takes the administrator's password and holds back new versions.
PERMISSIONS = {
    "viewer.read": ((), False),
    "machines.read": ((), False),
    "files.read": (("project",), False),
    "files.write": (("project",), True),
    "commands.run": (("machine", "project"), True),
    "desktops.control": (("desktop",), True),
    "internet": (("host",), True),
    "notify": ((), False),
    "nas.read": ((), False),
    "nas.snapshot": (("dataset",), False),
    "home.read": (("device",), False),
    "home.switch": (("device",), True),
}
# What earlier versions had. An app that still asks for it goes on without.
RETIRED = ("chat.read", "chat.post", "chat.mention")
# What each one really allows, in Allmachine's words and not the app's.
MEANS = {
    "viewer.read": "See the name and role of whoever has the app open.",
    "machines.read": "See the names of all machines, whether they are online and how busy they are.",
    "files.read": "Read every file in the project {project}.",
    "files.write": "Create, change and delete files in the project {project}.",
    "commands.run": "Run any program on the machine {machine}, with everything the account of its Allmachine client can reach.",
    "desktops.control": "Start, stop and restart the cloud desktop {desktop}.",
    "internet": "Exchange data with https://{host}. Whatever the app can read, it can send there.",
    "nas.read": "See the pools, datasets, alerts and backup tasks of your TrueNAS.",
    "nas.snapshot": "Take snapshots of {dataset} on your TrueNAS, up to 50 at a time. It cannot delete any.",
    "home.read": "Read {device} in your Home Assistant.",
    "home.switch": "Read {device} in your Home Assistant and switch it at any time.",
    "notify": "Send messages to your phone through Gotify, up to 20 an hour. Each carries the name of the app.",
}
# The same in a few words, for a list of them.
BRIEF = {
    "viewer.read": "See the visitor's name and role",
    "machines.read": "See all machines and their load",
    "files.read": "Read files in {project}",
    "files.write": "Change and delete files in {project}",
    "commands.run": "Run any program on {machine}",
    "desktops.control": "Start and stop {desktop}",
    "internet": "Exchange data with {host}",
    "notify": "Send messages to your phone",
    "nas.read": "See the state of your TrueNAS",
    "nas.snapshot": "Take snapshots of {dataset}",
    "home.read": "Read {device}",
    "home.switch": "Switch {device}",
}


def high_risk(item):
    return PERMISSIONS[item["use"]][1]


def permission_key(item):
    """One permission with its limits, as it is stored and named in requests."""
    return json.dumps([item["use"], *[item[name] for name in PERMISSIONS[item["use"]][0]]])


def describe_permission(item):
    said = MEANS[item["use"]].format(**item)
    if item["use"] == "commands.run" and item["project"]:
        said += f" It starts in the project {item['project']}, which does not hold it there."
    return said


def brief_permission(item):
    return BRIEF[item["use"]].format(**item)


def host_name(value):
    """A full name on the internet: no address, no pattern, no port."""
    part = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    return len(value) <= 253 and bool(re.fullmatch(rf"(?:{part}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]", value))


def permissions(value):
    """The checked list of what an app asks for."""
    if not isinstance(value, list) or len(value) > 30:
        wrong("permissions is a list of up to 30 items.")
    result, seen = [], set()
    for item in value:
        use = item.get("use") if isinstance(item, dict) else None
        if use in RETIRED:
            continue
        if not isinstance(use, str) or use not in PERMISSIONS:
            wrong(f"there is no permission {str(use)[:40]!r}. See allmachine app permissions.")
        limits = PERMISSIONS[use][0]
        what = f"the permission {use}"
        fields(item, ("use", "reason", "optional", *limits), what)
        if not text(item.get("reason"), 200) or not item["reason"].strip():
            wrong(f"{what} needs a reason of one line.")
        if type(item.get("optional", False)) is not bool:
            wrong(f"{what}: optional is true or false.")
        item = {"optional": False, **item}
        for name in limits:
            if name == "project" and use == "commands.run":
                item.setdefault(name, "")
                if item[name] == "":
                    continue
            found = item.get(name)
            if (
                not text(found, 253 if name == "host" else 128)
                or not found.strip()
                or found != found.strip()
                or "/" in found and name != "dataset"
                or name == "dataset" and not DATASET.fullmatch(found)
                or name == "host" and not host_name(found)
                or name == "device" and not DEVICE.fullmatch(found)
            ):
                wrong(
                    f"{what} needs a host such as api.example.com."
                    if name == "host"
                    else f"{what} needs a device such as light.desk."
                    if name == "device"
                    else f"{what} needs the name of a {name}."
                )
        key = permission_key(item)
        if key in seen:
            wrong(f"{what} is there twice.")
        seen.add(key)
        result.append(item)
    return result


def functions(value):
    """The checked functions an app offers to agents."""

    if not isinstance(value, list) or len(value) > 30:
        wrong("apis is a list of up to 30 functions.")
    result, names = [], set()
    for item in value:
        fields(item, ("name", "description", "parameters"), "a function in apis")
        name = word(item.get("name"), "the function", names)
        if not text(item.get("description"), 300) or not item["description"].strip():
            wrong(f"give {name} a description in one line, for the agents that choose it.")
        given = item.get("parameters", {})
        if not isinstance(given, dict) or len(given) > 20:
            wrong(f"{name} takes an object of up to 20 parameters.")
        parameters = {}
        for key, about in given.items():
            what = f"the parameter {key[:40]!r} of {name}"
            word(key, "the parameter", set())
            fields(about, ("type", "description", "required", "options"), what)
            about = {"description": "", "required": False, **about}
            if about.get("type") not in ("text", "number", "switch", "choice"):
                wrong(f"{what} needs the type text, number, switch or choice.")
            if not text(about["description"], 200) or type(about["required"]) is not bool:
                wrong(f"{what}: description is one line, required is true or false.")
            options(about, what)
            parameters[key] = about
        result.append(dict(name=name, description=item["description"], parameters=parameters))
    return result


def arguments(function, given):
    """The values of a call, turned into what the function declared."""
    declared = function["parameters"]
    if not isinstance(given, dict):
        raise ValueError("Give the parameters as NAME=VALUE.")
    for key in given:
        if key not in declared:
            known = ", ".join(declared) or "none"
            raise ValueError(f"{function['name']} has no parameter {str(key)[:40]!r}. It takes: {known}.")
    result = {}
    for key, about in declared.items():
        if key not in given:
            if about["required"]:
                raise ValueError(f"{function['name']} needs the parameter {key}.")
            continue
        value = given[key]
        if not isinstance(value, str) or len(value) > 4000:
            raise ValueError(f"{key} is a text of up to 4000 characters.")
        if about["type"] == "number":
            if not re.fullmatch(r"-?[0-9]{1,15}(\.[0-9]{1,15})?", value):
                raise ValueError(f"{key} has to be a number.")
            value = float(value) if "." in value else int(value)
        elif about["type"] == "switch":
            if value.lower() not in ("yes", "no", "true", "false", "on", "off"):
                raise ValueError(f"{key} has to be yes or no.")
            value = value.lower() in ("yes", "true", "on")
        elif about["type"] == "choice" and value not in about["options"]:
            raise ValueError(f"{key} has to be one of: {', '.join(about['options'])}.")
        result[key] = value
    return result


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
    data = {"description": "", "icon": "", "apis": [], "actions": [], "settings": [], "permissions": [], **data}
    for key in data:
        if key not in (
            "name", "description", "icon", "run", "port", "apis", "actions", "settings",
            "permissions",
        ):
            raise ValueError(f"{MANIFEST}: {key[:40]!r} is not known here.")
    if not text(data.get("name"), 48) or not slug(data["name"]):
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
    data["apis"] = functions(data["apis"])
    data["actions"] = buttons(data["actions"])
    data["settings"] = preferences(data["settings"])
    data["permissions"] = permissions(data["permissions"])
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
        if kind == b"5" and size:
            # tarfile takes what follows a folder for the next entry.
            raise ValueError("The archive is damaged.")
        if kind not in (b"0", b"5", b"L"):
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
            if not item.isreg():
                raise ValueError("An app holds only files and folders, no links or devices.")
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


def image_type(data):
    """What an image is by its first bytes; None for anything a page should not show."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _icon(tar, known, name):
    if not name:
        return None
    if known.get(name) == "file":
        data = tar.extractfile(_member(tar, name)).read(ICON + 1)
        if len(data) <= ICON and image_type(data):
            return data
    raise ValueError("The icon has to be a PNG, JPEG or WebP file of up to 256 KB.")
