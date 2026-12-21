"""Install Ubuntu packages on behalf of the desktop user.

The desktop session cannot become root. This helper runs beside it as root and
accepts a short list of operations on exact package names over a local socket.
It takes no commands, URLs, versions or repositories, and it uses the package
sources the image already trusts.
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
    BUNDLED,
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


def install(request, choices):
    wanted = names(request)
    current = app_setup.user_packages()
    present = installed_packages()
    fresh = []
    for name in wanted:
        if name in current:
            continue
        if name in NAMES or name in BUNDLED:
            raise ValueError(
                name + " is managed from the dashboard. Choose it under Recreate."
            )
        if name in present:
            raise ValueError(name + " is already part of this desktop.")
        if not ubuntu_package(name):
            raise ValueError("Ubuntu has no installable package named " + name + ".")
        if needs_snap(name):
            raise ValueError(name + " needs snap, which cannot run in this desktop.")
        fresh.append(name)
    if not fresh:
        return dict(packages=current, note="Already installed.")
    if len(current) + len(fresh) > MAX_PACKAGES:
        raise ValueError(f"This desktop keeps at most {MAX_PACKAGES} added packages.")
    app_setup.install(set(fresh))
    return dict(packages=app_setup.save_packages({*current, *fresh}))


def remove(request, choices):
    wanted = names(request)
    current = app_setup.user_packages()
    if set(wanted) - set(current):
        raise ValueError("Only packages added from this desktop can be removed here.")
    present = installed_packages()
    targets = sorted(set(wanted) & present)
    if targets:
        try:
            app_setup.run("dpkg", "--remove", *targets)
        except subprocess.CalledProcessError as exc:
            raise ValueError(
                "Another installed package still needs one of these. Remove that one first."
            ) from exc
    return dict(packages=app_setup.save_packages(set(current) - set(wanted)))


def update(request, choices):
    current = app_setup.user_packages()
    targets = (set(choices) - {"hermes"}) | (set(current) & installed_packages())
    if targets:
        app_setup.install(targets)
    return dict(packages=current)


def refresh(request, choices):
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


def listing(request, choices):
    return dict(packages=app_setup.user_packages(), apps=sorted(choices))


OPERATIONS = dict(install=install, remove=remove, update=update, refresh=refresh)


def handle(request, choices, emit):
    """Run one request. emit receives progress lines; the reply is returned."""
    if not isinstance(request, dict):
        return dict(error="Invalid request.")
    op = request.get("op")
    if op == "list":
        return dict(ok=True, **listing(request, choices))
    if op not in OPERATIONS:
        return dict(error="Unsupported operation.")
    # A window fetching the package list on opening must not refuse a click.
    if not busy.acquire(timeout=180):
        return dict(error="Another package change is still running. Try again shortly.")
    app_setup.OUTPUT = emit
    try:
        return dict(ok=True, **OPERATIONS[op](request, choices))
    except ValueError as exc:
        return dict(error=str(exc))
    except subprocess.TimeoutExpired:
        return dict(error="The package manager took too long and was stopped.")
    except (OSError, subprocess.SubprocessError):
        return dict(error="The package manager reported an error. Read the log above.")
    finally:
        app_setup.OUTPUT = None
        busy.release()


def serve(choices, uid=1000, gid=1000):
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
            reply = handle(request, choices, emit)
            try:
                self.wfile.write(json.dumps(reply).encode() + b"\n")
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
