"""Single-container production entry point."""

import os
from pathlib import Path

import uvicorn

from .common import load
from .server import create_app


def main():
    state = Path("/var/lib/allmachine")
    settings = state / "workers.toml"
    machines = load(settings).get("machines", {}) if settings.exists() else {}
    config = dict(
        url=os.environ["PUBLIC_URL"],
        local=True,
        lan_ip=os.environ.get("LAN_IP"),
        machines=machines,
        desktop_key=os.environ.pop("DESKTOP_KEY"),
        link="/opt/allmachine/workspace/projects",
        storage={"nas": "/storage/nas", "local": "/storage/local"},
    )
    uvicorn.run(
        create_app(config, state / "jobs.sqlite"),
        host="0.0.0.0",
        port=8790,
        ws="websockets",
        ws_max_size=32 * 1024 * 1024,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
