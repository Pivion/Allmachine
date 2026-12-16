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

Click **Download Linux client** and extract the ZIP on a Linux computer with Python 3.11+, Tk, util-linux and xdg-utils. Run `python3 run.py` from the extracted Allmachine directory. Run `sh install.sh` to add it to the application menu. **Preferences** lets you choose browser-only access, an existing local folder or a mounted NAS folder. The latter triggers a configured automount and verifies its source. Use the same share on each computer to see the same saved files. Keep build caches local when possible.

Launcher 0.2.1 and later check for updates over verified HTTPS. **Update** downloads a versioned package, checks its SHA-256 digest and expected file list, and restarts the launcher. Local preferences and the server address are preserved. Only install updates from a server you trust. In Preferences you can disable startup checks or check manually from the launcher. Admins can turn off the public, code-only update feed under **Settings → General**. The authenticated client ZIP also contains the configured address and installer. Worker credentials are delivered separately.

To run builds or tests on a stronger machine, configure a worker on that machine. The launcher alone opens files and the website. A worker polls the dashboard and runs only tasks defined in its own local config. Build scripts execute project code, so use trusted projects and an unprivileged account.

1. Set a primary HTTPS site in **Settings → Web access**. Register a machine under **Settings → Machines** and download its private worker file. Specify the project root on that machine and the exact mount source reported by `findmnt`. For a subdirectory, add `mount` with the actual mount point.
2. Keep the worker file private. The key is issued only once. To replace it, rotate the key under Machines and install the new file on that worker. The optional screen address points to a separately secured remote display. Existing `workers.toml` entries are supported. Dashboard edits or removal override those entries.
3. Adapt the task definitions in [worker.example.toml](worker.example.toml) locally. Use absolute executables with separate arguments. The downloaded config starts without runnable tasks.
4. From the extracted client run `python3 run-worker.py /path/to/worker.toml`. Alternatively adapt the [user service](allmachine-worker.service) for a checkout. Only run one process per worker ID.

By default the dashboard shows the latest 25 jobs with up to 8 KiB of output per job. Keep secrets out of task output. A worker goes offline after about 20 seconds without a heartbeat. A queued task waits for that host. Check the original machine for running processes after a disconnect. An idle worker marks its previous unfinished task interrupted.

## Updates and recovery

Back up `agent-home`, `dashboard-data` and `projects` while the service is stopped, plus any host folders or NAS datasets. Protect the desktop profile like an account credential. Keep private copies of `.env`, the Compose override and worker settings. Use `docker compose up -d --build` after updating the checkout. Avoid deleting volumes during upgrades. Run one dashboard instance per database.

When upgrading from the earlier split-container prototype, keep the same Compose project name to reuse the agent home. Retire the old services without removing volumes. Copy the stopped queue database to `/var/lib/allmachine/jobs.sqlite` with owner `19001:19001` before first startup. Replace old per-service configuration with the new environment settings and volumes. The new administrator is created with the setup token. The old dashboard key and Selkies password are retired.
