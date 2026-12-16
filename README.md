# Allmachine

Open a shared development desktop from a browser. Keep your project folders on a NAS or on the Docker host. Switch between your laptop and desktop without syncing files.

One Linux container runs the dashboard and [Selkies](https://docs.selkies.io/latest/start/). Open **Agent desktop** to launch [Codex in ChatGPT](https://learn.chatgpt.com/docs/linux/linux-app), [Claude Code in Claude Desktop](https://support.claude.com/en/articles/10065433-install-claude-desktop), [Hermes Desktop](https://hermesagent.com/docs/user-guide/desktop) or the Projects folder. Each provider has its own sign-in or model settings.

## Start on a Linux x86-64 Docker host

Use Docker Engine with Compose v2 or newer. The first build downloads the desktop and application packages. Keep the checkout and the database on the Docker host, outside the project share.

```sh
docker compose up -d --build
docker compose logs allmachine | grep 'Allmachine setup token' | tail -1
```

Open [the dashboard](http://127.0.0.1:8790) on the host. For a remote server, set the public URL and route HTTPS as described in the [deployment guide](deploy/README.md).

1. Enter the latest single-use token from the logs, choose an administrator name and set a password of at least 12 characters. Restarting before setup generates a new token.
2. Select **Local folder** for the persistent server volume or **NAS share** for attached NFS or SMB storage. Choose an existing subfolder if needed. Use **Check connection**, then **Create administrator**. For a new NFS export, **Attach a new NFS share** generates a Compose override for the host.
3. Open **Agent desktop**. The first Hermes installation runs in the background. The project root is `/mnt/projects`. Each direct child directory is a project. Use **Settings** to change project storage later. Files stay where they are.
4. Use **Download Linux client** for a launcher on another machine. Choose browser-only access for a laptop without the share. To edit locally, select the same NAS folder via a Linux mount or automount on that machine.

## Access and persistence

**One desktop is shared by all admins and operators.** They can use the same signed-in agents, read files available to the desktop and control each other's windows. Grant access only to trusted people. Run separate instances with separate storage for independent workspaces.

| Role | Access |
| --- | --- |
| Viewer | Project names, machine state, job status, own password and client download |
| Operator | Viewer access, shared desktop, tasks and job output |
| Admin | Operator access, storage selection and user management |

An admin can create users, change roles, reset passwords and remove accounts in **Settings**. Password changes end other sessions. Logging out of Allmachine leaves provider sessions in the shared desktop intact. Browser sessions last up to 12 hours.

Closing a browser tab keeps the desktop running. A container restart ends running desktop programs. Docker volumes retain the desktop home, dashboard accounts and history, and local projects. Back these up separately from NAS snapshots.

See the [deployment guide](deploy/README.md) for NAS permissions, HTTPS, upgrades and adding another computer for builds and tests. The built-in server advertises a storage check. Tasks on other computers require a configured worker.

## Development

Use Python 3.11 or newer. The local demo runs temporary sample projects and workers on loopback. Account settings and the real desktop require the full container.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests
./demo --port 8791
```

The container builds with vendor packages and installs Hermes into its persistent home. Versions can change between fresh builds. Check the upstream terms before redistributing a built image. The bundled [Chromium seccomp profile](deploy/chromium-seccomp.json) comes from [Microsoft Playwright](https://github.com/microsoft/playwright/blob/main/utils/docker/seccomp_profile.json) under the [Apache 2.0 license](deploy/PLAYWRIGHT-LICENSE).
