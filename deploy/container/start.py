"""Run the unprivileged dashboard and optional FUSE helper."""

import json
import os
import signal
import subprocess
import time
from pathlib import Path

from allmachine import graphics

state = Path("/var/lib/allmachine")
link = Path("/opt/allmachine/workspace")
link.mkdir(exist_ok=True)
for path, mode in ((state, 0o700), (link, 0o755)):
    os.chown(path, 19001, 19001)
    path.chmod(mode)
gid = int(os.environ.get("PROJECT_GID", "1000"))
if not 1 <= gid < 2**31:
    raise SystemExit("Set PROJECT_GID to the project's non-root group")
url = os.environ["PUBLIC_URL"].rstrip("/")
nodes = graphics.devices()
active = graphics.read_settings(state / "graphics.json", nodes)
children = []
stopping = False


def stop(*args):
    global stopping
    stopping = True


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
try:
    if os.environ.get("MACHINE_FOLDERS") == "1":
        if not Path("/dev/fuse").is_char_device():
            raise SystemExit(
                "Enable the machine folders Compose override to provide /dev/fuse."
            )
        children.append(
            subprocess.Popen(
                ["/usr/bin/python3", "-m", "container.mounts"],
                env={
                    "PATH": "/usr/bin:/bin",
                    "PYTHONUNBUFFERED": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
        )
    children.append(
        subprocess.Popen(
            ["/opt/allmachine/venv/bin/python", "-m", "allmachine.hosted"],
            user=19001,
            group=19001,
            extra_groups=sorted({1000, gid}),
            umask=0o077,
            env={
                "HOME": str(state),
                "PUBLIC_URL": url,
                "LAN_IP": os.environ.get("LAN_IP", ""),
                "LAN_HTTPS_PORT": os.environ.get("LAN_HTTPS_PORT", "8791"),
                "DESKTOP_HTTPS_PORT": os.environ.get("DESKTOP_HTTPS_PORT", "8792"),
                "LAN_HTTP_PORT": os.environ.get("LAN_HTTP_PORT", "8790"),
                "DESKTOP_URL": os.environ.get("DESKTOP_URL", ""),
                "APP_URL": os.environ.get("APP_URL", ""),
                "DEV_ACCOUNT": os.environ.get("DEV_ACCOUNT", ""),
                "BIND_ADDRESS": os.environ.get("BIND_ADDRESS", "127.0.0.1"),
                "PROJECT_GID": str(gid),
                "MANAGED_DESKTOPS": "1",
                "GRAPHICS": json.dumps({"active": active, "nodes": list(nodes)}),
                "PATH": "/usr/bin:/bin",
                "PYTHONUNBUFFERED": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
    )
    while not stopping and all(c.poll() is None for c in children):
        time.sleep(1)
    if not stopping and any(c.poll() not in (0, None) for c in children):
        raise SystemExit("Allmachine service exited unexpectedly")
finally:
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
