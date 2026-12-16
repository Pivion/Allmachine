# Allmachine

Open a shared development desktop from a browser. Keep your project folders on a NAS or on the Docker host. Switch between your laptop and desktop without syncing files.

One Linux container runs the dashboard and [Selkies](https://docs.selkies.io/latest/start/). Open **Agent desktop** to launch [Codex in ChatGPT](https://learn.chatgpt.com/docs/linux/linux-app), [Claude Code in Claude Desktop](https://support.claude.com/en/articles/10065433-install-claude-desktop), [Hermes Desktop](https://hermesagent.com/docs/user-guide/desktop) or the Projects folder. Each provider has its own sign-in or model settings.

## Quick start

Use a Linux x86-64 Docker host with the Compose plugin. In a checkout on the server, run the installer once with the server’s private IPv4 address. This builds one image locally. The first build downloads the desktop and application packages.

```sh
./install 192.168.1.20
docker compose logs allmachine | grep 'Allmachine setup token' | tail -1
```

Open `https://192.168.1.20:8791` with your own server IP. Verify the local certificate fingerprint against the installer output. To run on the Docker host alone, use `./install` without an address and open [the loopback dashboard](http://127.0.0.1:8790). For existing deployments use `docker compose up -d --build` with the existing settings.

1. Enter the one-time token, username and password to create the administrator. The token rotates if you restart before setup. Storage can wait.
2. In **Settings → Storage**, choose a local volume or an attached NAS share. Click **Browse folders**, open the project parent, then **Use this folder → Add location**. Add as many locations as you need and choose a default. Each direct child folder represents one project.
3. **Open desktop** launches the shared Selkies desktop. **Projects** opens your default location. **All storage folders** opens the full list. Hermes installs in the background on first startup.
4. For a public URL, enter the HTTPS hostname in **Settings → Web access**. Route your proxy to the dashboard with WebSockets enabled. **Open over LAN** connects to the private server directly. **Settings → This browser** lets you prefer that route and download the LAN certificate.
5. Click **Download Linux client**, extract the ZIP on a Linux computer and run `sh install.sh` from the extracted Allmachine directory. Open Allmachine from your application menu and sign in using the HTTPS dashboard address. Existing installations can use the built-in updater.

## Linux desktop client

| Section | What you can do |
| --- | --- |
| Connection | Choose a server, sign in and choose browser access, project access or worker setup. |
| Projects | Select a location and click **Connect folder**. Open the mounted projects in your file manager or editor. |
| Machines | Check CPU, RAM and system disk usage on this PC and reporting workers. |
| Worker | Register this machine, start monitoring, or allow specific tasks for a connected project folder. |
| Preferences | Choose the editor, LAN or public route, tray behavior and updates. Check or install connection tools. |

The installer checks the tools on each computer and helps install missing packages. The desktop needs Python 3.11+, Qt for Python and FUSE support. A system package installation may request administrator approval.

Allmachine serves both NAS and server-local folders through an encrypted WebSocket. Sign in with the public HTTPS address to use automatic routing. The app prefers a verified LAN connection at home and uses the public address when away. Connect each folder once per computer. No NAS setup or separate VPN is required on the client. [Linux setup and remote access](deploy/README.md#linux-client-and-additional-machines) covers permissions and reconnecting.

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

The container builds with vendor packages and installs Hermes into its persistent home. Versions can change between fresh builds. Check the upstream terms before redistributing a built image. The bundled [Chromium seccomp profile](deploy/chromium-seccomp.json) comes from [Microsoft Playwright](https://github.com/microsoft/playwright/blob/main/utils/docker/seccomp_profile.json) under the [Apache 2.0 license](deploy/PLAYWRIGHT-LICENSE).
