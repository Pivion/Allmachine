"""Install Ubuntu packages on behalf of the desktop user.

This helper runs beside the desktop session as root and accepts a short list
of operations on exact package names over a local socket. It takes no
commands, URLs, versions or repositories, and it uses the package sources the
image already trusts.

That keeps what gets installed predictable. It is not a wall between the
desktop user and root: the desktop image leaves most system files owned by
the desktop user, so the container, not this helper, is what confines a
desktop.
"""

import json
import os
import socket
import socketserver
import struct
import subprocess
import threading
from pathlib import Path

from allmachine.applications import (
    MAX_APPS,
    MAX_PACKAGES,
    NAMES,
    UBUNTU,
    installed_packages,
    ubuntu_package,
    valid_package,
)

from . import app_setup

SOCKET = Path("/run/allmachine-software/helper.sock")
BATCH = 20
busy = threading.Lock()


def names(request):
    values = request.get("packages")
    if (
        not isinstance(values, list)
        or not 1 <= len(values) <= BATCH
        or not all(valid_package(v) for v in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError(f"Name between 1 and {BATCH} Ubuntu packages.")
    return values


def needs_snap(name):
    record = subprocess.run(
        ["apt-cache", "depends", "--important", name],
        capture_output=True,
        text=True,
        timeout=20,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    ).stdout
    return any(line.split()[-1:] == ["snapd"] for line in record.splitlines())


def reply(apps, packages, **more):
    return dict(apps=sorted(apps), packages=sorted(packages), **more)


def install(request):
    wanted = names(request)
    apps, packages = app_setup.selection()
    present = installed_packages()
    fresh_apps, fresh_packages = [], []
    for name in wanted:
        if name in apps or name in packages:
            continue
        if name == "hermes":
            raise ValueError(
                "Hermes is set up when a desktop is created. Choose it in the dashboard under Recreate."
            )
        if name in present:
            raise ValueError(name + " is already part of this desktop.")
        if name in NAMES:
            # A catalog app. Its trusted source, vendor or Ubuntu, is known.
            fresh_apps.append(name)
            continue
        if not ubuntu_package(name):
            raise ValueError("Ubuntu has no installable package named " + name + ".")
        if needs_snap(name):
            raise ValueError(name + " needs snap, which cannot run in this desktop.")
        fresh_packages.append(name)
    if not fresh_apps and not fresh_packages:
        return reply(apps, packages, note="Already installed.")
    if len(apps) + len(fresh_apps) > MAX_APPS:
        raise ValueError(f"This desktop keeps at most {MAX_APPS} catalog apps.")
    if len(packages) + len(fresh_packages) > MAX_PACKAGES:
        raise ValueError(f"This desktop keeps at most {MAX_PACKAGES} added packages.")
    app_setup.install({*fresh_apps, *fresh_packages})
    return app_setup.save_selection(
        {*apps, *fresh_apps}, {*packages, *fresh_packages}
    )


def remove(request):
    wanted = set(names(request))
    apps, packages = app_setup.selection()
    if wanted - set(apps) - set(packages):
        raise ValueError(
            "Only apps chosen for this desktop or added from inside it can be removed."
        )
    if "hermes" in wanted:
        raise ValueError(
            "Hermes lives in the home folder. Deselect it in the dashboard under Recreate."
        )
    present = installed_packages()
    targets = wanted & present
    if "vim" in targets:
        targets.update(present & {"vim-common", "vim-runtime"})
    if targets:
        try:
            app_setup.run("dpkg", "--remove", *sorted(targets))
        except subprocess.CalledProcessError as exc:
            raise ValueError(
                "Another installed package still needs one of these. Remove that one first."
            ) from exc
    return app_setup.save_selection(set(apps) - wanted, set(packages) - wanted)


def update(request):
    apps, packages = app_setup.selection()
    targets = (set(apps) - {"hermes"}) | (set(packages) & installed_packages())
    if targets:
        app_setup.install(targets)
    return reply(apps, packages)


def refresh(request):
    app_setup.run(
        "apt-get",
        "-o",
        "Dir::Etc::sourcelist=" + UBUNTU,
        "-o",
        "Dir::Etc::sourceparts=-",
        "-o",
        "Acquire::Retries=2",
        "-o",
        "Acquire::http::Timeout=30",
        "update",
    )
    return {}


def listing(request):
    apps, packages = app_setup.selection()
    # The catalog's names, so the window can find and label vendor apps that
    # Ubuntu's own index does not carry.
    return reply(apps, packages, catalog=NAMES)


OPERATIONS = dict(install=install, remove=remove, update=update, refresh=refresh)


def handle(request, emit):
    """Run one request. emit receives progress lines; the reply is returned."""
    if not isinstance(request, dict):
        return dict(error="Invalid request.")
    op = request.get("op")
    if op == "list":
        return dict(ok=True, **listing(request))
    if op not in OPERATIONS:
        return dict(error="Unsupported operation.")
    # A window fetching the package list on opening must not refuse a click.
    if not busy.acquire(timeout=180):
        return dict(error="Another package change is still running. Try again shortly.")
    app_setup.OUTPUT = emit
    try:
        return dict(ok=True, **OPERATIONS[op](request))
    except ValueError as exc:
        return dict(error=str(exc))
    except subprocess.TimeoutExpired:
        return dict(error="The package manager took too long and was stopped.")
    except (OSError, subprocess.SubprocessError):
        return dict(error="The package manager reported an error. Read the log above.")
    finally:
        app_setup.OUTPUT = None
        busy.release()


def serve(uid=1000, gid=1000):
    """Listen for the desktop user. Returns the server; call serve_forever on it."""

    class Connection(socketserver.StreamRequestHandler):
        def handle(self):
            creds = self.request.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            peer = struct.unpack("3i", creds)[1]
            if peer not in (0, uid):
                return

            def emit(line):
                try:
                    self.wfile.write(json.dumps(dict(log=line)).encode() + b"\n")
                    self.wfile.flush()
                except OSError:
                    pass  # The window closed. The operation still finishes.

            try:
                request = json.loads(self.rfile.readline(8192))
            except ValueError:
                request = None
            answer = handle(request, emit)
            try:
                self.wfile.write(json.dumps(answer).encode() + b"\n")
            except OSError:
                pass

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

    SOCKET.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    SOCKET.unlink(missing_ok=True)
    server = Server(str(SOCKET), Connection)
    os.chown(SOCKET, 0, gid)
    SOCKET.chmod(0o660)
    return server
