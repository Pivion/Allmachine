"""Versioned Linux launcher updates from the configured HTTPS server."""

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from queue import SimpleQueue
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from .common import web_url

VERSION = "0.6.1"
COSMIC_HELPER = "1.16.2-cosmic2"
MODULES = (
    "__init__.py",
    "common.py",
    "client.py",
    "worker.py",
    "linux.py",
    "updates.py",
)
MAX_SIZE = 2 * 1024 * 1024


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read(origin, endpoint, limit):
    address = web_url(origin, origin=True)
    with build_opener(DirectOnly()).open(
        Request(
            address + "/api/" + endpoint,
            headers={
                "User-Agent": f"Allmachine-Launcher/{VERSION} (Linux)",
                "Accept": "application/json, application/zip",
            },
        ),
        timeout=10,
    ) as response:
        result = response.read(limit + 1)
        if len(result) > limit:
            raise ValueError("Update exceeds size limit.")
        return result


def version(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{1,8}\.\d{1,8}\.\d{1,8}", value
    ):
        raise ValueError("Invalid launcher version.")
    return tuple(map(int, value.split(".")))


def check(origin):
    info = json.loads(read(origin, "launcher-version", 4096))
    if version(info["version"]) <= version(VERSION):
        return None
    if not re.fullmatch(r"[a-f0-9]{64}", info["sha256"]):
        raise ValueError("Invalid update checksum.")
    return info


def install(origin, info, base):
    if version(info["version"]) <= version(VERSION):
        raise ValueError("A newer launcher is required.")
    data = read(origin, "launcher-update", MAX_SIZE)
    if hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise ValueError("The server package changed. Check for updates again.")
    target = base / "allmachine"
    if (
        not (base / "site.json").is_file()
        or target.is_symlink()
        or any(p.name not in (*MODULES, "__pycache__") for p in target.iterdir())
    ):
        raise ValueError("Install the standard Linux client before updating.")
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        staged = Path(tmp) / "new"
        staged.mkdir()
        with ZipFile(io.BytesIO(data)) as package:
            if (
                sorted(package.namelist()) != sorted(MODULES)
                or sum(f.file_size for f in package.infolist()) > MAX_SIZE
            ):
                raise ValueError("Unexpected update contents.")
            for name in MODULES:
                source = package.read(name)
                compile(source, name, "exec")
                (staged / name).write_bytes(source)
        # Keep a complete previous copy until the new package is in place.
        previous = Path(tmp) / "previous"
        target.rename(previous)
        try:
            staged.rename(target)
        except BaseException:
            previous.rename(target)
            raise


def update_bar(root, frame, config):
    from tkinter import messagebox, ttk

    origin = config.get("updates_url", config["url"])
    base = Path(__file__).resolve().parents[1]
    incoming = SimpleQueue()
    row = ttk.Frame(frame)
    row.pack(fill="x", pady=(12, 0))
    caption = ttk.Label(row, text="Launcher " + VERSION)
    caption.pack(side="left")
    button = ttk.Button(row, text="Check for updates")
    button.pack(side="right")

    def start(info=None, automatic=False):
        button.configure(state="disabled")
        caption.configure(text="Installing…" if info else "Checking for updates…")

        def fetch():
            try:
                if info:
                    install(origin, info, base)
                    incoming.put(("installed", None))
                else:
                    incoming.put(("available", check(origin)))
            except Exception as exc:
                incoming.put(("error", str(exc)))

        threading.Thread(target=fetch, daemon=True).start()

        def result():
            if incoming.empty():
                root.after(100, result)
                return
            state, value = incoming.get()
            button.configure(state="normal", text="Check for updates", command=start)
            if state == "installed":
                root.destroy()
                os.execv(sys.executable, [sys.executable, str(base / "run.py")])
            elif state == "error":
                caption.configure(text="Launcher " + VERSION)
                if not automatic:
                    messagebox.showwarning(
                        "Allmachine",
                        "Updates require a trusted HTTPS server with updates enabled.\n"
                        + value,
                    )
            elif value:
                caption.configure(text="Launcher " + VERSION)
                button.configure(
                    text="Update to " + value["version"], command=lambda: start(value)
                )
            else:
                caption.configure(text="Up to date · " + VERSION)

        root.after(100, result)

    button.configure(command=start)
    if config.get("check_updates", True) and origin.startswith("https://"):
        start(automatic=True)
