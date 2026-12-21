# Deployment guide

[Compose](../compose.yaml) starts the dashboard and a restricted manager. The dashboard requests the first desktop from the manager. Compose creates and upgrades both services. The manager controls only the desktop containers through its private API. The dashboard serves HTTP on 8790 and optional direct LAN HTTPS on 8791. Selkies listens on loopback in each desktop. Private Unix sockets carry browser traffic to the selected desktop. The dashboard checks account and desktop permissions on HTTP and WebSocket requests.

## Managed desktops

Use a Linux Docker Engine supporting API 1.47 and volume subpaths. Only the manager mounts `/var/run/docker.sock`. Docker control is powerful enough to modify the host. Review the image and run this stack only on infrastructure you trust. The manager has no network interface outside loopback, a read-only root filesystem and a private control socket. Only the dashboard UID can request desktop operations. The manager creates containers from its own image with fixed startup commands. It only uses storage roots and GPU devices explicitly attached to the server. The dashboard and desktops have no Docker socket.

1. In **Home → Cloud desktops**, select **New cloud desktop**. Use HTTPS or the default localhost installation. Choose a unique name and who can open the desktop. Administrators can manage up to 12 desktops per installation. The General desktop access policy also applies. Each session has a persistent home. People opening the same desktop share all windows and signed-in accounts.
2. Select CPU and memory limits. Zero uses available host resources. Rendering and encoding are independent. Additional desktops start with software graphics. You can opt into setting up Hermes in each home. Its dependencies and caches can consume several GiB.
3. Enable workspace access only for trusted desktops. This grants access to the entire mapped storage roots, opted-in machine folders, and the same agent broker and work-enabled machines. The worker preference is set separately per desktop. Leave it off for an independent home. On the default desktop, workspace access follows the existing global sharing model.
4. Use the dashboard selector to open the desktop. The default path is `/desktop/`. Additional paths use `/desktop-<id>/`. Route the whole origin through the proxy. The management panel can start, stop, restart and edit a desktop. Resource or workspace changes recreate it. Save open work before applying changes.
5. The manager starts sibling containers with the Docker restart policy `unless-stopped`. They can keep running while the dashboard is recreated. They are outside the Compose service list. Stop each desktop before taking the whole installation offline. Check `docker ps -a --filter label=lt.allmachine.project=allmachine` for the default project name.

### Delete and restore desktops

**Delete** stops and removes the selected desktop container. It closes the applications and discards its disposable layer. The home is retained unless you explicitly select permanent deletion and type the current desktop name. Shared NAS, server project and PC folders remain intact. Workspace operations wait for the job queue to be idle. If you delete the default desktop, it stays deleted. The client can open the first remaining desktop your account can access.

**Saved homes** lists retained volumes and allows **Restore** or **Delete home**. Saved homes contain credentials and still occupy disk space. Restoring uses the previous desktop settings, including who can open the session, and the current installation image. Check those sharing settings before restoring a desktop used by others. Permanent deletion removes only the verified home volume and cannot be undone. Back up any files you need first.

### Upgrade from 0.5.x

Keep the same Compose project name. The manager adopts the existing `<project>_agent-home` volume for the default desktop. The dashboard keeps its accounts, queue, storage and saved graphics settings. Remove any extra home mount on the dashboard. Review overrides for the new folder propagation settings below. Make a recovery copy before upgrading. Keep `dashboard-data`, `projects`, the default home and additional `<project>_home-<id>` volumes. Do not remove volumes during updates. After an image upgrade, use **Apply image update** for each desktop when ready. Changes inside the old container outside its persistent home or mapped storage are discarded on recreation.

## Desktop applications and Ubuntu packages

Open **Home → Cloud desktops → App catalog** to browse the available apps. **Add application** takes a display name and one exact package name from the Ubuntu index bundled with the server, for example `micro`. Entries are available to all administrators and persist in the dashboard data volume. Package names are validated. The form does not accept commands, third-party repositories or URLs.

Select **New desktop → Choose apps** or **Recreate** on an existing desktop. Search by name, package or category. **Defaults** restores the starting selection for this image. **Clear** keeps the core system, required dependencies and packages built into the image outside the managed application set. Each desktop supports up to 64 optional choices. Packages required by the image are marked as included. User-installed programs in the home can persist separately. **Installed applications** in the desktop client lists applications registered with Linux. Command-line tools run from a terminal.

The manager applies the selection in the new desktop container. It removes deselected optional desktop packages and uses Ubuntu or the configured vendor source for missing packages. Internet access is required for downloads. A saved marker avoids reinstalling packages on an ordinary restart. If a replacement fails during system package setup, the manager attempts to recover the previous container. If a first install fails, the desktop stays listed so you can change the choices with **Recreate** or remove it. Hermes is prepared separately as the desktop user after startup. Deselecting it stops automatic preparation and removes managed shortcuts while retaining user files.

**Update apps** is an on-demand action for one desktop. Save open work before confirming. The manager waits for an idle workspace, recreates the selected desktop from the installed image and starts it using the same home and catalog choices. Even selected packages already present in the image are checked against the configured repositories. Codex uses the vendor's current Debian package. An existing Hermes installation runs its own updater and desktop build as the desktop user. The dashboard records the last successful check. Ordinary restarts reuse the installed packages.

The replacement discards manual changes outside the home and mounted storage. A failed replacement can restore the old container, but changes that Hermes has already made in the persistent home remain. Keep a backup. This action does not update the host, unrelated packages or tools installed manually in the home. **Apply image update** uses the server image and can reset applications to the versions in that image. Choose **Update apps** to apply that image and refresh selected apps together.

### Software app inside a desktop

**Edit → Allow installing Ubuntu packages from inside this desktop** adds a **Software** app to that desktop. It is off by default and changing it recreates the desktop. With it on, anyone who can open the desktop can install, remove and update software without recreating it. There is one list of apps per desktop, and the dashboard mirrors it:

- The Software app installs and removes both catalog apps (Blender, Chrome, VS Code and so on, each from the source the catalog trusts for it) and any other package from Ubuntu's repositories. Whatever is installed or removed there appears on the desktop's card and in **Recreate → Choose apps** within a few seconds, with no recreation. Packages that are not in the catalog are listed under **Installed from the desktop**.
- Choosing apps on the dashboard still works and recreates the desktop. The dashboard can keep or drop a package that was added inside a desktop but cannot add one that is not in the catalog.
- The desktop session still cannot become root. A small helper runs beside it as root and accepts four operations on exact package names: install, remove, update and refresh the package list. It takes no commands, versions, URLs or repositories. A name that is not a catalog app must be an installable Ubuntu package; packages that need snap are refused. Hermes is set up at creation and stays under **Recreate**.
- The lists are stored with the desktop (up to 64 catalog apps and 200 other packages). **Recreate**, **Update apps** and image updates reinstall them. A package Ubuntu no longer carries is skipped instead of failing the desktop. Removing a package leaves its dependencies until the next recreation.
- Turning the switch off keeps what is installed and stops the dashboard following the desktop.
- The same actions are available in a terminal: `allmachine software search|install|remove|update|list|refresh`.

Treat the switch as granting system-level control of that one container to everyone who can open the desktop: package installation scripts run as root inside it. It does not widen access to the host, other desktops or storage beyond what the desktop already has.

### Allmachine control from a cloud desktop

**Edit → Allmachine control from inside this desktop** lets people and agents in one cloud desktop manage Allmachine itself with `allmachine admin`. It is off by default, set per desktop, and changing it recreates that desktop. Each level includes the ones before it:

| Level | Adds |
| --- | --- |
| Read only | Cloud desktops and their settings, machines and client versions, users, storage, settings, the manager's last error and the change lists |
| Manage cloud desktops | Create, edit, start, stop, restart, recreate, apply an image update, update apps, restore, delete while keeping the home, and add catalog apps |
| Manage cloud desktops and machines | Configure registered machines, request client updates, manage their folders, choose the default machine and cancel jobs |
| Full administration | Server settings, storage, graphics, machine registrations and users |
| Development | A single-use link from `allmachine admin web` that signs a browser in to this dashboard as that desktop's administrator service account, and `allmachine admin deploy COMMIT` on a host that opted in, for developing Allmachine itself |

How it is kept in bounds:

- Each desktop reaches the dashboard through a socket in its own private bridge folder, so the dashboard knows which desktop is asking. The desktop never holds a password or a stored session; its tool only passes requests to a root-side relay.
- The dashboard checks every request against the level's list of allowed actions, then runs it through the same API and validation the dashboard itself uses, as a service account named `desktop:<id>`. That account cannot sign in with a password and is not listed under Users.
- A desktop can never change a control level, its own or another's, and a desktop it creates starts with control off. Permanently deleting a home always needs a person on the dashboard.
- Every change made this way is recorded with the desktop it came from. **Edit** on the desktop's card shows the latest ones and `allmachine admin log` lists them.
- Lowering the level or deleting the desktop ends that desktop's sessions at once, web sessions included. A dashboard restart ends them too.

Treat the level as a grant to everyone who can open that desktop and to every program running in it. Full administration can create users, so it is equivalent to an administrator account; Development makes that explicit with a browser session. Keep both for desktops only administrators can open.

#### Redeploying from a Development desktop

This is off unless the host operator turns it on. Add the source checkout to `.env` beside `compose.yaml`, as a path the dashboard sees inside its storage, then run `docker compose up -d` once:

```sh
SELF_DEPLOY_SOURCE=/storage/nas/Allmachine
```

`SELF_DEPLOY_DOCKER` (default `/usr/bin/docker`) and `SELF_DEPLOY_PLUGINS` (default `/usr/libexec/docker/cli-plugins`) name the host's own Docker programs if they live elsewhere.

With that set, a desktop at the Development level can run `allmachine admin deploy <full commit hash>`. The dashboard refuses while a job is running, then asks the manager, which starts one short-lived container that:

1. checks that the commit exists in the checkout,
2. backs up the running release into `before-deploy-<commit>.<random>` in the release folder, with `.env`, `compose.override.yaml`, `RELEASE` and a copy of the job database, and tags the current image `allmachine:before-deploy-<commit>`,
3. unpacks the commit into the release folder and writes `RELEASE`,
4. runs `docker compose build` and `docker compose up -d --wait` with the host's own Docker programs,
5. if the new containers do not become healthy, restores the files and the image and starts the previous release again.

Cloud desktops are not recreated. `allmachine admin deploy` without a commit shows the state, the step and the last lines of output. The dashboard restarts during a deployment, so the command that started it returns at once.

Understand what this grants before enabling it. The deployment container receives the Docker socket, so whoever can start a deployment decides what code runs as root on the Docker host. The commit hash pins the content, but the checkout lives on shared storage and the desktop chooses the commit. Enable it only on a host where a Development desktop is meant to have that reach, and keep the Development level for desktops only you can open. Keep independent host access for recovery: a release that starts but misbehaves is not rolled back automatically.

### Updating the server from the dashboard

Administrators see **Server updates** in the panel at the top of the home page. It shows the running version, checks the chosen channel for a newer published release, lists its notes and installs it. When a newer release is known, the button reads **Update to X.Y.Z**.

- **Channels:** *Stable* follows tested releases. *Edge* follows the newest development build, which gets features first and has had the least testing.
- **Host opt-in:** checking always works. Installing needs `SELF_UPDATE=1` in `.env` beside `compose.yaml`, followed by `docker compose up -d`. Without it the dialog explains this instead of installing.
- **What is installed:** a prebuilt image, named by digest in a manifest signed by the publisher. The manager's update container verifies the signature again with the keys in its own image, refuses anything that is not newer, backs up `.env`, `compose.override.yaml`, `compose.yaml`, `RELEASE` and the job database, pulls the image, takes the new `compose.yaml` from it and replaces the dashboard and manager. If they do not become healthy it puts the previous version back.
- **What is not touched:** cloud desktops keep running on their image until you choose **Apply image update** on each.
- **Customised installations:** one that sets `DESKTOP_PROFILE` or `APT_PACKAGES` builds its own image, so published images do not match it. The dialog says so; update such an installation from source.

Turning `SELF_UPDATE` on means an administrator of the dashboard, and whoever holds the publisher's signing key, can replace the software that has access to this host's Docker socket. See [Publishing a server release](release/README.md) for how releases are signed.

Commands inside the desktop: `allmachine admin level`, `status`, `desktops`, `desktop start|stop|restart|apply|update-apps NAME`, `get state|settings|changes`, `post ACTION JSON`, `log`, `web` and `deploy`.

When upgrading from 0.6.0 the dashboard converts previous app defaults and the Hermes preference into explicit choices. Running desktops keep their image and windows until you apply the update or recreate them. Rebuilding the system layer can take several minutes. Save your work and keep important files in the home or shared storage.

The default `DESKTOP_PROFILE=clean` builds an Ubuntu workspace without installing agents or creating vendor-specific agent configurations. To keep the earlier ChatGPT, Claude Desktop and Hermes setup, use `DESKTOP_PROFILE=bundled`. The latter downloads the first two vendor packages during build and prepares Hermes in the persistent desktop home. Switching profiles leaves user-installed software, desktop shortcuts and preferences in that home untouched.

To install system dependencies across the entire image, add space-separated Ubuntu package names through **Settings → Docker** or in `.env` and rebuild on the Docker host. For example, these settings build a clean C++ development desktop.

```dotenv
DESKTOP_PROFILE=clean
APT_PACKAGES=build-essential cmake ninja-build
```

Run `docker compose up -d --build` and use **Home → Cloud desktops → Apply update** after saving desktop work. This installs packages in the image so they survive container replacement. Package availability depends on the Ubuntu release. User-local apps can live in the persistent desktop home.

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

Docker mounts new exports. The dashboard process delegates creation to the isolated manager. Only that manager can access Docker. For authenticated SMB or custom NFS options use a host mount.

## GPU acceleration

In **Settings → Graphics** an administrator can enable GPU rendering for the server desktop and hardware video encoding for Selkies independently. The panel reports the OpenGL renderer and checks for H.264 support through VA-API. Connected Linux clients continue using their own graphics devices.

1. For an Intel or AMD GPU, check `ls -l /dev/dri/renderD*` on the Docker host. In a VM, pass the GPU through to the VM first and check that its driver has loaded.
2. Select **Attach a GPU in Docker**, enter the render node and download the mapping. Merge it into `compose.override.yaml` alongside your existing storage entries. For example, a single GPU may use this mapping.

```yaml
services:
  allmachine:
    devices:
      - /dev/dri/renderD128:/dev/dri/renderD128:rw
```

3. Save your work and run `docker compose up -d`. Docker grants access to the selected render node. Allmachine detects the render node’s group ID and adds it to the desktop session. Both options default to enabled with a mapped GPU. For a CPU-only deployment, omit the device mapping.
4. Use **Apply and restart** to change the settings. This recreates only the default desktop and closes its applications. Wait for jobs to finish first. The settings persist in the dashboard data volume. Keep the Compose restart policy so the container starts again automatically.

Hardware support varies by driver and codec. With a browser stream open, use `docker logs allmachine-desktop-main 2>&1 | grep -F '[X11] Encoder:' | tail -1` to check the encoder in use. A software fallback can still appear when the GPU cannot encode the requested format. To detach a GPU, remove its device mapping on the Docker host and recreate the container.

## Linux client and additional machines

### Install from Integrations

Open **Integrations** on the HTTPS dashboard. Both Linux clients support monitoring, worker commands, shared folders, a remote terminal and optional dashboard management. Choose **Linux desktop** for the graphical client with screen sharing or **Headless server** for the terminal interface. The headless client has no remote desktop server.

Select **Copy install command** and run the generated command under the intended unprivileged Linux account. You need curl, Python 3.11 or newer, and a trusted HTTPS connection to the primary dashboard address. The command carries a single-use download capability in an HTTP header. It expires in ten minutes or on dashboard sign-out. Do not share it. The installer checks the downloaded package before running it. Only use commands from a server you trust.

Admins can check **Register and start this machine during installation**, choose a new ID and display name, and choose the services and permissions. Review the settings on the target machine and type `yes` when requested. A second single-use enrollment code expires in twenty minutes. The machine key is issued to the client over HTTPS after enrollment. Sign in separately for account-specific features like shared folder access. An installed machine can start approved services without a browser login.

- **Automatic startup** uses an application menu entry in the graphical user's autostart directory or a systemd user unit on a headless server. A user service starts when the user's systemd manager starts. Without lingering, that manager stops when the account's last session ends, so a headless server goes offline when you log out and returns at your next login. With Automatic startup on, the headless client turns lingering on for its own account, so the service starts at boot and keeps running after logout. Turning Automatic startup off leaves lingering as it is, since other services may rely on it. `allmachine status` reports `stays_running_after_logout`; where login policy refuses the change it prints the administrator command.
- **Remote configuration** lets an admin change all supported service options, including those initially disabled. This includes startup, resource reporting, worker commands, time limits, terminal access and graphical desktop sharing. Terminal and command access can control files anywhere the Linux user has access. Choose this only for trusted administrators. Local dependencies and Linux display permission still apply.
- **Remote updates** separately allows an admin to request installation of a newer client from its configured server. The updater checks the release version, HTTPS origin and SHA-256 digest. The server must have client updates enabled. The Machines page refreshes its status automatically. Clients wait for active jobs, terminal sessions, viewers and temporary folder sessions. Starting with 0.6.5 the dashboard asks you to save open files before an update can interrupt mounted or published folders. A saved sign-in restores remembered folders when possible. A temporary sign-in may need to be repeated. On older graphical clients, use **Updates → Check for updates** locally if an open folder prevents a remote update.
- Account credentials, connection settings, enrollment keys and the two dashboard permissions stay under local control. Use **Preferences → Machine** or `allmachine config-menu` on the machine to change permissions. Without remote configuration, the service settings stay local.

Use **Home → Machines** to configure or request an update on machines that have granted the corresponding permission. Clients contact the dashboard periodically, so allow a few seconds. A paused or offline service picks up saved changes when running again. Revoke a lost registration by rotating or removing its key.

### Shared command line

Both client installers include the `allmachine` command in `~/.local/bin`. An upgraded graphical client installs the command at its next start. If a separate CLI already has that name, use `allmachine-gui` to control the graphical installation. The existing command stays untouched.

Use `allmachine --help` for the installed variant. On a desktop, `allmachine status` shows the GUI's registration and active services. `allmachine config-menu` uses that same registration and includes remote desktop. `allmachine login` can sign the running GUI in. Use `allmachine run --mount Projects` or `allmachine run --publish ~/Projects/Game` with the GUI running, or manage local parent approvals with `allmachine approve-root ~/Projects`. Desktop service commands start, stop or restart the GUI. `allmachine update` updates both the GUI and its command line. The GUI handles the worker and mounts, so there is no second registration or background worker. With the GUI stopped, a saved configuration applies on the next launch. The live control socket accepts only the same Linux user.

### Headless Linux servers

After installation, run `allmachine config-menu` over SSH. Use the arrow keys to navigate, Space to toggle options and Enter to edit the time limit. Press S to save or Escape to cancel. A running client reads saved changes. If your shell hasn't picked up the installation directory, use `~/.local/bin/allmachine`.

| Command | Purpose |
| --- | --- |
| `allmachine status` | Show the registration, local service preferences and last reported status without revealing the key. |
| `allmachine register` | Register interactively with a dashboard admin account. |
| `allmachine import worker-build.toml` | Import the machine ID, server and key from a private registration. Commands remain off. |
| `allmachine run` | Run in the foreground until Ctrl+C. |
| `allmachine service install` | Install and start the systemd user service. |
| `allmachine service status` | Check the service. Start, stop, restart and remove are also supported. |
| `allmachine login` | Sign in once for folder access. Add `--mount Projects` to remember a share by identity. The running service picks up the sign-in. |
| `allmachine logout` | Revoke this login and disconnect folders. The machine stays registered. |
| `allmachine folders` | List shared folders using the saved sign-in or a temporary login. |
| `allmachine approve-root ~/Projects` | Approve a local parent for remote sharing. Add `--desktop` to permit separate desktop grants under this parent. |
| `allmachine roots` | List approved parents and IDs. Remove one with `allmachine remove-root ID`. |
| `allmachine unmount Projects` | Forget a locally remembered mount. Remove dashboard requests in Machines. |
| `allmachine unpublish /srv/source` | Stop a locally remembered publication. Files stay in place. |
| `allmachine tools --mount --publish` | Set up tools for mounting shared folders and serving local ones. |
| `allmachine run --mount Projects` | Connect a named folder under `~/allmachine-mounts` and make its projects available to an enabled worker. Repeat the flag to connect several. |
| `allmachine run --publish /srv/source` | Share a specific local folder after local confirmation. Add `--once` to limit sharing to this session. Use `--publish-desktop` to also allow the shared desktop to edit it. |
| `allmachine update --check` | Check the configured server. Use `allmachine update` to install a newer version. |
| `allmachine forget` | Forget the local registration after stopping the client. |

Run one worker per machine ID. The configured installer starts a systemd user service where available. Leave that service running for `allmachine login` and dashboard management. On an upgrade from 0.6.3, the login command recognizes the original unmodified unit and updates it so the Linux FUSE helper can mount folders. Restart the user service once when prompted and idle. Worker commands and, by default, headless terminals still run with Linux no-new-privileges enabled. Custom service files stay untouched.

For foreground use, stop the service with `allmachine service stop`, then use `allmachine run` with folder options. The client remembers connections and confirmed publications for that account and registration when persistent sign-in is available. Use `--once` for temporary choices. Ctrl+C closes mounts and lets the active command finish. Restart your service with `allmachine service start` when done. Folder mounts need SSHFS, FUSE and a private Linux runtime directory. A user service starts when the user's service manager starts. Boot-time access without an interactive login depends on the system's user-service configuration.

### Manage folders from the dashboard

1. Enable **Remote configuration** locally. Sign in with an account that has folder access. On a headless machine use `allmachine login` and run `allmachine tools --mount` if needed. The worker and terminal can stay off.
2. As an administrator, open **Home → Machines → Folders** over HTTPS. **Connect folder** mounts a shared location on the selected machine. Choose **Refresh** to see its status after the next client poll. **Disconnect** removes a dashboard request. A connection made independently on the machine stays under local control.
3. To serve files from that machine, approve a dedicated parent under **Folders → Approved parents** or run `allmachine approve-root /srv/projects`. The dashboard receives the parent name and a random identifier. Enter an existing relative path such as `Games/Prototype`. Folder users can edit and delete files under the chosen subfolder. The parent itself cannot be selected. Paths through symbolic links, hidden directories or nested mounts are rejected. A replaced folder requires a new request.
4. To allow shared desktop edits, enable that permission on the parent locally and explicitly select it again in the dashboard when sharing. Server desktop mounts and account access must also be enabled. **Stop sharing** ends that publication. Removing the parent approval locally ends all managed publications under it at the next check.

Remote configuration also grants admins the power to enable a terminal and worker commands as the local Linux user. Parent approvals constrain the folder sharing controls. They cannot restrict what a shell running as that user can access. Enable remote configuration only for trusted administrators.

### Open a browser terminal

The headless client uses Linux no-new-privileges by default for worker commands and terminal shells. This prevents normal sudo elevation. A trusted machine owner can opt into the account's normal privilege policy for **the terminal only** in `allmachine config-menu` or with `allmachine terminal-sudo enable`. Check with `allmachine terminal-sudo status` and revert with `allmachine terminal-sudo disable`. Changing this setting can disconnect the terminal. If the CLI reports an older service unit was migrated, run `allmachine service restart` when idle. Custom systemd restrictions remain in effect.

This setting is local to the headless installation. The dashboard configuration API cannot change it. The client continues running as the same non-root Linux user. Existing sudo password requirements, passwordless rules and access to other privileged programs apply to everyone with that terminal. Use only a trusted HTTPS dashboard. Allmachine does not change sudoers. Anyone already allowed to run commands as this user can also modify the user's files and settings.

Choose **Remote terminal → Install terminal tools** and enable access on a registered graphical client, or use the headless configuration menu. The installer can set this up during enrollment. Select a machine on the HTTPS dashboard and choose **Open terminal**. The server allows only admins by default. Change that under **Settings → General → Open client terminals**.

The client uses Terminado on a private socket pair. The browser uses a locally served xterm.js client. No SSH listener or incoming terminal port is required. Each approved session runs as the non-root Linux user and has access to that account's files and programs. Terminal access is independent of the worker and remote desktop. Closing a session closes its terminal. The shell can retain its own history. Allmachine does not store the terminal stream. Only one browser can use the terminal at a time.

### Graphical client and sign-in

For a file-based install, download the graphical client ZIP from **Integrations** and run `sh install.sh` in the extracted Allmachine directory as your usual Linux user. Each computer needs a desktop session with a private runtime directory, access to `/dev/fuse` and Python 3.11+. The installer checks the system for Python, Qt, Open Folder support, findmnt, FUSE 3, SSHFS and WebSockets. It uses distribution packages and user-private Python environments as needed. Package setup requires access to the relevant repositories. On distributions without APT, DNF, Pacman, Zypper or APK, the app lists missing system tools. On managed systems Linux may require an administrator to approve installations or enable FUSE.

In **Preferences → Connection**, use your HTTPS domain for access at home and away. The client obtains the LAN certificate automatically when direct LAN access is available. If signing in directly by private IP with a self-signed certificate, get the verified file from **Settings → This browser → Download LAN certificate** on your trusted dashboard. The LAN certificate picker appears only for private IPv4 addresses. Browser-only mode skips folder mounts.

Under **Login**, select **Keep me signed in after updates and restarts** and sign in once. Both clients use a user-private sign-in file scoped to the HTTPS server and account. The server stores a hash. The client restores folder access without saving a password. A restored session cannot manage the dashboard, register machines or open browser terminals. For a new registration, sign out and sign in directly. **Remember password in the Linux keyring** remains an independent option using Secret Service and `secret-tool`. **Forget password** removes the keyring entry.

Under **Settings → General**, set the offline limit from 1 to 365 days. The default is 30 days. Connected clients renew every 15 minutes. Disabling renewal revokes saved sign-ins. Browser sessions retain their own timeout. Use **Settings → My account → Saved client sign-ins** to revoke a single sign-in. Admins can revoke other accounts' saved sign-ins. Password resets and account changes also end existing sign-ins. Once revoked or expired, sign in again on the machine. Save open files before disconnecting. Machine registration and worker permissions are independent.

### Connect storage

1. Configure each NAS or Docker-host location under **Settings → Storage**. Keep the NAS on the server network. The dashboard service account and the desktop both need read and write permissions on the project data.
2. **Settings → General → Mount folders through Allmachine** defaults to admins. You can enable operators or disable mounting. The account must also have client access. The permission grants read and write access to all configured storage locations, subject to server filesystem permissions. Only enable it for people you trust with those files. Removing a location or revoking access disconnects affected sessions.
3. On each Linux machine choose **Folders → Connect folder** for each desired location. Setup offers to install any missing tools. To retry, open **Folders → Check connection tools**. Newly connected folders are remembered per account, server and location. **Forget** closes the connection and clears that choice. Your own local folders remain private unless you choose to share them.
4. Save changes directly in the mounted folder. Keep the client running. The app reconnects remembered locations after sign-in and retries a lost connection while the session is valid. Close files before signing out, updating or quitting. After a network interruption, reopen affected files and verify unsaved changes. An interrupted write may have failed. There is no offline copy. Symlinks and special files inside shared storage are excluded. For symlink-heavy builds, use the server desktop.

By default, each connected server location has a shortcut under `~/allmachine-mounts/` on that computer. For example, open `~/allmachine-mounts/Projects` in your file manager to work directly on a location called **Projects**. This works for manual connections, remembered locations and agent requests. If a name is taken, the client uses a numbered name such as `Projects (2)`. Disconnecting removes the client’s shortcut and leaves the files on the server.

In the graphical client, open **Preferences → Folder shortcuts**. Browse to an existing parent location, enter a folder name and choose **Save preferences**. For example, choosing `~/Documents` and `Work` puts the Projects shortcut at `~/Documents/Work/Projects`. Use a personal folder that other users cannot write to. Saving moves active shortcuts without interrupting mounts. The old directory and unrelated files stay in place. Choose **Restore default** and save to return to `~/allmachine-mounts`.

### Share from a Linux PC

Use **Machines** to register the source PC, then choose **Folders → Add local folder** and select a dedicated project parent directory. Choose **Share folder** and approve any missing tools. To share an existing entry, select it under **Folders** and choose **Share folder**. **Keep private** adds a local bookmark only. You can use these features with the worker and remote desktop turned off.

- Another signed-in client with folder permission can select the machine and folder under **Folders** and use **Connect folder**. Everyone with this permission can read, change and delete the contents, including hidden files. Share only directories intended for collaborators. Symlinks, hard-linked files, nested mounts and special files are excluded from machine shares.
- The dashboard shows immediate project directories and their storage source. For example, a project under a shared `Games` folder on `laptop` shows **laptop · Games**. Files live on that PC. Keep it online and the client signed in. Signing out disconnects viewers and mounts. Sharing resumes on the same account, server and registered PC after signing in.
- Close open files before selecting **Stop sharing**. To change the desktop choice, stop sharing and share again. Other PCs must connect to the newly shared folder again. A moved or replaced directory requires a new selection.

### Mount on the shared agent desktop

Linux clients can share through the standard container. For optional mounts **on the server desktop**, enable the extra Compose settings on a Linux host with `/dev/fuse`. Use a local directory on a shared Linux mount. Check with `findmnt -T . -o PROPAGATION`. Docker Desktop and hosts with private mount propagation cannot provide live desktop mounts using this setup. Run the following in the repository, including `-f compose.override.yaml` before the folders file if you already use an override. Keep the same files on subsequent Compose commands.

```sh
docker compose -f compose.yaml -f deploy/compose.folders.yaml up -d --build
```

You can instead merge the entries in [compose.folders.yaml](compose.folders.yaml) into your own `compose.override.yaml`. Keep your existing devices, security options and environment entries. On the server service only, the extra settings expose `/dev/fuse`, grant `SYS_ADMIN` and disable its AppArmor profile. The desktop containers retain Docker's default AppArmor profile and Chromium seccomp policy. The dedicated `.allmachine-mounts` directory under the Compose project carries mounts from the server with `rshared` propagation to workspace desktops with `rslave` propagation. Keep it root-owned and dedicated to Allmachine. Live mounts may be visible on the host. Exclude it from backups and source control. This broadens the container's privileges. Enable this only on a trusted host. A dedicated helper handles mounting. The dashboard, SSHFS and desktop run as non-root users. No host service is required.

The source account needs folder and desktop access. When choosing **Share folder**, separately check **Also mount on the shared agent desktop**. Everyone on the desktop can then read, change and delete files, even without client folder permission. Locate the share under `~/Machine folders/<folder> · <machine>`. The server desktop can use these projects for agent work while the source client is connected. Keep this option off for client-only sharing.

### How the connection works

The same transport handles local, machine, NFS and SMB storage. Source PCs open outbound WebSockets to the server at `/api/share` and `/api/folder-stream`. No incoming port is needed on client machines. The Linux client runs [SSHFS in passive mode](https://man7.org/linux/man-pages/man1/sshfs.1.html) in the user session. Allmachine serves SFTP inside a secure WebSocket at `/api/share` on the existing dashboard hostname. The server grants a short-lived, single-use ticket for one configured folder and destination. The file service runs without root privileges. Clients need no SSH account, NFS client, matching NAS group or VPN.

Automatic mode verifies the advertised LAN TLS certificate and prefers the direct server for new connections. If that path is unavailable, the client uses its sign-in address. An active connection stays on its current route until it disconnects. The account session and ticket requests use the sign-in address. A private-only address requires LAN access.

Allow WebSocket upgrades and long connections through your HTTPS reverse proxy. The tunnel uses TLS to the HTTPS endpoint. Any proxy terminating TLS can see the file stream. Keep the upstream private, use trusted infrastructure and keep NFS, SMB and SSH off the public internet. The app sends keepalives because [proxies may close idle or long-running connections](https://developers.cloudflare.com/network/websockets/). File-heavy work is usually faster on the agent desktop over a slow connection.

### Run a worker

1. On the powerful machine, sign in with an administrator account. Use **Machines → Register** to create a unique ID and display name. **Rotate key** on its card under **Home → Machines** issues a new private worker file, and **Import file** in the client reads its identity and key only. Keep the primary server URL consistent across both devices.
2. The machine shows as online as soon as its registered client is running, signed in or not, except in browser-only mode. Nothing needs enabling for that; **Preferences → Client → Report system details** controls whether usage figures are sent.
3. To let agents run commands, check **Allow agent commands** and review the warning. People and programs on the server desktop can run arbitrary commands as this Linux user while the worker is enabled. A project sets the working directory. Commands can access files outside the project. Changing this permission, the command timeout or monitoring settings automatically restarts a running worker after the current command finishes. Remote desktop stays independent.
4. **Command time limit** defaults to 1,800 seconds. Set it to **0** for **No limit**. This applies to new commands. Cancel an existing job from the HTTPS dashboard if needed.
5. On supported desktops, right-click the system tray icon to enable or disable the worker and remote desktop independently. The menu also lets you change command access while the worker is running. Closing the window keeps the app active by default. Choose **Quit** to stop it. On desktops without a tray, minimize the window instead.

When an action needs the worker or remote desktop to stop, the client pauses only the affected services before asking you to confirm. For example, forgetting a folder pauses the worker, and changing the shared display pauses remote desktop. Updates, quitting, signing out and forgetting a registration pause both. **If you are using this PC remotely, the viewer disconnects before the prompt appears on the PC.** Canceling resumes the previously active services. You can also cancel while waiting for a long command to finish. The worker waits for the command to finish either way. After a successful update, sign back in to resume saved services.

The worker key lives in a user-private `~/.config/allmachine/machine.json`. Forgetting the registration removes that computer's local copy. Revoke or rotate it under **Home → Machines**. The worker and remote desktop enable choices are stored with the machine key. The client stores other preferences and mount choices in `preferences.json`. Keep secrets out of command arguments and output. Existing workers can still use [worker.example.toml](worker.example.toml) with `python3 run-worker.py /path/to/worker.toml`, or adapt the [user service](allmachine-worker.service) for a checkout. Run one worker per ID.

### Cancel a job

In the HTTPS dashboard, **Active jobs** shows queued and running jobs across projects and machines, even when they fall outside the recent history limit. Select **Cancel job**, check the job number and machine, then confirm. The button requires both desktop and agent command permissions. Viewers cannot cancel jobs.

A queued job is removed before it can start. For a running job the server saves the request and waits for the assigned worker to check in. **Cancel pending** indicates the worker is offline. The client signals the command’s process group to stop, then forces it to exit if it still runs after five seconds. Detached processes may keep running. Files already changed are not rolled back. The job output remains available in **Recent jobs** for the selected project or machine. The agent API reports canceled jobs as interrupted.

### Any agent on the server desktop

Read **Guide for any agent** in the client or run `allmachine guide`. The same [SKILL.md](container/allmachine/SKILL.md) is in the desktop user's `~/.agents/skills/allmachine` directory. The bundled profile also installs the guide in the Claude Code and Hermes skill directories. Existing user-authored skills are preserved. Other tools can load the Markdown directly. For a tool without automatic discovery, tell it to run `allmachine guide` and `allmachine context` first.

```sh
allmachine context
allmachine list
allmachine run desktop --project "My Game" -- cmake --build build
allmachine run desktop --project "My Game" --wait 0 -- ctest --test-dir build
allmachine status 42
```

Use real machine IDs, project names and returned job numbers. The local tool contacts the running dashboard over a Unix socket restricted to the shared desktop account. Context is a live snapshot of settings, storage, project mappings, machines, reported resources and recent job metadata. It excludes accounts, credentials, command arguments and logs. **Settings → General** controls context access and command submission separately. For commands, every role allowed to open the server desktop must also have **Agent command access**.

Select an available worker in the dashboard and click **Use with agent desktop** to set the shared desktop's preferred test machine and open it. Opening the agent desktop from a work-enabled client also sets this hint. The preference is shared by the desktop and lasts for that worker session. Give the agent a specific machine name to override it.

When a signed-in client enables work, it advertises which server storage locations it can mount. The agent can pass a new project to `--project` without manual mounting. The client checks folder access, opens the share if necessary and runs the command in the actual project directory. Use **Folders → Connect folder** to keep a connection across sign-ins. Otherwise a work-triggered mount lasts until sign-out or disconnection. Project changes go straight to shared storage.

Run interactive previews with `--wait 0` and use `allmachine stop ID` to stop the preview before testing on another machine. Wait for the stopped job to end. Capture game-specific screenshots and profiles into the project from the game or test runner so the agent can inspect them. The viewer’s **Save screenshot** button saves a PNG of the entire shared display to the browser’s download location.

A command with no project runs in the client's home. Executables and arguments are sent directly without implicit shell expansion. The runner is noninteractive. Unclaimed commands expire after 30 seconds or a worker session change. The tool normally waits 60 seconds, then returns the job ID if still active. Use `status` for the outcome, exit code and output tail. Only the executable name is recorded in job history. Output is visible to operators and admins. Avoid secrets in commands and output.

### Open a client desktop

Open **Remote desktop → Run checks** to see whether TigerVNC and WebSockets are installed and whether the server allows remote desktop. **Install VNC tools** asks before installation and leaves access disabled. You can install the tools before signing in. The activity log shows recent connection events and errors for this client session.

**Pop!_OS COSMIC** users upgrading from 0.5.5 or earlier should stop the worker and sharing, save and close mounted files, then use **Updates → Check for updates** and install the client update. Choose **Install VNC tools** again even if TigerVNC was already installed. Select a single display when COSMIC prompts. The client uses a separate per-user copy and leaves the previous helper and system packages intact.

On the first connection, select one display and choose **Always allow** to remember it. Choose **Allow once** to be asked again next time. TigerVNC keeps this choice on the client for this registration. The desktop portal may ask again if the chosen display changes or permission is revoked. To choose another display, choose **Forget display**. The client pauses sharing before asking for confirmation and resumes it if it was active. Forgetting the machine registration also clears its saved display choice. A remembered choice never starts sharing automatically.

The Docker build compiles a modified [TigerVNC 1.16.2](https://github.com/TigerVNC/tigervnc/tree/v1.16.2) for the image architecture. The patch enables RGBA and BGRA negotiation, refreshes the whole frame when PipeWire omits header or damage metadata and keeps the portal response available while TigerVNC reads the user’s display choice. The client gets this optional archive from the original HTTPS update server, checks the architecture, version and SHA-256 digest and runs the helper's version check. The server must have client updates enabled. The archive includes the license, upstream source, changes and build script. Find it alongside the helper under `~/.local/share/allmachine/tools/1.16.2-cosmic2/`. The helper requires compatible Linux runtime libraries.

**Other Wayland desktops** on Pop!_OS and Ubuntu also need a Wayland server. For these sessions on supported Ubuntu-based distributions the client downloads the [TigerVNC 1.16.2 Ubuntu package](https://sourceforge.net/projects/tigervnc/files/stable/1.16.2/), verifies its SHA-256 digest and checks the executable before installing only `~/.local/share/allmachine/tools/w0vncserver`. This works alongside existing X11 packages. The client supports the Ubuntu 24.04 build on amd64 and arm64 for newer releases, and the 22.04 build on amd64. Other distributions use their own package manager. If the desktop does not offer remote input and screen capture, update the desktop and portal packages or use a supported session.

On the registered computer, turn on **Remote desktop → Enable remote desktop** and confirm access. This choice is saved for this registration and dashboard account. Access stops on sign-out or quit and resumes on your next sign-in with that account. The sidebar shows whether the service is running. X11 requires x0vncserver and Wayland requires w0vncserver with a compatible compositor or RemoteDesktop portal. Some releases lack Wayland packages. Grant any desktop permission prompt locally. The existing session must remain open. The worker can stay off.

In the HTTPS dashboard, select the machine and choose **Open remote desktop**. Only one viewer connects at a time. Use **View only**, **Full screen** or **Disconnect** in the viewer. Uncheck **Enable remote desktop** or choose **Disable remote desktop** in the tray to remove access and prevent it from resuming. **Settings → General → Open client desktops** grants access to admins by default. All connections go through the Allmachine HTTPS endpoint. The Linux client runs [TigerVNC](https://github.com/TigerVNC/tigervnc) over a private Unix socket with TCP disabled and opens an outbound secure WebSocket. The browser uses [noVNC](https://github.com/novnc/noVNC) from the image. No VNC port or additional proxy configuration is needed when the existing proxy handles WebSockets. The server and TLS-terminating proxies are trusted with screen and input data.

### Client updates

**Updates → Check for updates** contacts the original configured HTTPS update source. Checks remain available while working, including when already up to date. Choose **Install** to update. From 0.6.2 onward the client pauses the worker and remote desktop before the confirmation prompt. Earlier versions still need to be stopped manually once. Save and close open files before confirming. Shared folders disconnect on restart. The installer checks the version, SHA-256 digest and expected package file list and preserves local settings. Only update from a trusted server. Administrators can disable the code-only feed under **Settings → General**. Existing clients can upgrade in place. Older direct NFS approvals are unused. Select **Connect folder** once for each location. Version 0.5.7 retires named tasks. Old definitions are ignored. Job history and existing role restrictions on agent commands are preserved. Existing system mounts are left alone. If the Qt interface is unavailable following an upgrade, install PySide6 or run the latest ZIP installer once.

By default the dashboard shows the latest 25 jobs with up to 8 KiB of output per job. Keep secrets out of command output. A worker goes offline after about 20 seconds without a heartbeat. Check the original machine for running processes after a disconnect. An idle worker marks its previous unfinished job interrupted.

## Updates and recovery

Back up `agent-home`, `dashboard-data` and `projects` while the service is stopped, plus any host folders or NAS datasets. Protect the desktop profile like an account credential. Keep private copies of `.env`, the Compose override and worker settings. Use `docker compose up -d --build` after updating the checkout. The dashboard can be upgraded independently. Apply image updates to each desktop after saving work. Avoid deleting volumes during upgrades. Run one dashboard instance per database.

When upgrading from the earlier split-container prototype, keep the same Compose project name to reuse the agent home. Retire the old services without removing volumes. Copy the stopped queue database to `/var/lib/allmachine/jobs.sqlite` with owner `19001:19001` before first startup. Replace old per-service configuration with the new environment settings and volumes. The new administrator is created with the setup token. The old dashboard key and Selkies password are retired.
