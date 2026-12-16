# Deployment guide

Allmachine runs as one service in [compose.yaml](../compose.yaml). The dashboard serves both the app and the authenticated desktop. Its HTTP listener uses port 8790 and the optional direct LAN HTTPS listener uses port 8791. Selkies listens on loopback inside the container. The dashboard authenticates desktop HTTP and WebSocket requests under `/desktop/`.

## Set up the web address

The default URL is `http://127.0.0.1:8790`. Use a dedicated hostname with HTTPS for other machines. Set the following values in a private `.env` file beside `compose.yaml`. Substitute your own hostname and storage group.

```dotenv
PUBLIC_URL=https://work.example.com
BIND_ADDRESS=127.0.0.1
PROJECT_GID=1000
```

A host-based reverse proxy can forward to `http://127.0.0.1:8790`. If your proxy runs in Docker, connect Allmachine to its existing network through `compose.override.yaml` and forward to `http://allmachine:8790`. Replace `proxy-network` with that network's actual name.

```yaml
services:
  allmachine:
    networks: [web]
networks:
  web:
    external: true
    name: proxy-network
```

Configure the proxy yourself. Preserve the original Host and Origin, route the whole hostname, enable WebSockets and allow long connections. Use one HTTPS certificate and the same hostname for the dashboard and desktop. Keep the desktop's internal port 8080 private. For external access, use a VPN or an access gateway with MFA. The dashboard provides password authentication. Workers need non-interactive HTTPS access to `/api/worker` with their own bearer tokens. Limit this route to machines that need it.

Run `docker compose config --quiet` and `docker compose up -d --build`. Use the latest setup token from `docker compose logs allmachine | grep 'Allmachine setup token' | tail -1`. Limit log access to administrators. Once the first admin is created, the token expires. Keep a second trusted admin for recovery.

### Change hostnames without a restart

Open **Settings → Web access** from a working address. Set a new primary HTTPS URL or add an alternate hostname. Use exact addresses with no wildcards or paths. Save and sign in at the new address before removing the old one. DNS and proxy routes are managed separately. Changing the primary hostname while connected to it keeps it as an alias. Changes apply immediately and persist in the dashboard volume. Changing the deployment’s `PUBLIC_URL` resets its browser addresses at startup for recovery.

### Optional direct LAN access

Set `LAN_IP` in `.env` to a private IPv4 address assigned to the host. This replaces `BIND_ADDRESS` for the HTTP port. The other listener uses `LAN_HTTPS_PORT`, default 8791. Both operate in the same container. The direct address accepts private IPv4 clients. Keep both ports off the internet. **Settings → Docker** can generate the host configuration. Merge it with existing settings and recreate the container. Publishing ports, mounting folders and changing numeric groups require Docker host access.

For example, `https://192.168.1.20:8791/desktop/` connects directly to the LAN desktop. Sign in on that address once per browser session. **Settings → This browser** offers the certificate, its SHA-256 fingerprint and a route preference. The direct TLS listener has a unique self-signed certificate for that server IP. Verify its fingerprint over a trusted connection and trust only the intended certificate on each device. The private key remains in `dashboard-data`. Use the following from the server to check the fingerprint.

```sh
docker compose exec -T -u 19001:19001 allmachine sh -c 'openssl x509 -in "/var/lib/allmachine/lan-tls/$LAN_IP/server.crt" -noout -dates -fingerprint -sha256'
```

The generated certificate lasts one year. To renew it, move the corresponding IP directory in the dashboard volume to a private backup, restart the service and verify the replacement certificate. The plain LAN dashboard on port 8790 sends data without encryption and redirects desktop opens to the TLS listener. Turn off plain HTTP in **Settings → Web access** after confirming HTTPS works. Browser desktop features require a secure context.

## Choose where projects live

Setup creates an administrator without requiring storage. Add named locations in **Settings → Storage**. **Browse folders** stays within attached roots. Choose the root itself or navigate to any accessible subfolder. Select **Use this folder**, check the connection, and save. Edit, remove or change the default at any time when the job queue is idle. Earlier deployments retain their selected location. Removing a location leaves all files in place.

The default location is linked at `/mnt/projects`. All connected locations appear under `~/Storage` in the agent desktop. Each direct child directory is a project. Hidden folders, symlinks and names starting with a hyphen are skipped. Duplicate project names receive a location suffix in the dashboard. Use distinct names for projects that also run on remote workers.

Only attach folders the shared desktop may access. Desktop users can still open attached files even when removed from the list. Close open projects before changing locations.

### Local folder

The default `projects` volume is available as `/storage/local`. To use an existing host directory, add this mapping to `compose.override.yaml`. When combining examples, put all keys under one `services.allmachine` entry.

```yaml
services:
  allmachine:
    volumes:
      - type: bind
        source: /srv/projects
        target: /storage/local
        bind:
          create_host_path: false
```

Create the directory on the host first. Grant the storage group read, write and directory traversal permissions, including for new files. Set `PROJECT_GID` to that numeric group. The desktop runs as UID 1000 and the dashboard runs as UID 19001. Both receive the project group. Keep the dashboard database off the share.

### Mounted NFS or SMB share

Mount the share on the Docker host. For NFS, install the host's NFS client and create an empty mount directory. A systemd automount can use an entry like this in `/etc/fstab`.

```fstab
nas.lan:/tank/projects /mnt/projects nfs vers=4,hard,_netdev,nofail,x-systemd.automount 0 0
```

On systemd hosts, reload systemd, start `mnt-projects.automount`, then list the directory to trigger the mount. Run `findmnt -T /mnt/projects -o FSTYPE,SOURCE,TARGET`. Check the expected server and permissions before starting Allmachine. Keep SMB credentials on the host.

Use the local bind example with `source: /mnt/projects` and `target: /storage/nas`. Mounting just a subdirectory of a larger share is supported. Apply the change with `docker compose up -d`. Choose **NAS share** under **Settings → Storage**. Leave the subfolder empty for the entire attached folder. Use **Check connection** and save.

The server checks for a real NFS or SMB filesystem and remembers the source. It marks the NAS unavailable if the mounted source changes. Hard mounts may block while the server is unreachable. After a host remount, verify it and run `docker compose up -d --force-recreate` to refresh the bind.

### New NFS share from the dashboard

Select **Storage → NAS share → Attach a new NFS share**. Enter a unique location ID, host and export path, then download the configuration. The generated Compose override defines an NFSv4 Docker volume. It requires a reachable export that permits the Docker host. Save it as `compose.override.yaml` beside `compose.yaml`, merging any existing override. The JSON syntax is valid YAML. Run `docker compose up -d` on the host. Reopen Settings and choose the new location ID. Additional mount points use `/storage/extra/nas/<id>` or `/storage/extra/local/<id>`. Generate a bind mapping under **Settings → Docker** for an existing host directory.

Docker mounts new exports. The application has no host mount privileges or Docker socket. For authenticated SMB or custom NFS options use a host mount.

## Linux client and additional machines

### Install and sign in

Download the client from the dashboard, extract the ZIP, and run `sh install.sh` in the extracted Allmachine directory. Install Python 3.11+, xdg-utils, util-linux and either a distribution PySide6 package or Python venv and pip support. The installer uses system PySide6 when available. Otherwise, it installs PySide6 Essentials in a virtual environment under `~/.local/share/allmachine/venv`. With system PySide6 you can also run `python3 run.py` from the extracted directory.

Choose **Connection** and enter your HTTPS address, username and password. Sign-in uses a separate in-memory session. The client never saves the password. If using a self-signed private address, select the verified certificate from **Settings → This browser**. Opening the dashboard or desktop in a browser may require its own sign-in. Automatic mode checks the advertised LAN endpoint against the certificate received from your authenticated server before choosing a direct browser route. When unavailable it uses your configured server address. Use the public HTTPS address at sign-in to keep that fallback available.

### Connect storage

Admins and operators can discover configured locations. Server-only local folders open in the agent desktop. To work on this PC, add one or more local folders and existing NAS mounts under **Projects**. Local folders are independent on each machine. Use the same NAS project parent on each computer to share saved files.

For on-demand NFSv4 on systemd Linux, install polkit, iproute2 and the distribution’s NFS client (`nfs-utils` or `nfs-common`). Select the advertised NAS, then **Connect NFS**. Review the export and authorize the system mount locally. Each approved share gets a dedicated target under `/run`. A transient [systemd automount](https://man7.org/linux/man-pages/man1/systemd-mount.1.html) mounts on access and expires after five minutes idle. Approval is specific to the server and export. The client remembers the choice, but polkit may prompt again after a reboot. **Forget** clears the association and leaves active files and system mounts alone. The client never modifies fstab. Use **Use existing mount** for custom mount options, SMB, or a separately mounted parent export.

File access follows NAS permissions. Ensure that each computer's user and group IDs have appropriate access to the project folders. Never grant a user broad permissions just to fix a single project's access. Verify writes on a scratch file before starting work.

### Away from home

Connect your existing VPN before opening the share. A routed VPN such as [Tailscale with a subnet router](https://tailscale.com/docs/features/subnet-routers) can provide access to private addresses. Limit access to the needed hosts and check the [TrueNAS allowed networks and hosts](https://www.truenas.com/docs/scale/shares/nfs/addingnfsshares/). Do not publish NFS through internet port forwarding. The dashboard HTTPS proxy only serves the app and remote desktop.

The client accepts private IPv4 exports using an interface shared with the verified direct server, or the exact trusted VPN interface selected in **Preferences**. If your VPN only routes the NAS, enter the interface name (for example `wg0` or `tailscale0`) before connecting. Allmachine does not install or manage a VPN. The mount uses hard NFS semantics. Unreachable servers may block filesystem operations. Close files before disconnecting. For slow or unstable connections use the remote desktop so project I/O stays on the server LAN.

### Run a worker

1. On the powerful machine, sign in with an administrator account. Use **Worker → Register** to create a unique ID and display name. Alternatively, an admin can register the machine under **Settings → Machines** and supply a private worker file. **Import file** reads its identity and key only. Keep the primary server URL consistent across both devices.
2. Start with **Monitoring only**, or choose a mounted NAS folder. **Add task** allows a project, task name, absolute executable and arguments. Only approve trusted tools and code. Use an unprivileged user. Arguments are passed directly without shell expansion.
3. Choose whether to report CPU, memory and disk usage or start the worker after signing in. Click **Start worker**. Only approved projects and tasks are advertised. Start tasks from the dashboard on the laptop. Stop the worker to edit tasks. Stopping lets the current job finish.
4. Supported desktops show a system tray icon. Closing the window keeps the app active by default. Choose **Quit** to stop it. On desktops without a tray, minimize the window instead.

The worker key lives in a user-private `~/.config/allmachine/machine.json`. Forgetting the registration removes that computer's local copy. Revoke or rotate it under **Settings → Machines**. Commands and mount choices live in `preferences.json`. Keep secrets out of task arguments and output. Existing workers can still use [worker.example.toml](worker.example.toml) with `python3 run-worker.py /path/to/worker.toml`, or adapt the [user service](allmachine-worker.service) for a checkout. Run one worker per ID.

### Launcher updates

**Preferences → Check for updates** contacts the original configured HTTPS update source. Stop the worker before installing an update. The installer checks the version, SHA-256 digest and expected package file list and preserves local settings. Only update from a trusted server. Administrators can disable the code-only feed under **Settings → General**. Existing version 0.2.1 clients can upgrade in place. If the Qt interface is unavailable following an upgrade, install PySide6 or run the latest ZIP installer once.

By default the dashboard shows the latest 25 jobs with up to 8 KiB of output per job. Keep secrets out of task output. A worker goes offline after about 20 seconds without a heartbeat. A queued task waits for that host. Check the original machine for running processes after a disconnect. An idle worker marks its previous unfinished task interrupted.

## Updates and recovery

Back up `agent-home`, `dashboard-data` and `projects` while the service is stopped, plus any host folders or NAS datasets. Protect the desktop profile like an account credential. Keep private copies of `.env`, the Compose override and worker settings. Use `docker compose up -d --build` after updating the checkout. Avoid deleting volumes during upgrades. Run one dashboard instance per database.

When upgrading from the earlier split-container prototype, keep the same Compose project name to reuse the agent home. Retire the old services without removing volumes. Copy the stopped queue database to `/var/lib/allmachine/jobs.sqlite` with owner `19001:19001` before first startup. Replace old per-service configuration with the new environment settings and volumes. The new administrator is created with the setup token. The old dashboard key and Selkies password are retired.
