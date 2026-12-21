"""Application choices are package IDs. The catalog never contains shell commands."""

import json
import os
import re
import subprocess

from .common import label

GROUPS = {
    "Agents": {
        "chatgpt": "Codex in ChatGPT",
        "claude-desktop": "Claude Desktop & Code",
        "hermes": "Hermes Desktop",
    },
    "Browsers": {"google-chrome-stable": "Google Chrome", "firefox": "Firefox"},
    "Editors": {
        "code": "Visual Studio Code",
        "geany": "Geany",
        "neovim": "Neovim",
        "vim": "Vim",
        "gnome-text-editor": "Text Editor",
        "kate": "Kate",
    },
    "Development": {
        "gh": "GitHub CLI",
        "gitg": "Gitg",
        "cmake": "CMake",
        "ninja-build": "Ninja",
        "clang": "Clang",
        "gdb": "GDB",
        "lldb": "LLDB",
        "sqlitebrowser": "DB Browser for SQLite",
        "postgresql-client": "PostgreSQL client",
        "shellcheck": "ShellCheck",
        "ripgrep": "ripgrep",
        "valgrind": "Valgrind",
        "meld": "Meld",
    },
    "Languages": {
        "python3-pip": "Python pip",
        "nodejs": "Node.js",
        "npm": "npm",
        "golang-go": "Go",
        "cargo": "Rust and Cargo",
        "default-jdk": "OpenJDK",
        "ruby-full": "Ruby",
        "php-cli": "PHP CLI",
    },
    "Design & games": {
        "godot3": "Godot 3",
        "blender": "Blender",
        "gimp": "GIMP",
        "inkscape": "Inkscape",
        "krita": "Krita",
        "kicad": "KiCad",
    },
    "Desktop": {
        "pcmanfm-qt": "PCManFM-Qt",
        "gnome-console": "Console",
        "htop": "htop",
        "nvtop": "nvtop",
        "resources": "Resources",
        "file-roller": "Archive Manager",
        "loupe": "Image Viewer",
        "gnome-calculator": "Calculator",
        "papers": "Document Viewer",
        "amberol": "Amberol",
    },
}
NAMES = {k: v for apps in GROUPS.values() for k, v in apps.items()}
# Only desktop applications in our image can be targets for removal.
BASE = frozenset(
    {"google-chrome-stable", "firefox", "vim", "gnome-text-editor", *GROUPS["Desktop"]}
)
BUNDLED = frozenset(GROUPS["Agents"])
VENDOR = BUNDLED | {"code", "google-chrome-stable", "firefox"}
MAX_APPS = 64
UBUNTU = "/etc/apt/sources.list.d/ubuntu.sources"
APT_OPTIONS = [
    "-o",
    "Dir::Etc::sourcelist=" + UBUNTU,
    "-o",
    "Dir::Etc::sourceparts=-",
    "-o",
    "Dir::Cache::pkgcache=",
    "-o",
    "Dir::Cache::srcpkgcache=",
]


def valid_package(key):
    # A trailing +/- changes apt-get's action. No versions, globs or paths.
    return isinstance(key, str) and bool(
        re.fullmatch(r"[a-z0-9][a-z0-9.+-]{0,62}[a-z0-9]", key)
    )


def validate_packages(ids, *, pinned=frozenset()):
    if (
        not isinstance(ids, list)
        or len(ids) > MAX_APPS + len(pinned)
        or not all(valid_package(k) for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Choose valid applications from the catalog.")
    choices = set(ids) - pinned
    if len(choices) > MAX_APPS:
        raise ValueError(f"Choose at most {MAX_APPS} optional applications.")
    return sorted(choices)


MAX_PACKAGES = 200


def validate_user_packages(ids):
    """Ubuntu packages installed from inside a desktop, outside the catalog."""
    if (
        not isinstance(ids, list)
        or len(ids) > MAX_PACKAGES
        or not all(valid_package(k) for k in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("Invalid desktop package list.")
    return sorted(ids)


def installed_packages():
    try:
        lines = subprocess.check_output(
            ["dpkg-query", "-W", "-f=" + r"${Package} ${db:Status-Status}\n"],
            text=True,
            timeout=10,
        )
        return {s.split()[0] for s in lines.splitlines() if s.endswith(" installed")}
    except (OSError, subprocess.SubprocessError):
        return set()


def ubuntu_package(key):
    if not valid_package(key):
        return False
    try:
        reply = subprocess.run(
            ["apt-cache", *APT_OPTIONS, "show", "--no-all-versions", key],
            capture_output=True,
            timeout=12,
            text=True,
            errors="replace",
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return any(
        "Package: " + key in record.splitlines()
        and "\nFilename: pool/" in record
        and "transitional package" not in record.lower()
        for record in reply.stdout.split("\n\n")
    )


class Catalog:
    def __init__(self, path, bundled):
        self.path = path
        self.base = BASE | (BUNDLED if bundled else set())
        installed = self.installed = installed_packages()
        self.pinned = installed & (set(NAMES) - BASE - BUNDLED)
        self.pinned.update(
            k
            for k in os.environ.get("APT_PACKAGES", "").split()
            if valid_package(k) and k in installed and k not in BASE | BUNDLED
        )
        from .accounts import transaction

        with transaction(path) as db:
            row = db.execute(
                "SELECT value FROM preferences WHERE name='app_catalog'"
            ).fetchone()
            self.extra = json.loads(row[0]) if row else {}
        self.pinned.update(self.installed.intersection(self.extra))

    def defaults(self, main=False):
        initial = set(self.base) | self.pinned
        if not main:
            initial.discard("hermes")
        return sorted(initial)

    def options(self, values):
        if not isinstance(values, dict):
            raise ValueError("Invalid desktop options.")
        data = values.copy()
        if "apps" not in data and type(data.get("hermes")) is bool:
            requested = data.pop("hermes")
            data["apps"] = self.defaults()
            if requested:
                data["apps"].append("hermes")
        # Only persist optional choices. Packages required by the image can
        # change on upgrades and must not consume the per-desktop limit.
        apps = validate_packages(data.get("apps"), pinned=self.pinned)
        if set(apps) - NAMES.keys() - self.extra.keys():
            raise ValueError("Add the package to the application catalog first.")
        data["apps"] = apps
        # Desktops saved before in-desktop installs existed have neither key.
        data["packages"] = validate_user_packages(data.get("packages", []))
        data.setdefault("software", False)
        data.setdefault("control", "off")
        return data

    def describe(self):
        names = {**self.extra, **NAMES}
        return dict(
            defaults=self.defaults(),
            entries=[
                dict(
                    id=key,
                    name=names.get(key, key),
                    category=next(
                        (group for group, apps in GROUPS.items() if key in apps),
                        "Added",
                    ),
                    pinned=key in self.pinned,
                    included=key in self.base - {"hermes"} or key in self.pinned,
                )
                for key in dict.fromkeys([*NAMES, *self.extra, *sorted(self.pinned)])
            ],
        )

    def add(self, name, key):
        if not label(name) or len(name) > 48 or not valid_package(key):
            raise ValueError("Enter a display name and one Ubuntu package name.")
        if key in NAMES or key in self.pinned or key in self.extra:
            raise ValueError("This application is already in the catalog.")
        if len(self.extra) >= 150:
            raise ValueError("Custom catalog limit reached.")
        if not ubuntu_package(key):
            raise ValueError(
                "No installable Ubuntu package with that exact name was found in the image’s package index."
            )
        data = {**self.extra, key: name}
        from .accounts import transaction

        with transaction(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('app_catalog',?)",
                (json.dumps(data),),
            )
        self.extra = data
        if key in self.installed:
            self.pinned.add(key)
        return dict(id=key)
