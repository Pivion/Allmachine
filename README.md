# Allmachine

Open a shared development desktop from a browser. Keep your project folders on a NAS or on the Docker host. Switch between your laptop and desktop without syncing files.

One container runs the dashboard and [Selkies](https://docs.selkies.io/latest/start/). Fresh installs start with a clean Ubuntu desktop. Choose your own applications. The built-in Allmachine tool and [agent guide](deploy/container/allmachine/SKILL.md) work with any agent that can run local commands. The optional bundled profile includes Codex in ChatGPT, Claude Code in Claude Desktop and Hermes Desktop.

## Quick start

Use a Linux x86-64 Docker host with the Compose plugin. In a checkout on the server, run the installer once with the server’s private IPv4 address. This builds one image locally. The first build downloads the desktop and application packages.

```sh
./install 192.168.1.20
docker compose logs allmachine | grep 'Allmachine setup token' | tail -1
```

Open `https://192.168.1.20:8791` with your own server IP. Verify the local certificate fingerprint against the installer output. To run on the Docker host alone, use `./install` without an address and open [the loopback dashboard](http://127.0.0.1:8790). For existing deployments use `docker compose up -d --build` with the existing settings.

1. Enter the one-time token, username and password to create the administrator. The token rotates if you restart before setup. Storage can wait.
2. In **Settings → Storage**, choose a local volume or an attached NAS share. Click **Browse folders**, open the project parent, then **Use this folder → Add location**. Add as many locations as you need and choose a default. Each direct child folder represents one project.
3. **Open desktop** launches the shared Selkies desktop. **Projects** opens your default location. **All storage folders** opens the full list. **Guide for any agent** shows the instructions for using the workspace.
4. For a public URL, enter the HTTPS hostname in **Settings → Web access**. Route your proxy to the dashboard with WebSockets enabled. **Open over LAN** connects to the private server directly. **Settings → This browser** lets you prefer that route and download the LAN certificate.
5. Click **Download Linux client**, extract the ZIP on a Linux computer and run `sh install.sh` from the extracted Allmachine directory. Open Allmachine from your application menu and sign in using the HTTPS dashboard address. Existing installations can use the built-in updater.

## GPU acceleration

Open **Settings → Graphics** to select a mapped GPU and control desktop rendering and video encoding independently. New installations can run on the CPU. [Attach a GPU](deploy/README.md#gpu-acceleration) to enable acceleration for the shared server desktop.

## Linux desktop client

| Section | What you can do |
| --- | --- |
| Connection | Choose a server, sign in and choose browser access, project access or worker setup. |
| Projects | Select a location and click **Connect folder**. Find connected locations under `~/allmachine-mounts/` and open projects in your file manager or editor. |
| Machines | Check CPU, RAM and system disk usage on this PC and reporting workers. |
| Worker | Register a machine, choose a project folder, enable remote work or share the current desktop. |
| Preferences | Choose the editor, LAN or public route, tray behavior and updates. Install folder or VNC tools on demand. |

The installer checks the tools on each computer and helps install missing packages. The desktop needs Python 3.11+, Qt for Python and FUSE support. A system package installation may request administrator approval.

Allmachine serves both NAS and server-local folders through an encrypted WebSocket. Sign in with the public HTTPS address to use automatic routing. The app prefers a verified LAN connection at home and uses the public address when away. Connect each folder once per computer. No NAS setup or separate VPN is required on the client. [Linux setup and remote access](deploy/README.md#linux-client-and-additional-machines) covers permissions and reconnecting.

## Using another machine

In the Linux app, open **Worker** and register the computer. These features are independent and off by default.

- **Enable work** and click **Start worker** to allow arbitrary commands from the shared desktop as your Linux user. This includes files outside project folders. Trust everyone and every app with access to that desktop before enabling it. For limited use, leave work mode off and approve individual named dashboard tasks.
- **Share desktop** offers to install missing tools first. On Pop!_OS COSMIC, run **Preferences → Install VNC tools** after updating from 0.5.5 or earlier. The launcher gets a compatible TigerVNC helper from your Allmachine HTTPS server and installs it for your user. After you confirm sharing, an authorized dashboard user can select this computer and click **Open remote desktop**. When COSMIC asks, choose **Always allow** to remember one display or **Allow once** for one connection. Use **Stop sharing** to disconnect and **Forget display** to reset the saved choice.

Select the machine in the dashboard and choose **Use with agent desktop**. The server agent can create a project, launch it on that computer, inspect the output and switch to a different work machine. The client mounts the required shared location on demand when signed in with folder access.

Agents can run `allmachine guide` for instructions, `allmachine context` for a live JSON snapshot or `allmachine list` for available work machines. See [running commands and sharing screens](deploy/README.md#run-a-worker).

## Access and persistence

**Everyone with desktop access shares one desktop.** They can use the same signed-in agents, read files available to the desktop and control each other's windows. Grant access only to trusted people. Run separate instances with separate storage for independent workspaces.

| Role | Access |
| --- | --- |
| Viewer | Project names, machine state, job status, own password and client download |
| Operator | Viewer access, shared desktop, tasks and job output |
| Admin | Operator access, folder mounts, storage selection and user management |

An admin can create users, change roles, reset passwords and remove accounts in **Settings**. Password changes end other sessions. Logging out of Allmachine leaves provider sessions in the shared desktop intact. By default browser sessions last up to 12 hours. Admins can adjust session duration, desktop, task, folder and download permissions in **Settings → General**.

Closing a browser tab keeps the desktop running. A container restart ends running desktop programs. Docker volumes retain the desktop home, dashboard accounts and history, and local projects. Back these up separately from NAS snapshots.

See the [deployment guide](deploy/README.md) for NAS permissions, HTTPS, upgrades and adding another computer for builds and tests. The built-in server advertises a storage check. Register other computers in **Worker** on the client or **Settings → Machines** on the dashboard. Approve tasks on each worker.

## Development

Use Python 3.11 or newer. The local demo runs temporary sample projects and workers on loopback. Account settings and the real desktop require the full container.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests
./demo --port 8791
```

Only the optional bundled profile downloads vendor apps and installs Hermes into the persistent home. Versions can change between fresh builds. Check the upstream terms before redistributing a built image. The bundled [Chromium seccomp profile](deploy/chromium-seccomp.json) comes from [Microsoft Playwright](https://github.com/microsoft/playwright/blob/main/utils/docker/seccomp_profile.json) under the [Apache 2.0 license](deploy/PLAYWRIGHT-LICENSE).
