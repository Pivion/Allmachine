"""Keep server credentials outside of the desktop user and supervise both services."""

import json
import os
import secrets
import signal
import subprocess
import threading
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
internal = secrets.token_urlsafe(36)
home = Path("/home/ubuntu")
desktop_env = dict(
    os.environ,
    HOME=str(home),
    USER="ubuntu",
    LOGNAME="ubuntu",
    SELKIES_ENABLE_BASIC_AUTH="true",
    SELKIES_BASIC_AUTH_USER="ubuntu",
    SELKIES_BASIC_AUTH_PASSWORD=internal,
    PASSWD=secrets.token_urlsafe(32),
    SELKIES_SUBFOLDER="desktop",
    SELKIES_MODE="websockets",
    SELKIES_PUBLIC="false",
    SELKIES_ADDR="127.0.0.1",
    SELKIES_PORT="8080",
    SELKIES_ENABLE_HTTPS="false",
    SELKIES_ENABLE_DUAL_MODE="false",
    SELKIES_ALLOWED_ORIGINS=url,
    SELKIES_ENABLE_INTERNAL_TURN="false",
)
nodes = graphics.devices()
active = graphics.read_settings(state / "graphics.json", nodes)
graphics.REPORT.unlink(missing_ok=True)
groups = {5, 29, 44, 992, 996, 1000, gid}
if active["node"] and (active["render"] or active["encode"]):
    render_gid = nodes[active["node"]]
    if render_gid:
        groups.add(render_gid)
for key in (
    "SELKIES_RENDER_DRI",
    "SELKIES_ENCODE_DRI",
    "SELKIES_GPU_ID",
    "DRI_NODE",
    "DRINODE",
):
    desktop_env.pop(key, None)
desktop_env.update(graphics.environment(active))
print("Allmachine graphics", active)
desk = dict(
    user=1000,
    group=1000,
    extra_groups=sorted(groups),
    cwd=home,
    env=desktop_env,
)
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
                "DESKTOP_PROFILE": os.environ.get("DESKTOP_PROFILE", "clean"),
                "APT_PACKAGES": os.environ.get("APT_PACKAGES", ""),
                "LAN_IP": os.environ.get("LAN_IP", ""),
                "LAN_HTTPS_PORT": os.environ.get("LAN_HTTPS_PORT", "8791"),
                "BIND_ADDRESS": os.environ.get("BIND_ADDRESS", "127.0.0.1"),
                "PROJECT_GID": str(gid),
                "DESKTOP_KEY": internal,
                "GRAPHICS": json.dumps({"active": active, "nodes": list(nodes)}),
                "PATH": "/usr/bin:/bin",
                "PYTHONUNBUFFERED": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
    )
    children.append(subprocess.Popen(["/etc/container-entrypoint.sh"], **desk))
    extras = subprocess.Popen(["bash", "/opt/allmachine/container/prepare.sh"], **desk)
    probe = dict(desk, env=dict(desktop_env, DISPLAY=":20", LC_ALL="C"))
    threading.Thread(target=graphics.measure, args=(active, probe), daemon=True).start()
    while not stopping and all(c.poll() is None for c in children):
        extras.poll()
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
