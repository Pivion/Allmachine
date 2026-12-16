# Deployment guide

Allmachine runs as one service in [compose.yaml](../compose.yaml). Its dashboard is the only published port. Selkies listens on loopback inside the container. The dashboard authenticates desktop HTTP and WebSocket requests under `/desktop/`.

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

### Optional direct LAN access

Set `LAN_IP` in `.env` to a private IPv4 address assigned to the Docker host. For example, `LAN_IP=192.168.1.20` publishes [the dashboard](http://192.168.1.20:8790) at that exact address after `docker compose up -d --build`. This replaces the port binding specified by `BIND_ADDRESS`. The app accepts this additional hostname from private IPv4 clients. The original `PUBLIC_URL` remains available to the proxy on its Docker network. Downloaded launchers use the address you visited.

Direct HTTP sends passwords, setup tokens and session data without encryption. Use it only on a trusted network. Prefer the HTTPS address for sign-ins and the desktop. Some browser features require a secure context. Keep port 8790 off the internet. Remove `LAN_IP` and recreate the container to turn direct access off.

## Choose where projects live

Attach only the folders the shared desktop may access. **Storage selection changes the Projects shortcut and project list.** Desktop users can still open any other attached volume. Back up files and close open projects before changing storage. Active queued or running tasks block a change. Each top-level folder becomes a project. Hidden folders, symlinks and names starting with a hyphen are skipped.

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

Use the local bind example with `source: /mnt/projects` and `target: /storage/nas`. Mounting just a subdirectory of a larger share is supported. Apply the change with `docker compose up -d`. Choose **NAS share** during setup or open **Settings → Project storage**. Leave the subfolder empty for the entire attached folder. Use **Check connection** and save.

The server checks for a real NFS or SMB filesystem and remembers the source. It marks the NAS unavailable if the mounted source changes. Hard mounts may block while the server is unreachable. After a host remount, verify it and run `docker compose up -d --force-recreate` to refresh the bind.

### New NFS share from the dashboard

Select **NAS share → Attach a new NFS share**. Enter the host and export path, then download the configuration. The generated Compose override defines an NFSv4 Docker volume. It requires a reachable export that permits the Docker host. Save it as `compose.override.yaml` beside `compose.yaml`, merging any existing override. The JSON syntax is valid YAML. Run `docker compose up -d` on the host. A restart during first setup rotates the token. Reopen setup, get the latest token and check the connection.

Docker mounts new exports. The application has no host mount privileges or Docker socket. For authenticated SMB or custom NFS options use a host mount.

## Linux client and additional machines

Click **Download Linux client** and extract the ZIP on a Linux computer with Python 3.11+, Tk, util-linux and xdg-utils. Run `python3 run.py` from the extracted Allmachine directory. Run `sh install.sh` to add it to the application menu. **Preferences** lets you choose browser-only access, an existing local folder or a mounted NAS folder. The latter triggers a configured automount and verifies its source. Use the same share on each computer to see the same saved files. Keep build caches local when possible.

To run builds or tests on a stronger machine, configure a worker on that machine. The launcher alone opens files and the website. A worker polls the dashboard and runs only tasks defined in its own local config. Build scripts execute project code, so use trusted projects and an unprivileged account.

1. Copy [workers.example.toml](workers.example.toml) to `local/workers.toml` on the Docker host. Choose a unique ID per worker, reserving `vm` for the integrated server. Generate a separate key for each worker with `python3 -c 'import secrets; print(secrets.token_urlsafe(36))'`. Set the key on both ends and keep the files private.
2. Copy the full server-side list into the data volume, then restart Allmachine during a maintenance window. Restarting closes open desktop applications.

   ```sh
   docker compose exec -T -u 19001:19001 allmachine sh -c 'umask 077; cat > /var/lib/allmachine/workers.toml' < local/workers.toml
   docker compose restart allmachine
   ```

3. On the worker, adapt [worker.example.toml](worker.example.toml). Enter the same machine ID, worker key and dashboard URL. Set the root and exact source from `findmnt`. For a subdirectory, specify `mount` as the actual mount target. Use approved tasks with absolute executables and separate arguments. The optional `screen` URL on the server links to an independently configured remote display.
4. From the extracted client directory run `python3 run-worker.py /path/to/worker.toml`. Alternatively adapt the [user service](allmachine-worker.service) for a checkout. Only run one process per worker ID. Test on a scratch project before running real builds.

The dashboard shows the latest 25 jobs with up to 8 KiB of output per job. Keep secrets out of task output. A worker goes offline after about 20 seconds without a heartbeat. A queued task waits for that host. Check the original machine for running processes after a disconnect. An idle worker marks its previous unfinished task interrupted.

## Updates and recovery

Back up `agent-home`, `dashboard-data` and `projects` while the service is stopped, plus any host folders or NAS datasets. Protect the desktop profile like an account credential. Keep private copies of `.env`, the Compose override and worker settings. Use `docker compose up -d --build` after updating the checkout. Avoid deleting volumes during upgrades. Run one dashboard instance per database.

When upgrading from the earlier split-container prototype, keep the same Compose project name to reuse the agent home. Retire the old services without removing volumes. Copy the stopped queue database to `/var/lib/allmachine/jobs.sqlite` with owner `19001:19001` before first startup. Replace old per-service configuration with the new environment settings and volumes. The new administrator is created with the setup token. The old dashboard key and Selkies password are retired.
