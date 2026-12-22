"""One managed Selkies session. Its only inbound interface is a private Unix socket."""

import asyncio
import json
import os
import secrets
import signal
import subprocess
import threading
from contextlib import suppress
from pathlib import Path

from allmachine import graphics
from allmachine.desktop_spec import BRIDGE, prefix

from . import app_setup, control_relay, software_helper

key = os.environ["DESKTOP_ID"]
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
    SELKIES_SUBFOLDER=prefix(key),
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
active = json.loads(os.environ["GRAPHICS"])
if active["node"] and not graphics.valid(active, nodes):
    raise SystemExit("Selected GPU missing")
graphics.REPORT = BRIDGE / "graphics-status.json"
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


async def relay(reader, writer):
    async def pump(src, dest):
        while chunk := await src.read(65536):
            dest.write(chunk)
            await dest.drain()

    try:
        # Keep the HTTP content in Selkies. The relay forwards bytes only.
        upstream, remote = await asyncio.open_connection("127.0.0.1", 8080)
        tasks = [
            asyncio.create_task(pump(reader, remote)),
            asyncio.create_task(pump(upstream, writer)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            remote.close()
    except OSError:
        pass
    finally:
        writer.close()


async def main():
    try:
        app_setup.configure(desk)
    except Exception as exc:
        step = (
            (BRIDGE / "install.txt").read_text()
            if (BRIDGE / "install.txt").is_file()
            else "Preparing desktop"
        )
        app_setup.report("Failed to prepare apps. " + step[:105])
        print("Desktop package setup failed", type(exc).__name__, flush=True)
        # Let the manager observe the failure before Docker retries.
        await asyncio.sleep(4)
        raise
    keyfile = BRIDGE / "password"
    keyfile.unlink(missing_ok=True)
    fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    with os.fdopen(fd, "w") as f:
        f.write(internal)
        os.fchown(f.fileno(), 19001, 19001)
    path = BRIDGE / "selkies.sock"
    path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(relay, str(path))
    path.chmod(0o600)
    os.chown(path, 19001, 19001)
    if os.environ.get("DESKTOP_SOFTWARE") == "1":
        # Only where an administrator allowed installs from inside this desktop.
        helper = software_helper.serve()
        threading.Thread(target=helper.serve_forever, daemon=True).start()
    # The relay decides nothing and holds nothing: the dashboard connects to
    # it only for a desktop that was given a control level or Proxmox
    # permissions, and checks every request it passes on.
    control_relay.Relay().start()
    children = []
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        children.append(subprocess.Popen(["/etc/container-entrypoint.sh"], **desk))
        children.append(
            subprocess.Popen(["bash", "/opt/allmachine/container/prepare.sh"], **desk)
        )
        if os.environ.get("SHARED_WORKSPACE") == "1":
            # Chat responders set for this desktop in the dashboard, as its user.
            children.append(
                subprocess.Popen(
                    ["/usr/bin/python3", "-I", "/opt/allmachine/container/chat_responders.py"],
                    **desk,
                )
            )
        probe = dict(desk, env=dict(desktop_env, DISPLAY=":20", LC_ALL="C"))
        threading.Thread(
            target=graphics.measure, args=(active, probe), daemon=True
        ).start()
        while not stop.is_set():
            if children[0].poll() is not None:
                raise SystemExit("Selkies exited unexpectedly")
            children[1].poll()
            await asyncio.sleep(0.5)
    finally:
        server.close()
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            with suppress(subprocess.TimeoutExpired):
                child.wait(timeout=3)
            if child.poll() is None:
                child.kill()
        path.unlink(missing_ok=True)
        keyfile.unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(main())
