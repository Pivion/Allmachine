# Install on a private network

These examples assume a Linux Docker VM, TrueNAS NFSv4, an existing Nginx reverse proxy in Docker and one Linux user. Substitute your actual export, hostnames, Docker network and LAN range. Keep deployment settings **off the project share**.

## 1. Prepare storage

Create a dedicated dataset and restrict the export to trusted hosts. Match numeric user and group IDs across the machines that will access it. Schedule ZFS snapshots and separate backups. Keep NFS private. See [TrueNAS NFS settings](https://www.truenas.com/docs/scale/shares/nfs/addingnfsshares/).

Install your distribution's NFS client and util-linux. Create the empty directory `/mnt/projects` and add a line like this to `/etc/fstab` on each machine that needs files, including the Docker VM.

```fstab
truenas.lan:/mnt/tank/projects /mnt/projects nfs vers=4,hard,_netdev,nofail,x-systemd.automount 0 0
```

Reload systemd, start the automount, and verify it.

```sh
sudo systemctl daemon-reload
sudo systemctl start mnt-projects.automount
ls /mnt/projects
findmnt --target /mnt/projects --output FSTYPE,SOURCE,TARGET
```

Use the **exact reported source** for each machine. The launcher and worker trigger the automount, then check the filesystem type, source and target. Top-level symlinks, hidden paths and names beginning with a hyphen are skipped. A hard mount can block during an outage. Keep build caches and tool environments machine-local where possible. Editors may need polling to pick up remote changes.

## 2. Configure the Docker VM

In a checkout outside the export, run once as the user owning the deployment. Python 3.11+ is required.

```sh
python3 deploy/configure.py --dashboard work.example.com --desktop agents.example.com --source truenas.lan:/mnt/tank/projects
```

The generator creates private files in `local/` and an empty `state/` directory. It will refuse to replace existing settings. All task lists start empty. Keep the keys private.

- `server.toml` contains the dashboard login key and separate tokens for desktop and VM. Keep this on the Docker VM.
- `worker.toml` is for the main PC. `vm.toml` is for the Docker VM worker. Give each host only its own file. Use one process per worker ID. To add a worker, use another machine entry with a unique random token and a matching new worker file.
- `client.toml` contains the launcher URLs and mount details. Adjust the optional editor in each copy.
- `desktop.env` contains the Selkies login and separate Linux password. Use the Selkies login at the desktop prompt. Do not mount any of these files into project directories.

Use a dedicated Docker network shared with Nginx. If it has another name, set `PROXY_NETWORK` in the shell or the ignored `.env` file. No service publishes a host port. Use the UID/GID of the deployment user so the dashboard can read its configuration and write to the local state directory.

```sh
export PROXY_NETWORK=nginx-proxy
export APP_UID="$(id -u)" APP_GID="$(id -g)"
docker compose config --quiet
docker compose up -d --build dashboard
```

The coordinator runs as a single process. Keep SQLite on local VM storage. Do not scale multiple replicas against the same queue. If using SELinux, check labels and policy for the bind mounts.

## 3. Route web access

Use two HTTPS hosts with valid certificates. [nginx.conf.example](nginx.conf.example) contains location snippets to merge into separate existing virtual hosts. Preserve the Host header. Use the same names in DNS and the config. In Nginx Proxy Manager use the matching forwarding targets and enable WebSocket support on the desktop host.

| Host | Private upstream | Authentication |
|---|---|---|
| work.example.com | http://allmachine-dashboard:8790 | Dashboard key and your existing access policy |
| agents.example.com | http://allmachine-desktop:8080 | Selkies login and your existing access policy |

Keep both on a private network or VPN first. For external access, protect both HTTPS hosts and the stream handshake with your identity provider and MFA. The desktop grants interactive access to your projects. The dashboard's browser key creates a secure, HTTP-only, 12-hour cookie. Changing the key on the server and restarting it invalidates existing cookies.

Workers use the exact `/api/worker` route with independent bearer tokens. Restrict it to your trusted LAN or VPN at the proxy. Use split DNS if necessary so worker requests stay on the LAN and receive the correct certificate. Avoid interactive redirects on that route. The examples assume Nginx sees the client's real LAN address. Adjust this if another proxy sits in front. Test the proxy configuration and reload through your normal workflow.

## 4. Start the agent desktop

If you already run a desktop, use its HTTPS URL instead and skip this profile. For a new desktop, ensure the correct NFS export is mounted **before** starting the container. A bind mount can point at an empty local directory if the NAS was absent when Docker started. Arrange this ordering at VM boot, check it after storage outages and recreate the desktop container if the mount has changed.

```sh
ls /mnt/projects
findmnt --target /mnt/projects --output FSTYPE,SOURCE,TARGET
docker compose --profile selkies up -d desktop
```

The optional profile uses the [upstream Selkies desktop](https://docs.selkies.io/latest/start/) with software rendering, a persistent home volume, and HTTP behind the TLS proxy. Pin a tested image digest before long-term use. Verify the desktop user's numeric IDs match the export permissions. It can write the mounted projects. Narrow that bind mount if an agent should only see a subset.

Install [Codex](https://developers.openai.com/codex/cli/), [Claude Code](https://code.claude.com/docs/en/overview) and [Hermes](https://hermesagent.com/docs/user-guide/cli/) in that single desktop. Use user-local installations in its persistent home or build a derived image for system-level packages. Authenticate interactively. Reconnect from another browser to the running desktop. Live processes end if the container restarts. A persistent home only preserves files and application state saved there.

## 5. Register workers and the Linux launcher

Use a local checkout, Python 3.11+ and `findmnt`. The client also uses Tk and `xdg-open`. Transfer only the relevant settings over a trusted channel, with private file permissions. Check each local mount's source. Edit the appropriate worker file and add project-specific sections like those in [worker.example.toml](worker.example.toml). The task name is the only command selector sent by the portal. Use literal argument lists with absolute program paths. Run only trusted source under a restricted account. Keep secrets out of stdout and stderr. The UI shows the last 25 jobs and up to 8 KiB of output per job. History is retained in SQLite.

```sh
# On the main desktop
python3 -m allmachine worker local/worker.toml

# On the Docker VM, in its own checkout
python3 -m allmachine worker local/vm.toml

# On the desktop or laptop for local editing
python3 -m allmachine client local/client.toml
```

For a long-running worker, adapt [allmachine-worker.service](allmachine-worker.service) to the checkout and config paths and install under `~/.config/systemd/user/`. Start with `systemctl --user daemon-reload` then `systemctl --user enable --now allmachine-worker.service`. A user service may stop at logout unless lingering is configured.

For an interactive GPU application, add a machine's optional `screen` URL in `server.toml`, pointing to a separately secured remote display on that host. For example, [native Selkies](https://docs.selkies.io/latest/native/) can provide a browser stream on supported Linux systems. The background worker itself never streams a screen.

## 6. Verify before real work

Sign in, confirm the expected project and worker, then run a harmless task on a scratch project. Close the browser and reconnect. Verify the log, test a second worker, and confirm the launcher opens the same saved files. A missed heartbeat marks a worker offline after about 20 seconds. A queued job waits for that host. If a running worker vanishes, first check the machine for surviving processes. Its next idle poll marks the previous run interrupted. Never launch another copy of a worker with that ID while the first is still running.
