# Allmachine

**Your own cloud workspace, on a server you control.** Allmachine turns one Linux box into a home base for your projects, your computers and your AI agents: full Linux desktops that open in a browser tab, project folders that every machine shares without syncing, and a way to hand work to whichever computer is best for it.

![The Allmachine dashboard: the server, cloud desktops, registered machines and projects on one page](docs/images/dashboard-home.jpg)

## What you get

- **Cloud desktops.** Complete Ubuntu desktops that run on your server and stream to any browser, each with its own home, apps and sign-ins. Close the tab and everything keeps running. Create as many as you need, with CPU, memory and GPU limits per desktop.
- **One set of project folders.** Keep projects on the server or a NAS. Every cloud desktop and every registered computer opens the same folders, at home over the LAN and away over HTTPS, with no VPN and nothing to sync.
- **Your computers as work machines.** Register a laptop, a workstation or a headless build server with the small Linux client. Then build, test or render on it from anywhere, open its terminal in the browser, or view its screen.
- **A good home for AI agents.** Run Claude Code, Codex or any other agent inside a cloud desktop. It gets the same projects, a tool for running commands on your other machines, and a guide that tells it how. A game can be edited on the server and launched on the PC with the graphics card.
- **Yours to run.** One Docker Compose project, no account with anyone, no telemetry. Free software under the AGPL.

## Is it for you?

Allmachine suits people who work across several Linux computers and want one place to continue from: developers who move between a laptop and a desktop, people who run long agent sessions and want them to survive a closed lid, and small trusted teams who share a workspace.

It is not a multi-tenant hosting platform. People who can open the same cloud desktop share its windows and signed-in accounts, and the server holds a Docker socket. Run it for yourself or for people you trust.

## Quick start

You need a Linux x86-64 host with Docker (Engine API 1.47 or newer) and the Compose plugin. In a checkout on that host, run the installer with the server's private IPv4 address:

```sh
./install 192.168.1.20
docker compose logs allmachine | grep 'Allmachine setup token' | tail -1
```

The first run builds the image and downloads the desktop, which takes a while. Then open `https://192.168.1.20:8791` with your own address and check the certificate fingerprint against the installer's output. To try it on the Docker host alone, run `./install` with no address and open <http://127.0.0.1:8790>.

1. **Create the administrator** with the one-time setup token.
2. **Add storage** under **Settings → Storage**: a local volume or a NAS share. Each folder directly inside it is one project.
3. **Open the cloud desktop.** A clean Ubuntu desktop is ready; choose its apps under **Edit** or **Recreate** on its card.
4. **Add your computers.** Open **Integrations**, copy the install command and run it on each Linux machine as the user who will work there.
5. **Go public if you want.** Enter your HTTPS hostname under **Settings → Web access** and point a reverse proxy with WebSockets at the dashboard.

The [deployment guide](deploy/README.md) covers NAS permissions, HTTPS, GPUs, backups and upgrades. Read its [security model](deploy/README.md#managed-desktops) before exposing a server.

## Configuration

The installer writes these settings to `.env` beside `compose.yaml`, and Compose passes them to the two services. Every variable has a default, so a bare `docker compose up -d` gives a working dashboard on the Docker host itself. This is the service definition with each variable explained:

```yaml
name: allmachine
services:
  allmachine:                # the dashboard
    build:
      context: .
      args:
        # Optional. "clean" (default) is a plain Ubuntu desktop. "bundled"
        # also downloads Codex, Claude Desktop and Hermes while building.
        DESKTOP_PROFILE: ${DESKTOP_PROFILE:-clean}
        # Optional. Extra Ubuntu packages for every cloud desktop,
        # separated by spaces. Default: none.
        APT_PACKAGES: ${APT_PACKAGES:-}
    image: allmachine:local
    restart: unless-stopped
    init: true
    security_opt:
      - no-new-privileges:true
    environment:
      # Optional. The address people open. Set it to your HTTPS hostname
      # for access from outside. Default: http://127.0.0.1:8790
      PUBLIC_URL: ${PUBLIC_URL:-http://127.0.0.1:8790}
      # Optional. The server's private IPv4 address. Setting it turns on
      # direct HTTPS over the LAN with a local certificate. Default: off.
      LAN_IP: ${LAN_IP:-}
      # Optional. Port for that LAN HTTPS listener. Default: 8791
      LAN_HTTPS_PORT: ${LAN_HTTPS_PORT:-8791}
      # Optional. Where the plain HTTP port listens when LAN_IP is not
      # set. Default: 127.0.0.1, reachable from the host only.
      BIND_ADDRESS: ${BIND_ADDRESS:-127.0.0.1}
      # Optional. Group ID that owns your project folders, so cloud
      # desktops can write to them. Default: 1000
      PROJECT_GID: ${PROJECT_GID:-1000}
    ports:
      - "${LAN_IP:-${BIND_ADDRESS:-127.0.0.1}}:8790:8790"
      - "${LAN_IP:-127.0.0.1}:${LAN_HTTPS_PORT:-8791}:8791"
    volumes:
      - dashboard-data:/var/lib/allmachine        # accounts, settings, job history
      - projects:/storage/local                   # projects kept on the server
      - workspace:/opt/allmachine/workspace
      - control:/run/allmachine-control:ro
      - desktop-bus:/run/allmachine-desktops:ro

  manager:                   # the only service with the Docker socket
    image: allmachine:local
    pull_policy: never
    restart: unless-stopped
    init: true
    network_mode: none
    read_only: true
    entrypoint: ["/usr/bin/python3", "-m", "container.manager"]
    environment:
      # Optional. Lets administrators install published, signed releases
      # from the dashboard. Set to 1 to allow. Default: off.
      SELF_UPDATE: ${SELF_UPDATE:-}
      # Optional, for developing Allmachine itself. A source checkout, as
      # the dashboard sees it inside its storage, that a cloud desktop at
      # the Development level may redeploy from. Default: off.
      SELF_DEPLOY_SOURCE: ${SELF_DEPLOY_SOURCE:-}
      # Optional. Where the host's docker program and its plugins are, for
      # the two settings above. The defaults suit Docker's own packages.
      SELF_DEPLOY_DOCKER: ${SELF_DEPLOY_DOCKER:-/usr/bin/docker}
      SELF_DEPLOY_PLUGINS: ${SELF_DEPLOY_PLUGINS:-/usr/libexec/docker/cli-plugins}
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE]
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - control:/run/allmachine-control
      - desktop-bus:/run/allmachine-desktops
    healthcheck:
      test: ["CMD", "test", "-S", "/run/allmachine-control/manager.sock"]
      interval: 10s
      timeout: 3s
      retries: 5
      start_period: 15s

volumes:
  dashboard-data:
  projects:
  workspace:
  control:
  desktop-bus:
```

A typical `.env` for a home server reachable from outside has three lines:

```sh
LAN_IP=192.168.1.20
PUBLIC_URL=https://allmachine.example.com
PROJECT_GID=1000
```

To attach a NAS share, a GPU or a reverse-proxy network, add a `compose.override.yaml` as the [deployment guide](deploy/README.md) describes, and leave `compose.yaml` as shipped so upgrades can replace it. The two `SELF_` switches hand real power to whoever can use them; read [updating the server](deploy/README.md#updating-the-server-from-the-dashboard) before turning either on.

## A closer look

### Cloud desktops

Each card on the home page is one desktop. Open it in a new tab, or use its menu to manage it: resources, who may open it, its apps and its workspace access.

![A cloud desktop card with its menu open](docs/images/dashboard-card-menu.png)

- **Apps your way.** Pick from a catalog when you create a desktop, or switch on the **Software** app and install anything from Ubuntu's repositories from inside it. What you install comes back when the desktop is recreated.
- **Homes that last.** Deleting a desktop keeps its home so you can restore it later. Removing it for good takes a separate, typed confirmation.
- **Optional self-management.** An administrator can let one desktop manage Allmachine itself with `allmachine admin`, at a level they choose. Useful when an agent looks after the installation.

### Registered machines

The Linux client runs on each computer you add, with a window on desktops and a command line everywhere, including headless servers.

![The Allmachine client on a Linux desktop](docs/images/client-agent-commands.png)

Everything a machine offers is a separate switch on that machine, and everything is off until you turn it on: agent commands, the browser terminal, screen sharing, shared folders, remote configuration and remote updates. A registered machine shows as online whenever its client runs. The [usage guide](docs/usage.md#the-linux-client) walks through each page and every `allmachine` command.

### Staying up to date

**What's new** lists what changed in each server and client version. Clients update themselves from your server. The server can update itself from published, signed releases on a stable or an edge channel, once the host allows it.

![The What's new dialog listing server and client changes](docs/images/dashboard-whats-new.png)

## Security, plainly

- **A shared desktop is a shared session.** Everyone who can open a cloud desktop can use its signed-in apps and read its files. Give access to people, not to roles you have not thought about.
- **Agent commands are real commands.** Allowing them on a machine lets agents run anything as your user there. It is off by default and switched on per machine.
- **One service holds the Docker socket.** The manager is isolated from the network and accepts a short list of operations. The dashboard never passes it commands, paths or image names.
- **Nothing phones home.** Update checks, when you use them, fetch a signed manifest and nothing else.

Roles are simple: viewers see status, operators use the shared desktop and agent commands, administrators manage storage, machines and users.

## Documentation

| Guide | For |
| --- | --- |
| [Usage](docs/usage.md) | Day-to-day use of the dashboard, cloud desktops, the client and its commands |
| [Deployment](deploy/README.md) | Installing, storage, HTTPS, GPUs, permissions, upgrades and recovery |
| [Development](docs/development.md) | Running the checks, the code layout, conventions and releasing |
| [Publishing](deploy/release/README.md) | How releases are built, signed and published |
| [AGENTS.md](AGENTS.md) | Orientation for an AI agent working on Allmachine itself |

## Project status

Allmachine is in active development and has not reached 1.0. It runs on Linux x86-64 hosts and registers Linux computers; the dashboard works in any modern browser, phones included. Expect things to move between versions, and keep backups of the Docker volumes.

## Development

Use Python 3.11 or newer. The local demo runs sample projects, machines and cloud desktop cards on loopback, without Docker:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests
./demo --port 8791
```

The [development guide](docs/development.md) has the rest.

## License

Copyright © 2026 Klaudijus Petrošius.

Allmachine is free software: you can redistribute it and modify it under the terms of the [GNU Affero General Public License, version 3](LICENSE). It comes with no warranty.

The Affero licence has one condition that matters for a server: if you run a modified Allmachine that other people use over a network, you must offer them the source of your version. The dashboard links to the source under **What’s new**; point `SOURCE_URL` in `allmachine/release.py` at your repository if you change the code.

Software that Allmachine builds on keeps its own licences, and the optional bundled profile downloads vendor applications under their own terms. See [THIRD-PARTY.md](THIRD-PARTY.md).
