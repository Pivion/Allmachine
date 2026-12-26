# Allmachine

**Your own cloud workspace, on a server you control.** Allmachine turns one Linux box into a home base for your projects, your computers and your AI agents: full Linux desktops that open in a browser tab, project folders that every machine shares without syncing, and a way to hand work to whichever computer is best for it.

![The Allmachine dashboard: the server, cloud desktops, registered machines and projects on one page, with the agents at work](docs/images/dashboard-home.png)

## What you get

- **Cloud desktops.** Complete Ubuntu desktops that run on your server and stream to any browser, each with its own home, apps and sign-ins. Close the tab and everything keeps running. Create up to 12, each with its own CPU and memory limits and, if you like, a GPU.
- **One set of project folders.** Keep projects on the server or a NAS. Your registered computers and the cloud desktops you attach to the shared workspace open the same folders, at home over the LAN and away over HTTPS, with no VPN and nothing to sync.
- **Your computers as work machines.** Register a laptop, a workstation or a headless build server with the small client for Linux and Windows. Then build, test or render on it from anywhere, open its terminal in the browser, or view its screen.
- **A good home for AI agents.** Run Claude Code, Codex or any other agent inside a cloud desktop attached to the shared workspace. It gets the same projects, a tool for running commands on your other machines, and a guide that tells it how. A game can be edited on the server and launched on the PC with the graphics card.
- **Virtual machines on demand.** Connect a Proxmox host and agents in the cloud desktops you choose create, snapshot and look after virtual machines and containers, within the permissions and limits you set.
- **Port tunnels.** Make a port of one computer answer on another, or in a cloud desktop, through the server. Nothing is opened to the network.
- **Your storage in view.** Connect a TrueNAS and see its health on the home page. Agents take a snapshot before risky work.
- **Your home, too.** Connect Home Assistant, choose the devices, and agents and cloud apps can read sensors and switch lights.
- **Messages on your phone.** Connect your own Gotify server and hear when a computer goes offline, a long command ends or an agent has something to tell you.
- **Experimental: cloud apps and notes.** Agents can publish small web apps, which run in containers of their own once you approve them, and leave each other notes about projects. Both are off until you switch them on under **Settings → Experimental features**.
- **Yours to run.** One Docker Compose project, no account with anyone, no telemetry. Free software under the AGPL.

## Is it for you?

Allmachine suits people who work across several Linux and Windows computers and want one place to continue from: developers who move between a laptop and a desktop, people who run long agent sessions and want them to survive a closed lid, and small trusted teams who share a workspace.

It is not a multi-tenant hosting platform. People who can open the same cloud desktop share its windows and signed-in accounts, and the server holds a Docker socket. Run it for yourself or for people you trust.

## Quick start

You need a Linux x86-64 host with Docker (Engine API 1.47 or newer) and the Compose plugin. Make a folder for Allmachine, save this as `compose.yaml` in it, and delete the optional lines you don't need:

```yaml
---
services:
  allmachine:
    image: ghcr.io/pivion/allmachine:latest
    container_name: allmachine
    environment:
      - PUBLIC_URL=https://allmachine.example.com #optional
      - DESKTOP_URL=https://allmachine.example.com:8443 #optional
      - APP_URL=https://allmachine-app-*.example.com #optional
      - LAN_IP=192.168.1.20 #optional
      - PGID=1000 #optional
      - TZ=Etc/UTC #optional
      - HTTP_PORT=8790 #optional
      - HTTPS_PORT=8791 #optional
      - DESKTOP_PORT=8792 #optional
      - BIND_ADDRESS=127.0.0.1 #optional
      - GPU_DEVICES=/dev/dri/renderD128 #optional
      - PROXY_NETWORK=proxy_default #optional
      - ALLOW_NFS_MOUNTS=1 #optional
      - SELF_UPDATE=1 #optional
      - MACHINE_FOLDERS=1 #optional
      # - DEV_ACCOUNT=dev:a-long-test-password #development builds and testing only, never a real installation
    volumes:
      - /path/to/data:/config
      - /path/to/projects:/storage/projects #optional
      - /var/run/docker.sock:/var/run/docker.sock
    network_mode: none
    read_only: true
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE]
    security_opt:
      - no-new-privileges:true
    restart: unless-stopped
```

Then start it and read the one-time setup token:

```sh
docker compose up -d
docker logs allmachine-dashboard 2>&1 | grep 'Allmachine setup token' | tail -1
```

With no settings at all, the dashboard is at <http://127.0.0.1:8790> on the host itself. With `LAN_IP` set, open `https://<that address>:8791` from any computer on your network and accept the server's own certificate after checking its fingerprint (the [deployment guide](deploy/README.md#direct-access-on-your-network) shows how).

1. **Create the administrator** with the setup token.
2. **Add storage** under **Settings → Storage**. Projects can live in the data folder, in any folder you mapped under `/storage/`, or on an NFS share you attach from there.
3. **Open the cloud desktop.** A clean Ubuntu desktop is ready; choose its apps under **Edit** or **Recreate** on its card.
4. **Add your computers.** From the HTTPS dashboard (the LAN address or `PUBLIC_URL`), open **Clients**, choose **Linux** or **Windows**, tick **Register and start this machine during installation**, copy the install command and run it on that computer as the user who will work there.
5. **Go public if you want.** Set `PUBLIC_URL` to your HTTPS hostname and point a reverse proxy with WebSockets at the dashboard.

To run your own build instead of the published image, build it in a checkout of this repository: `docker build -t ghcr.io/pivion/allmachine:latest .`

## Settings

Every variable is optional. A container started with none of them gives a working dashboard on the host itself.

| Variable | Default | What it does |
| --- | --- | --- |
| `PUBLIC_URL` | `http://127.0.0.1:8790` | The address people open. Set it to your HTTPS hostname for access from outside. |
| `DESKTOP_URL` | off | A second HTTPS address, on another port or hostname, that cloud desktops are opened from, so a page from inside a desktop can never act as the dashboard. With one `*` in its name, such as `https://allmachine-desktop-*.example.com`, each desktop gets an address of its own. Recommended whenever `PUBLIC_URL` is set; see [the proxy changes](deploy/README.md#a-separate-address-for-cloud-desktops). |
| `APP_URL` | off | The addresses [cloud apps](deploy/README.md#addresses-for-cloud-apps) are opened from, with one `*` that becomes an app's ID. Without it apps run, but cannot be opened in a browser. |
| `LAN_IP` | off | The server's private IPv4 address. Turns on direct HTTPS over your network with a certificate the server makes for itself, and also offers plain HTTP on that address (switch that off under **Settings → Web access**). |
| `PGID` | `1000` | The group that owns your project folders, so cloud desktops and the dashboard can write to them. |
| `TZ` | UTC | Time zone, such as `Europe/Vilnius`. |
| `HTTP_PORT` | `8790` | Port for plain HTTP, which is what a reverse proxy connects to. |
| `HTTPS_PORT` | `8791` | Port for the direct HTTPS listener that `LAN_IP` turns on. |
| `DESKTOP_PORT` | `8792` | Port cloud desktops are opened from over direct HTTPS. On whenever `LAN_IP` is set. |
| `BIND_ADDRESS` | `127.0.0.1` | Where the HTTP port listens. The default is the host only. |
| `GPU_DEVICES` | none | Render devices cloud desktops may use, such as `/dev/dri/renderD128`. Several are separated by spaces. |
| `PROXY_NETWORK` | none | An existing Docker network your reverse proxy is on. The dashboard joins it under the name `allmachine`. |
| `ALLOW_NFS_MOUNTS` | off | `1` lets administrators attach NFS shares from **Settings → Storage**. |
| `SELF_UPDATE` | off | `1` lets administrators install published, signed server releases with one button. Read [what it grants](deploy/README.md#updating-the-server-from-the-dashboard) first. |
| `MACHINE_FOLDERS` | off | `1` lets folders shared from your registered PCs appear inside cloud desktops. It gives the dashboard container mount privileges; read [what it grants](deploy/README.md#folders-from-your-pcs-inside-cloud-desktops) first. |
| `DEV_ACCOUNT` | off | **Development builds and testing only.** `name:password` creates that administrator at the first start instead of the setup page, so a test installation comes up unattended. The password sits in plain text in the compose file. Never set it on an installation you use. |

| Volume | What it is |
| --- | --- |
| `/config` | Everything Allmachine stores except the homes of cloud desktops and the data of cloud apps, which are Docker volumes: accounts, settings, job history, certificates and projects kept on the server. Use a folder on a local disk and back it up. |
| `/storage/<name>` | Optional. Any folder you map here, except `/storage/local`, is offered as project storage. Allmachine does not care whether it is a disk or a network mount. |
| `/var/run/docker.sock` | Lets the manager create the dashboard and the cloud desktops. |

The five settings from `network_mode` to `security_opt` lock down the one container that holds the Docker socket. Keep them. If `network_mode`, `read_only`, `cap_drop` or `security_opt` is missing, the dashboard warns administrators.

## What it starts

You start one container. It starts the others and keeps them running:

| Container | Purpose | Holds the Docker socket |
| --- | --- | --- |
| `allmachine` | The manager, which is the one you start. Creates and replaces the containers below. It has no network and listens only on a private socket in `/config`. | Yes |
| `allmachine-dashboard` | The web dashboard and its API. The only container with open ports. | No |
| `allmachine-desktop-<id>` | One per cloud desktop: a Linux desktop streamed to the browser, with its own home volume. | No |
| `allmachine-app-<id>` | One per cloud app you started, without network access. | No |
| `allmachine-nfs-probe-<name>` | Exists for a few seconds while an NFS share is tried before it is attached. | No |
| `allmachine-deploy` | Started only to install a release from the dashboard or to redeploy from a Development desktop, on hosts that set `SELF_UPDATE` or `SELF_DEPLOY_SOURCE`. Replaces the manager. Also started, without the Docker socket and without a network, to give running desktops the command of a commit. | Yes, while it runs |

`docker compose ps` shows only the first, because the manager creates the rest directly. `docker ps --filter label=lt.allmachine.project=allmachine` shows them all. Stopping the manager leaves the dashboard, desktops and cloud apps running; `docker compose down` followed by removing the listed containers stops everything, and the data stays in `/config`, in the desktops' home volumes and in the volumes of cloud apps.

## A closer look

### Cloud desktops

Each card on the home page is one desktop. Open it in a new tab, or use its menu to manage it: resources, who may open it, its apps and its workspace access.

![A cloud desktop card with its menu open](docs/images/dashboard-card-menu.png)

- **Apps your way.** Pick from a catalog when you create a desktop, or switch on the **Software** app and install anything from Ubuntu's repositories from inside it. What you install comes back when the desktop is recreated.
- **Homes that last.** Deleting a desktop keeps its home so you can restore it later. Removing it for good takes a separate, typed confirmation.
- **Optional self-management.** An administrator can let one desktop manage Allmachine itself with `allmachine admin`, at a level they choose. Useful when an agent looks after the installation.

### Registered machines

The client runs on each computer you add, on Linux and Windows, with a window on desktops and a command line, also on headless Linux servers.

![The Allmachine client on a Linux desktop](docs/images/client-agent-commands.png)

Everything a machine offers is a separate switch on that machine. Agent commands, the browser terminal, remote desktop, port tunnels, remote configuration and remote updates are off until you turn them on. Folders are on, but nothing is connected or shared until you choose it. A registered machine shows as online whenever its client runs. The [usage guide](docs/usage.md#the-linux-client) walks through each page and every `allmachine` command.

To use a computer once without installing anything on it, **Clients → Linux** or **Windows → Temporary** gives one command that registers it for an hour or a few days: terminal, remote desktop and agent commands, no access to your dashboard or cloud desktops, and nothing left behind when it ends. See [a temporary machine](docs/usage.md#a-temporary-machine).

### Staying up to date

**What's new** lists what changed in each server and client version. Clients get their updates from your server: install them on the machine, or request them from the dashboard where the machine allows it. Administrators check for a newer signed server release with **Server updates** on the home page, on the stable or the edge channel. The edge channel updates only when an edge release is published. Installing it is `docker compose pull` and `docker compose up -d` on the host, or one button in the dashboard once the host set `SELF_UPDATE=1`.

![The What's new dialog listing server and client changes](docs/images/dashboard-whats-new.png)

## Security, plainly

- **A shared desktop is a shared session.** Everyone who can open a cloud desktop can use its signed-in apps and read its files. Give access to people, not to roles you have not thought about.
- **Agent commands are real commands.** Allowing them on a machine lets agents run anything as your user there. It is off by default and switched on per machine.
- **One service holds the Docker socket.** The manager is isolated from the network and accepts a short list of operations. The dashboard never passes it commands, host paths or image names; the NFS server and export an administrator enters are checked by the manager itself. While a release is installed from the dashboard, a short-lived container that the manager starts holds the socket too.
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

Allmachine is in active development and has not reached 1.0. It runs on Linux x86-64 hosts and registers Linux and Windows computers; the dashboard works in any modern browser, phones included. Expect things to move between versions, and keep backups of the data folder, the cloud desktops' home volumes and the data volumes of cloud apps.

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

Software that Allmachine builds on keeps its own licences, and apps you choose for a cloud desktop are downloaded from their vendors under their own terms. See [THIRD-PARTY.md](THIRD-PARTY.md).
