"""Dashboard, agent broker and client connection services."""

import asyncio
import json
import os
import signal
from contextlib import nullcontext
from pathlib import Path

import uvicorn

from . import agent, tools, tunnels
from .common import load
from .graphics import Graphics
from .local_tls import certificate
from .release import running_version
from .server import create_app


class Listener(uvicorn.Server):
    # Both listeners share one app and one shutdown handler.
    def capture_signals(self):
        return nullcontext()


async def serve(app, tls):
    options = dict(
        host="0.0.0.0",
        ws="websockets",
        ws_max_size=32 * 1024 * 1024,
        # Screens, video and tunnels are packed already. Once more costs this
        # server 30 ms a megabyte, and time on the way, for nothing.
        ws_per_message_deflate=False,
        proxy_headers=False,
        access_log=False,
        lifespan="off",
    )
    try:
        # Running cloud desktops take the allmachine command from there.
        await asyncio.to_thread(tools.start, running_version())
    except OSError as exc:
        print("The desktops' command was not published:", type(exc).__name__, flush=True)
    broker = await agent.listen(app.state.queue)
    # Kept referenced for as long as the server runs.
    app.state.tunnel_socket = await tunnels.listen(app.state.tunnels)
    if getattr(app.state, "watch", None):

        async def watch():
            while True:
                await asyncio.sleep(10)
                if app.state.nas:
                    await asyncio.to_thread(app.state.nas.refresh)
                await asyncio.to_thread(app.state.watch.look)

        app.state.watch_task = asyncio.create_task(watch())
    if getattr(app.state, "control", None):
        # Keep a reference: the loop holds tasks only weakly.
        app.state.control_task = asyncio.create_task(app.state.control.run())
        app.state.apps.start()
        app.state.apps_task = asyncio.create_task(app.state.apps.run_channels())
    servers = [Listener(uvicorn.Config(app, port=8790, **options))]
    if tls:
        servers.append(Listener(uvicorn.Config(app, port=8791, **options, **tls)))
        # Cloud desktops over the network: the same host, another port, so
        # the browser treats them as a different origin from the dashboard.
        servers.append(Listener(uvicorn.Config(app, port=8792, **options, **tls)))

    def stop():
        for server in servers:
            server.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop)
    tasks = [asyncio.create_task(server.serve()) for server in servers]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        broker.close()
        await broker.wait_closed()
        stop()
        await asyncio.gather(*tasks)


def main():
    state = Path("/var/lib/allmachine")
    settings = state / "workers.toml"
    machines = load(settings).get("machines", {}) if settings.exists() else {}
    lan_ip = os.environ.get("LAN_IP")
    tls, public_cert = certificate(state, lan_ip) if lan_ip else (None, None)
    config = dict(
        url=os.environ["PUBLIC_URL"],
        local=True,
        graphics=Graphics(
            state / "graphics.json",
            **json.loads(os.environ["GRAPHICS"]),
            restart=lambda: os.kill(os.getpid(), signal.SIGTERM),
        ),
        lan_ip=lan_ip,
        lan_cert=public_cert,
        lan_port=int(os.environ.get("LAN_HTTPS_PORT", "8791")),
        desktop_port=int(os.environ.get("DESKTOP_HTTPS_PORT", "8792")),
        http_port=int(os.environ.get("LAN_HTTP_PORT", "8790")),
        desktop_url=os.environ.get("DESKTOP_URL", ""),
        app_url=os.environ.get("APP_URL", ""),
        project_gid=int(os.environ.get("PROJECT_GID", "1000")),
        bind_address=os.environ.get("BIND_ADDRESS", "127.0.0.1"),
        machines=machines,
        managed_desktops=True,
        link="/opt/allmachine/workspace/projects",
        extra_storage="/storage/extra",
        mapped_storage="/storage",
        storage={"nas": "/storage/nas", "local": "/storage/local"},
    )
    asyncio.run(
        serve(
            create_app(
                config,
                state / "jobs.sqlite",
                dev_account=os.environ.get("DEV_ACCOUNT") or None,
            ),
            tls,
        )
    )


if __name__ == "__main__":
    main()
