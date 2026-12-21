# Allmachine

Open a shared development desktop from a browser. Keep your project folders on a NAS or on the Docker host. Switch between your laptop and desktop without syncing files.

One Compose project runs the dashboard, an isolated Docker manager and independent [Selkies](https://docs.selkies.io/latest/start/) desktops from the same image. Fresh installs start with a clean Ubuntu desktop. Choose your own applications. The built-in Allmachine tool and [agent guide](deploy/container/allmachine/SKILL.md) work with any agent that can run local commands. The optional bundled profile includes Codex in ChatGPT, Claude Code in Claude Desktop and Hermes Desktop.

![Allmachine dashboard: desktops, machines, projects and jobs on one page](docs/images/dashboard-home.jpg)

Documentation: [usage guide](docs/usage.md) · [development guide](docs/development.md) · [deployment guide](deploy/README.md)

## Quick start

Use a Linux x86-64 Docker host with Engine API 1.47 or newer and the Compose plugin. The manager requires a trusted local Docker socket. Review the [desktop security model](deploy/README.md#managed-desktops) before installation. In a checkout on the server, run the installer once with the server’s private IPv4 address. This builds one image locally. The first build downloads the desktop and application packages.

```sh
./install 192.168.1.20
docker compose logs allmachine | grep 'Allmachine setup token' | tail -1
```

Open `https://192.168.1.20:8791` with your own server IP. Verify the local certificate fingerprint against the installer output. To run on the Docker host alone, use `./install` without an address and open [the loopback dashboard](http://127.0.0.1:8790). For existing deployments use `docker compose up -d --build` with the existing settings.

1. Enter the one-time token, username and password to create the administrator. The token rotates if you restart before setup. Storage can wait.
2. In **Settings → Storage**, choose a local volume or an attached NAS share. Click **Browse folders**, open the project parent, then **Use this folder → Add location**. Add as many locations as you need and choose a default. Each direct child folder represents one project.
3. **Open desktop** launches the shared Selkies desktop. **Projects** opens your default location. **All storage folders** opens the full list. **Guide for any agent** shows the instructions for using the workspace.
4. For a public URL, enter the HTTPS hostname in **Settings → Web access**. Route your proxy to the dashboard with WebSockets enabled. **Open over LAN** connects to the private server directly. **Settings → This browser** lets you prefer that route and download the LAN certificate.
5. Open **Integrations**, choose **Linux desktop** or **Headless server** and copy the install command. To provision a new machine, choose **Register and start this machine during installation**. Run the command as the intended Linux user and approve any requested access. For an existing installation use the built-in updater. [Client setup and permissions](deploy/README.md#install-from-integrations) covers the download options.

## Managed desktops

Choose **Home → Cloud desktops → New cloud desktop**. Assign a name, access level, CPU and RAM limits, GPU options and workspace access. New desktops start with their own persistent home, administrator access and no project mounts. The default agent desktop keeps its shared workspace. The selector beside Projects switches between desktops.

Use **Choose apps** when creating a desktop. **App catalog → Add application** adds a named Ubuntu package to the choices for this installation. To change applications later, choose **Recreate** on that desktop. Recreating closes its windows and rebuilds the system layer while preserving the home volume and shared folders.

**Delete** keeps the home by default. Choose **Restore** under **Saved homes** to start a new container with the same files and application choices. Permanent deletion requires typing the desktop name. See [desktop and app management](deploy/README.md#desktop-applications-and-ubuntu-packages) for storage and package details.

Use **Copy agent prompt** and paste it into a desktop agent. The read-only `allmachine brief` command prints the guide and live environment. For development on Allmachine itself see [AGENTS.md](AGENTS.md).

## GPU acceleration

Open **Settings → Graphics** to select a mapped GPU and control desktop rendering and video encoding independently. New installations can run on the CPU. [Attach a GPU](deploy/README.md#gpu-acceleration) to enable acceleration for the shared server desktop.

To refresh the applications selected for a desktop, open **Home → Cloud desktops → Update apps**. Save your work first. This rebuilds just that desktop, keeps its home and checks the selected packages for updates. [Desktop updates](deploy/README.md#desktop-applications-and-ubuntu-packages) explains what changes.

## Linux desktop client

![Allmachine client on Linux](docs/images/client-agent-commands.png)

| Section | What you can do |
| --- | --- |
| Login | Keep a revocable sign-in across updates and restarts. Password storage in the Linux keyring is optional. |
| Folders | Connect shared folders, add local folders, check connection tools and open projects. Mounted folders appear under `~/allmachine-mounts/`. |
| Machines | Register this PC, import a registration, or check resource usage. |
| Remote terminal | Enable or disable an interactive browser shell. Access defaults to dashboard admins. |
| Remote desktop | Check and install VNC tools, enable access to this PC and view connection events. |
| Agent commands | Allow agents to run commands on this PC and set their time limit. |
| Preferences | Set the server address, route, usage mode, appearance, editor and tray behavior. |
| Updates | Read the change log, check for a newer client and install it. |

Choose **System**, **Light** or **Dark** in the dashboard header or **Preferences → Client → Appearance** on Linux. Each browser site and Linux installation remembers its own choice. System follows the device theme.

The installer checks the tools on each computer and helps install missing packages. The desktop needs Python 3.11+, Qt for Python and FUSE support. A system package installation may request administrator approval.

Allmachine serves NAS, server-local and opted-in Linux machine folders through an encrypted WebSocket. Sign in with the public HTTPS address to use automatic routing. The app prefers a verified LAN connection at home and uses the public address when away. Connect each folder once per computer. No NAS setup or separate VPN is required on the client. [Linux setup and remote access](deploy/README.md#linux-client-and-additional-machines) covers permissions and reconnecting.

### Command line on desktop and headless Linux

Both installers include `allmachine`. Use `allmachine status`, `allmachine config-menu`, `allmachine folders` and `allmachine update --check`. The desktop command uses the GUI registration and saved account, and the menu can control remote desktop. Changes reach the running GUI over a private local socket. Use `allmachine run` to open it. Use `allmachine start`, `allmachine restart` or `allmachine quit` to control the client. On a graphical installation these also work over SSH while the account is logged in on the PC’s screen. Add `--force` to end a client that is busy or waiting for an answer on its screen, and `--yes` to skip the confirmation. If the shell cannot find the command, use `~/.local/bin/allmachine`. An existing unrelated command is preserved and the desktop installer uses `allmachine-gui` instead.

In **Home → Machines**, requesting an update checks for a newer client. Save files first. The client waits for running jobs, terminals and viewers. A confirmed update can briefly disconnect mounted and shared folders. The status refreshes automatically while the page is open.

### Headless servers

Run `allmachine config-menu` over SSH to navigate settings with the arrow keys. Use `allmachine status` to check the client or `allmachine run` to run it in the foreground. Both clients offer worker commands, shared folders and a remote terminal. The graphical client also supports remote desktop. [Headless commands](deploy/README.md#headless-linux-servers) include user service management, folder mounting, publishing and updates.

Headless terminals block privilege elevation by default. To use the Linux account's existing sudo rules, enable **Allow sudo in terminal** locally with `allmachine config-menu`. This is a separate choice from enabling the terminal. [Terminal permissions](deploy/README.md#open-a-browser-terminal) covers its effects.

**Remote configuration** grants admins permission to turn on any supported service, including terminal and agent access. **Remote updates** is a separate permission. Both default to off. Change these grants on the machine itself. Manage approved clients under **Home → Machines**.

### Stay signed in and manage folders

On the graphical client leave **Keep me signed in after updates and restarts** selected. On a headless client run `allmachine login` once. The client can then reconnect after a restart. Revoke a saved sign-in from **Settings → My account**. The default offline limit is 30 days.

With **Remote configuration** enabled on the machine, use **Home → Machines → Folders** to connect it to shared storage. To share in the other direction, approve a dedicated parent on the source machine under **Folders → Approved parents** or run `allmachine approve-root ~/Projects`. Admins can then request an existing subfolder such as `Games/Prototype`. Enabling edits for everyone on the shared desktop requires separate approval. See [managed folders](deploy/README.md#manage-folders-from-the-dashboard).

### Share a folder from this PC

Register the source PC in **Machines**. Open **Folders → Add local folder** and choose **Share folder**. Accounts with folder access can connect and edit the files while the source client stays signed in. **Keep private** and **Stop sharing** leave the folder on this PC. Existing local folders stay private until you share them.

The dashboard lists the storage location under each project. To make a machine folder available to everyone on the shared desktop, [enable desktop mounts](deploy/README.md#mount-on-the-shared-agent-desktop) and check **Also mount on the shared agent desktop** when sharing. The desktop mount option is off by default.

## Using another machine

In the Linux app, open **Machines** and register the computer. The sidebar shows whether **Agent commands**, **Remote terminal** and **Remote desktop** are on. These features are independent and off by default.

- A registered computer shows as online in the dashboard whenever its client is running. Nothing needs to be enabled for that. Usage figures and system details can be switched off under **Preferences → Client**.
- In **Agent commands**, **Allow agent commands** lets agents run arbitrary commands as your Linux user, including access to files outside project folders. Grant it only if you trust everyone and every app with access to the shared desktop.
- In **Remote desktop**, choose **Run checks** and **Install VNC tools** as needed. On Pop!_OS COSMIC, reinstall the helper when upgrading from 0.5.5 or earlier. Select **Enable remote desktop** to allow authorized dashboard users to control this session. The choice applies to future sign-ins with this account on this PC. Choose **Always allow** in COSMIC to remember one display. Disable access from the client or tray.

Right-click the Allmachine tray icon to enable or disable the worker and remote desktop independently. While the worker is running, the menu also controls agent command access.

To run a long preview, set **Agent commands → Command time limit** to **0** for **No limit**. In the HTTPS dashboard, **Active jobs → Cancel job** cancels a queued job or asks the worker to stop a running command. You need desktop and agent command access.

The client pauses affected services before asking you to confirm an update, sign-out or other action that requires them to stop. Active commands can finish first. Canceling resumes the services that were running. **If you’re controlling this PC remotely, the viewer disconnects before the confirmation appears on the PC.**

Select the machine in the dashboard and choose **Use with agent desktop**. The server agent can create a project, launch it on that computer, inspect the output and switch to a different work machine. The client mounts the required shared location on demand when signed in with folder access.

Agents can run `allmachine guide` for instructions, `allmachine context` for a live JSON snapshot or `allmachine list` for available work machines. See [running commands and sharing screens](deploy/README.md#run-a-worker).

## Access and persistence

**People with access to the same desktop share its session.** They can use the same signed-in agents, read files available to the desktop and control each other's windows. Grant access only to trusted people. Run separate instances with separate storage for independent workspaces.

| Role | Access |
| --- | --- |
| Viewer | Project names, machine state, job status, own password and client download |
| Operator | Viewer access, shared desktop, agent commands and job output |
| Admin | Operator access, folder mounts, storage selection and user management |

An admin can create users, change roles, reset passwords and remove accounts in **Settings**. Password changes end other sessions. Logging out of Allmachine leaves provider sessions in the shared desktop intact. By default browser sessions last up to 12 hours. The Linux client renews its session every 15 minutes while connected. Turn this off in **Settings → General → Keep Linux clients signed in while connected**. Admins can adjust session duration, desktop, agent command, folder and download permissions in **Settings → General**.

Closing a browser tab keeps the desktop running. Replacing the dashboard disconnects viewers and PC mounts briefly. Running desktops stay up. Restarting a desktop closes its programs. Docker volumes retain the desktop home, dashboard accounts and history, and local projects. Back these up separately from NAS snapshots.

See the [deployment guide](deploy/README.md) for NAS permissions, HTTPS, upgrades and adding another computer for builds and tests. Register other computers from **Integrations** or in **Machines** on the client, then manage them from their cards under **Home → Machines**.

## Development

Use Python 3.11 or newer. The local demo runs temporary sample projects and workers on loopback. Account settings and the real desktop require the full container.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests
./demo --port 8791
```

The [development guide](docs/development.md) covers the checks, the code layout, dashboard and client conventions, and releasing.

The bundled profile includes Codex and Claude by default. The dashboard can install optional vendor applications on individual desktops, including Hermes in the persistent home. Versions can change between fresh builds. Check the upstream terms before redistributing a built image. The bundled [Chromium seccomp profile](deploy/chromium-seccomp.json) comes from [Microsoft Playwright](https://github.com/microsoft/playwright/blob/main/utils/docker/seccomp_profile.json) under the [Apache 2.0 license](deploy/PLAYWRIGHT-LICENSE).
