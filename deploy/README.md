# Deployment guide

Allmachine is installed as one container. That container is the manager: it creates the dashboard and every cloud desktop from the same image and keeps them running. This guide covers what it starts, how to configure it, where the data lives, and how to update and recover.

- [What Allmachine starts](#what-allmachine-starts)
- [Install](#install)
- [Settings](#settings)
- [The data folder](#the-data-folder)
- [Managed desktops](#managed-desktops)
- [Desktop applications and Ubuntu packages](#desktop-applications-and-ubuntu-packages)
- [Set up the web address](#set-up-the-web-address)
- [Choose where projects live](#choose-where-projects-live)
- [GPU acceleration](#gpu-acceleration)
- [Linux client and additional machines](#linux-client-and-additional-machines)
- [Updates and recovery](#updates-and-recovery)
- [The older two-service layout](#the-older-two-service-layout)

## What Allmachine starts

Know what will run on your host before you start it. Every container below is created from the one Allmachine image and is named after the container you started (`allmachine` unless you renamed it). Those the manager creates carry the label `lt.allmachine.project`; the manager itself is the Compose service, listed by `docker compose ps`.

| Container | Started by | Purpose | Network | Docker socket | Stays after it finishes |
| --- | --- | --- | --- | --- | --- |
| `allmachine` | You, with Compose | The manager. Creates, replaces and supervises the others. Accepts a short, fixed list of requests from the dashboard over a private socket in `/config`. | None | Yes | Runs always |
| `allmachine-dashboard` | The manager | The web dashboard, its API and the relay to each desktop's stream. Runs as an unprivileged account. | Your ports, and your proxy's network if set | No | Runs always |
| `allmachine-desktop-<id>` | The manager, when a cloud desktop is created | One Linux desktop streamed to the browser. `main` is the first one. Each has its own home volume. | Outbound only; its stream is reached through a private socket | No | Runs until stopped or deleted |
| `allmachine-nfs-probe-<name>` | The manager, when an NFS share is tried | Mounts the share read-only for a moment to learn whether it is reachable, so the dashboard never waits on a dead NAS. | None | No | No, removed at once |
| `allmachine-app-<id>` | The manager, when an administrator starts a cloud app | One small web app that an agent published. Read-only filesystem, half a CPU core and 512 MB at most. | None; it is reached through a private socket | No | Runs until stopped or deleted |
| `allmachine-deploy` | The manager, when an administrator installs a server update (`SELF_UPDATE=1`) or a Development cloud desktop asks for a redeploy or publishes the desktops' command of a commit (`SELF_DEPLOY_SOURCE`); for the last it has neither the Docker socket nor a network | Downloads the signed release, or builds the image from a commit of your checkout, and restarts the manager with it. | Outbound | Yes | Yes, stopped, so its log can be read; the next one replaces it |

Volumes it creates: `allmachine_agent-home` for the first cloud desktop's home, `allmachine_home-<id>` for each further one, `allmachine_nfs-<name>` for each attached NFS share, and for each cloud app `allmachine_app-<id>-data` with what it saves and `allmachine_app-<id>-v<number>` with the code of a version. Everything else lives in the data folder.

`docker compose ps` lists only the manager, because the manager creates the rest itself. To see everything:

```sh
docker ps -a --filter label=lt.allmachine.project=allmachine
docker volume ls --filter label=lt.allmachine.project=allmachine
```

What each part can reach:

- **The manager** can do anything Docker can, which on most hosts means anything at all. That is why it has no network, a read-only filesystem and no capabilities beyond changing ownership and overriding file permissions (`CHOWN`, `DAC_OVERRIDE`), and why it accepts only named operations: it never receives a command, a host path or an image name from the dashboard.
- **The dashboard** is the only part that listens on the network. It cannot reach Docker. It asks the manager for specific things: create this desktop with these validated options, attach this NFS share.
- **A cloud desktop** can reach the internet, its own home, and, if it was given workspace access, the project storage and the tool for running work on registered machines. It cannot reach Docker, the dashboard's data or other desktops' homes.

## Install

Use a Linux x86-64 host with Docker Engine API 1.47 or newer and the Compose plugin. Make a folder, save the example below as `compose.yaml`, remove the optional lines you do not need, and start it. The full example is [compose.yaml](../compose.yaml) in the repository; it leaves out the settings for redeploying from a Development desktop.

```yaml
---
services:
  allmachine:
    image: ghcr.io/pivion/allmachine:latest
    container_name: allmachine
    environment:
      - PUBLIC_URL=https://allmachine.example.com #optional
      - LAN_IP=192.168.1.20 #optional
      - PGID=1000 #optional
    volumes:
      - /path/to/data:/config
      - /var/run/docker.sock:/var/run/docker.sock
    network_mode: none
    read_only: true
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE]
    security_opt:
      - no-new-privileges:true
    restart: unless-stopped
```

```sh
docker compose up -d
docker logs allmachine-dashboard 2>&1 | grep 'Allmachine setup token' | tail -1
```

The first start pulls the image, which is several gigabytes because it contains a full desktop. Open the dashboard, enter the one-time token and create the administrator. The token changes if the dashboard restarts before setup, and stops working once the first administrator exists. Limit who can read the container logs, and keep a second trusted administrator for recovery.

To build the image yourself instead of downloading it, run this in a checkout of the repository: `docker build -t ghcr.io/pivion/allmachine:latest .`

If the dashboard does not appear, `docker logs allmachine` says why. A setting the manager cannot accept, such as a malformed address, is reported there and the dashboard is not started until it is fixed.

## Settings

All settings are environment variables on the one container. Changing one and running `docker compose up -d` makes the manager replace the dashboard with the new settings within a few seconds. Cloud desktops keep running.

| Variable | Default | What it does |
| --- | --- | --- |
| `PUBLIC_URL` | `http://127.0.0.1:8790` | The address people open. An `http` or `https` address without a path. |
| `DESKTOP_URL` | off | The address cloud desktops are opened from through your proxy: `https`, no path, different from `PUBLIC_URL` in host or port. One `*` in the first part of the name, such as `https://allmachine-desktop-*.example.com`, gives each desktop its own. |
| `APP_URL` | off | The addresses cloud apps are opened from: `https`, with one `*` in the first part of the name, such as `https://allmachine-app-*.example.com`. |
| `LAN_IP` | off | A private IPv4 address of the host. Turns on the direct HTTPS listener for your network. |
| `PGID` | `1000` | Numeric group that owns your project folders. The dashboard and the desktops are given this group. |
| `TZ` | UTC | Time zone name, such as `Europe/Vilnius`, for the dashboard and for cloud desktops. A desktop gets it when it is created, recreated or given an image update. |
| `HTTP_PORT` | `8790` | Host port for plain HTTP. |
| `HTTPS_PORT` | `8791` | Host port for the direct HTTPS listener. |
| `DESKTOP_PORT` | `8792` | Host port cloud desktops are opened from over direct HTTPS. |
| `BIND_ADDRESS` | `127.0.0.1` | Host address the HTTP port listens on. With `LAN_IP` set, HTTP listens on both. |
| `GPU_DEVICES` | none | Render devices cloud desktops may be given, separated by spaces. |
| `PROXY_NETWORK` | none | Name of an existing Docker network. The dashboard joins it under the manager container's name, `allmachine` unless you renamed it. |
| `ALLOW_NFS_MOUNTS` | off | `1` allows administrators to attach NFS shares from the dashboard. |
| `SELF_UPDATE` | off | `1` allows administrators to install published, signed server releases from the dashboard. |
| `SELF_DEPLOY_SOURCE` | off | Source checkout that a Development cloud desktop may redeploy from, as a path the dashboard sees. Read [Redeploying from a Development desktop](#redeploying-from-a-development-desktop) first. |
| `SELF_DEPLOY_DOCKER`, `SELF_DEPLOY_PLUGINS` | `/usr/bin/docker`, `/usr/libexec/docker/cli-plugins` | Where the host keeps Docker and its Compose plugin, for `SELF_UPDATE` and `SELF_DEPLOY_SOURCE`. |
| `MACHINE_FOLDERS` | off | `1` allows folders from registered PCs to be mounted into cloud desktops. Grants the dashboard mount privileges. |
| `DEV_ACCOUNT` | off | Development builds and testing only: `name:password` for a preset administrator. See below. |

`DEV_ACCOUNT` exists so a development build or an automated test can bring an installation up with nobody at a browser. With it set, a data folder that has no accounts yet gets one administrator with that name and password (at least 12 characters) and no setup token is printed. It never changes or replaces an existing account, so removing the line later does not remove the account. The password is readable by anyone who can read the compose file or inspect the container, the dashboard's server panel shows a warning to administrators while it is set, and both containers print one at every start. Do not set it on an installation that holds anything you care about.

The five lines from `network_mode` to `security_opt` restrict the manager. Allmachine works without them, with Docker's defaults, but the container holding the Docker socket would then have network access and a writable filesystem. The manager checks its own restrictions at every start and administrators see a warning in the dashboard's server panel for each one that is missing.

## The data folder

Map one host folder to `/config`. It must be a folder on a local disk: it holds sockets, which network filesystems do not support, and the account database.

| Inside `/config` | Content |
| --- | --- |
| `data/` | Accounts, settings, job history, files on their way with a command (for an hour at most), notes, graphics settings, Proxmox connections with their token secrets, the Gotify address and token, the Home Assistant address and token with earlier versions of changed automations, the TrueNAS address and key, and the LAN certificate with its private key |
| `projects/` | Projects kept on the server, if you choose "Server folder" as a location |
| `workspace/` | Links and the socket that workspace cloud desktops use |
| `run/` | Private sockets between the manager, the dashboard, each desktop and each cloud app, and the deployment history |
| `machine-folders/` | Only with `MACHINE_FOLDERS=1`: where folders from registered PCs are mounted |
| `backups/` | Only after a server update from the dashboard or a redeploy from a Development desktop: the compose files and a copy of the database from before each one |

Back up `/config`, the desktop home volumes and the data volumes of cloud apps (`allmachine_app-<id>-data`) while Allmachine is stopped. Treat a desktop home like a set of credentials: it holds the sign-ins of every app used in that desktop.

## Managed desktops

Docker control is powerful enough to modify the host. Review the image and run Allmachine only on infrastructure you trust. The manager creates containers from its own image with fixed startup commands, and only uses the storage and GPU devices that the host's settings name. The dashboard and the desktops have no Docker access.

1. In **Home → Cloud desktops**, select **New cloud desktop**. Use HTTPS or the default localhost installation. Choose a unique name and who can open the desktop. Administrators can manage up to 12 desktops per installation. **Settings → General → Shared cloud desktop → Who may open it** also applies, to every desktop. Each session has a persistent home. People opening the same desktop share all windows and signed-in accounts.
2. Select CPU and memory limits. Zero uses available host resources. Rendering and encoding are independent. Additional desktops start with software graphics. Hermes is chosen like any other app under **Choose apps**. Its dependencies and caches can consume several GiB.
3. Enable workspace access only for trusted desktops. This grants access to the entire mapped storage roots, opted-in machine folders, and the same agent broker and work-enabled machines. Which machine a desktop sends agent commands to is chosen separately per desktop. Leave it off for an independent home. On the default desktop, workspace access follows the existing global sharing model.
4. Choose **Open desktop** on its card. The default path is `/desktop/`. Additional paths use `/desktop-<id>/`. Route the whole origin through the proxy. The **⋯** menu on its card can start, stop, restart and edit it. The name, who can open it, the control level and a CPU or memory limit above 0 change at once. Setting a limit back to 0, or changing applications, the graphics device or workspace access, recreates the desktop, so save open work first.
5. The manager starts desktops with the Docker restart policy `unless-stopped`. They keep running while the dashboard is replaced and they are outside the Compose service list. Stop each desktop before taking the whole installation offline. `docker ps -a --filter label=lt.allmachine.project=allmachine` lists them.

### Delete and restore desktops

**Delete** stops and removes the selected desktop container. It closes the applications and discards its disposable layer. The home is retained unless you explicitly select permanent deletion and type the current desktop name. Shared NAS, server project and PC folders remain intact. A desktop with workspace access is not deleted while a job is queued or running. If you delete the default desktop, it stays deleted. The client can open the first remaining desktop your account can access.

**Saved homes** lists retained volumes and allows **Restore** or **Delete home**. Saved homes contain credentials and still occupy disk space. Restoring uses the previous desktop settings, including who can open the session, and the current installation image. Check those sharing settings before restoring a desktop used by others. Its Allmachine control level and what it was allowed on Proxmox, Gotify, Home Assistant, TrueNAS and with cloud apps are not restored. Permanent deletion removes only the verified home volume and cannot be undone. Back up any files you need first.

### Upgrade from 0.5.x

This applies to the older two-service layout. Keep the same Compose project name. The manager adopts the existing `<project>_agent-home` volume for the default desktop. The dashboard keeps its accounts, queue, storage and saved graphics settings. Remove any extra home mount on the dashboard. Review overrides for the new folder propagation settings below. Make a recovery copy before upgrading. Keep `dashboard-data`, `projects`, the default home and additional `<project>_home-<id>` volumes. Do not remove volumes during updates. After an image upgrade, use **Apply image update** for each desktop when ready. Changes inside the old container outside its persistent home or mapped storage are discarded on recreation.

## Desktop applications and Ubuntu packages

Open **Home → Cloud desktops → App catalog** to browse the available apps. **Add application** takes a display name and one exact package name from the Ubuntu index bundled with the server, for example `micro`. Entries are available to all administrators and persist in the dashboard data volume. Package names are validated. The form does not accept commands, third-party repositories or URLs.

Firefox is part of the image. Google Chrome may not be passed on with it: a desktop where you choose it downloads it from Google when it is created or recreated.

Select **New cloud desktop → Choose apps** or **Recreate** on an existing desktop. Search by name, package or category. **Defaults** restores the starting selection for this image. **Clear** keeps the core system, required dependencies and packages built into the image outside the managed application set. Each desktop supports up to 64 optional choices. Packages required by the image are marked as included. User-installed programs in the home can persist separately. **Installed applications** in the desktop client lists applications registered with Linux. Command-line tools run from a terminal.

The manager applies the selection in the new desktop container. It removes deselected optional desktop packages and uses Ubuntu or the configured vendor source for missing packages. Internet access is required for downloads. A saved marker avoids reinstalling packages on an ordinary restart. If a replacement fails during system package setup, the manager attempts to recover the previous container. If a first install fails, the desktop stays listed so you can change the choices with **Recreate** or remove it. Hermes is prepared separately as the desktop user after startup. Deselecting it stops automatic preparation and removes managed shortcuts while retaining user files.

**Update apps** is an on-demand action for one desktop. Save open work before confirming. On a desktop with workspace access it is refused while a job is queued or running. The manager recreates the selected desktop from the installed image and starts it using the same home and catalog choices. Even selected packages already present in the image are checked against the configured repositories. Codex uses the vendor's current Debian package. An existing Hermes installation runs its own updater and desktop build as the desktop user. The dashboard records the last successful check. Ordinary restarts reuse the installed packages.

The replacement discards manual changes outside the home and mounted storage. A failed replacement can restore the old container, but changes that Hermes has already made in the persistent home remain. Keep a backup. This action does not update the host, unrelated packages or tools installed manually in the home. **Apply image update** uses the server image and can reset applications to the versions in that image. Choose **Update apps** to apply that image and refresh selected apps together.

Every installation runs the same image: a clean Ubuntu desktop with no agents in it. Codex in ChatGPT, Claude Desktop, Hermes Desktop and the other catalog apps are chosen per cloud desktop and installed when that desktop is created or recreated, each from the source the catalog trusts for it. Shortcuts and agent guide files in a desktop's home follow that desktop's own choices. Build tools and other system packages are added the same way: from the catalog, or from the Software app inside a desktop where an administrator allowed it.

When upgrading from 0.6.0 the dashboard converts previous app defaults and the Hermes preference into explicit choices. Running desktops keep their image and windows until you apply the update or recreate them. Rebuilding the system layer can take several minutes. Save your work and keep important files in the home or shared storage.

### Software app inside a desktop

**Edit → Allow installing Ubuntu packages from inside this desktop** adds a **Software** app to that desktop. It is off by default and changing it recreates the desktop. With it on, anyone who can open the desktop can install, remove and update software without recreating it. There is one list of apps per desktop, and the dashboard mirrors it:

- The Software app installs and removes both catalog apps (Blender, Chrome, VS Code and so on, each from the source the catalog trusts for it) and any other package from Ubuntu's repositories. Whatever is installed or removed there appears on the desktop's card and in **Recreate → Choose apps** within a few seconds, with no recreation. Packages that are not in the catalog are listed under **Installed from the desktop**.
- Choosing apps on the dashboard still works and recreates the desktop. The dashboard can keep or drop a package that was added inside a desktop but cannot add one that is not in the catalog.
- A small helper runs beside the desktop session as root and accepts four operations on exact package names: install, remove, update and refresh the package list. It takes no commands, versions, URLs or repositories. A name that is not a catalog app must be an installable Ubuntu package; packages that need snap are refused. Hermes is set up at creation and stays under **Recreate**.
- That keeps the Software app simple and predictable; it is not a wall between the desktop user and root. In the desktop image most system files belong to the desktop user, so anything running in a desktop can run code as root inside that desktop's container. The container is the boundary: it has no Docker socket, no added privileges and only the folders the desktop was given.
- The lists are stored with the desktop (up to 64 catalog apps and 200 other packages). **Recreate**, **Update apps** and image updates reinstall them. A package Ubuntu no longer carries is skipped instead of failing the desktop. Removing a package leaves its dependencies until the next recreation.
- Turning the switch off keeps what is installed and stops the dashboard following the desktop.
- The same actions are available in a terminal: `allmachine software search|install|remove|update|list|refresh`.

Treat the switch as granting system-level control of that one container to everyone who can open the desktop: package installation scripts run as root inside it. It does not widen access to the host, other desktops or storage beyond what the desktop already has.

### Allmachine control from a cloud desktop

**Edit → Allmachine control from inside this desktop** lets people and agents in one cloud desktop manage Allmachine itself with `allmachine admin`. It is off by default, set per desktop, and a change applies at once, without recreating the desktop. Each level includes the ones before it:

| Level | Adds |
| --- | --- |
| Read only | Cloud desktops and their settings, machines and client versions, users, storage, settings, the manager's last error and the change lists |
| Manage cloud desktops | Create, edit, start, stop, restart, recreate, apply an image update, update apps, restore, delete while keeping the home, and add catalog apps |
| Manage cloud desktops and machines | Configure registered machines, their port tunnels included, close tunnels, request client updates, manage their folders, choose the default machine and cancel jobs |
| Full administration | Server settings, storage, detaching NFS shares, graphics, server updates, machine registrations and users |
| Development | A single-use link from `allmachine admin web` that signs a browser in to this dashboard as that desktop's administrator service account, `allmachine admin message TEXT` for a message to all agents, and `allmachine admin deploy COMMIT` on a host that opted in, for developing Allmachine itself |

How it is kept in bounds:

- Each desktop reaches the dashboard through a socket in its own private bridge folder, so the dashboard knows which desktop is asking. The desktop never holds a password or a stored session; its tool only passes requests to a root-side relay.
- The dashboard checks every request against the level's list of allowed actions, then runs it through the same API and validation the dashboard itself uses, as a service account named `desktop:<id>`. That account cannot sign in with a password and is not listed under Users.
- Through its control channel or its own web session, a desktop below the Development level cannot change a control level, its own or another's, and a desktop it creates starts with control off. It cannot act on a desktop that has a higher level than its own, and it cannot change who may open a desktop that has any control level. Permanently deleting a home is refused to every desktop, Development included. A deleted desktop loses its control level, so restoring it starts from none.
- Steps that raise privileges take the acting administrator's own password, which the dashboard asks for: raising a desktop's control level, creating an administrator, promoting someone to one or resetting an administrator's password, attaching an NFS share, connecting or changing a Proxmox host or giving a desktop more permissions there, connecting Home Assistant or TrueNAS or letting more of them be used, and allowing a cloud app something marked high risk or its automatic updates. A desktop's service account has no password, so a desktop up to Full administration cannot do any of them, nor start or approve a cloud app or change where Gotify messages go. **A Development desktop does all of them without a password**, through `allmachine admin post` or its web session.
- Full administration still covers server settings, storage, machine registrations and the accounts of operators and viewers, and Development can replace the dashboard's code on a host that opted in. Treat both as trusted.
- Every change made this way is recorded with the desktop it came from. **Edit** on the desktop's card shows the latest ones and `allmachine admin log` lists them.
- Lowering the level or deleting the desktop ends that desktop's own sessions at once, web sessions included. A dashboard restart ends them too. What a desktop created while it had Full administration or Development stays: accounts, machine registrations and their keys, and from Development also administrators, control levels of other desktops and permissions it gave. Review those when you take such a level away.

Treat the level as a grant to everyone who can open that desktop and to every program running in it. Full administration can change nearly everything an administrator can. Keep it for desktops only administrators can open.

**Development is insecure by design.** It exists for working on Allmachine itself, and a desktop that has it can do anything: it uses the dashboard as an administrator, without being asked for a password anywhere, and, where the host set `SELF_DEPLOY_SOURCE`, replaces Allmachine's own code, which holds the Docker socket and with it the host. Nothing listed above protects you from such a desktop. Use it only on an installation meant for development, or where you would hand that desktop the host itself.

#### Redeploying from a Development desktop

*In a single-container installation, set `SELF_DEPLOY_SOURCE` as an environment variable on the container instead of in `.env`. The checkout must be inside storage the dashboard has (the `projects` folder, which is `/storage/local` to the dashboard, or a folder mapped at `/storage/nas`), and the container must have been started with Compose. The deployment then builds the image the container was started from, under the same name, restarts the container with Compose and waits for the new dashboard to be healthy; if it is not, the previous image is put back. The backup goes to `backups/` in the data folder. The steps below describe the older two-service layout.*

This is off unless the host operator turns it on. Add the source checkout to `.env` beside `compose.yaml`, as a path the dashboard sees inside its storage, then run `docker compose up -d` once:

```sh
SELF_DEPLOY_SOURCE=/storage/nas/Allmachine
```

`SELF_DEPLOY_DOCKER` (default `/usr/bin/docker`) and `SELF_DEPLOY_PLUGINS` (default `/usr/libexec/docker/cli-plugins`) name the host's own Docker programs if they live elsewhere.

With that set, a desktop at the Development level can run `allmachine admin deploy <full commit hash>`. The dashboard refuses while a job is running, then asks the manager, which starts one short-lived container that:

1. checks that the commit exists in the checkout,
2. backs up the running release into `before-deploy-<first 8 characters of the commit>.<random>` in the release folder, with `.env`, `compose.override.yaml`, `RELEASE` and a copy of the job database, and tags the current image `allmachine:before-deploy-<first 8 characters>`,
3. unpacks the commit into the release folder and writes `RELEASE`, and gives it a build number: the dashboard then shows the last version with it, such as `0.52.0 build 1260`,
4. runs `docker compose build` and `docker compose up -d --wait` with the host's own Docker programs,
5. if the new containers do not become healthy, restores the files and the image and starts the previous release again.

Cloud desktops are not recreated. `allmachine admin deploy` without a commit shows the state, the step and the last lines of output. The dashboard restarts during a deployment, so the command that started it returns at once. `allmachine admin deploy --history` lists the deployments and updates there have been and how each went, as **Server updates → Deployment history** does on the dashboard. The deployment container writes that list itself, to `deploys.json` in the folder it reports to, so it holds deployments that failed too.

**The command alone.** `allmachine admin update-tools <full commit hash>` gives running cloud desktops the `allmachine` command and the agents' guide of a commit, without building or restarting anything. It works while jobs run. The commit is read the same way, by a container without the Docker socket and without a network, and nothing is published unless every command starts. Without a commit it says which command desktops use. The next server version brings its own; `--server` goes back at once. It stays when the desktop that published it loses the Development level: **Server updates** on the dashboard then says so and has a button to go back. Should a published command be broken, `ALLMACHINE_BUILTIN=1 allmachine admin update-tools --server` uses the one of the desktop's image to go back.

Understand what this grants before enabling it. The deployment container receives the Docker socket, so whoever can start a deployment decides what code runs as root on the Docker host. The checkout lives on shared storage that every workspace desktop can write to, so nothing is read from it in place: the commit is first fetched into a private repository, where each object is checked against its hash, and the build uses that copy with the checkout's own git settings, replacement refs and filters ignored. The hash therefore decides what is built. The desktop still chooses which commit. Enable it only on a host where a Development desktop is meant to have that reach, and keep the Development level for desktops only you can open. Keep independent host access for recovery: a release that starts but misbehaves is not rolled back automatically.

Commands inside the desktop: `allmachine admin level`, `status`, `desktops`, `desktop start|stop|restart|apply|update-apps NAME`, `machine NAME`, `settings`, `get state|settings|changes|device-status`, `post ACTION JSON`, `log`, `web`, `message`, `deploy` and `update-tools`.

`machine` and `settings` show the current values, and change only what is named:

```sh
allmachine admin machine workstation                                    # its settings and port tunnels
allmachine admin machine workstation commands=on timeout=600
allmachine admin machine workstation tunnels=on --publish 8080:18080=web
allmachine admin machine laptop tunnels=on --use workstation:18080      # --unpublish and --unuse take back
allmachine admin settings session_hours=24                              # Settings → General
```

A computer's settings can be changed only where **remote configuration** was allowed on it, as in the dashboard. Its port tunnels can be changed only while it is connected.

### Proxmox: virtual machines and containers for agents

**Settings → Integrations → Proxmox** connects Proxmox VE hosts or clusters, up to 16, so that agents in the cloud desktops you choose can create and look after virtual machines and containers with `allmachine vm`. It is available where Allmachine manages cloud desktops.

Prepare Proxmox first:

1. Create a user for Allmachine, for example `allmachine@pve`, and an API token for it with **Privilege Separation** on.
2. Give the token a role only where it should reach: a resource pool for the guests, the storage for their disks, the templates to clone and, for backups, the backup storage. `PVEVMAdmin` on the pool, `PVEDatastoreUser` on the storage and `PVETemplateUser` on the templates cover creating and running guests; registering a virtual machine through its guest agent also needs `VM.GuestAgent.Unrestricted` (`VM.Monitor` before Proxmox 9), and host status needs `Sys.Audit` on `/`.
3. Make at least one template to clone. For virtual machines a cloud image with cloud-init and the QEMU guest agent works best.

Then, in **Settings → Integrations → Proxmox**, choose **Add a Proxmox host**, give it a short name and enter the address (`https://host:8006`), the token ID (`user@realm!name`) and its secret. A Proxmox host usually has a certificate of its own making: Allmachine shows its SHA-256 fingerprint, you compare it with **System → Certificates** on the host, and afterwards only that certificate is accepted. Saving asks for your password. Optional settings name the storage for new disks, the backup storage, a resource pool and the network bridge for new guests, and four limits apply to what is created here: how many guests, and the most cores, memory and disk for one.

Each host has its own token, settings, limits and permissions. What each cloud desktop may do is ticked per desktop and per host, and nothing is allowed until you tick it. A desktop that may use several hosts names one with `allmachine vm --host NAME`; `allmachine vm hosts` lists them.

| Permission | Allows |
| --- | --- |
| view | Seeing the hosts, storage and every virtual machine and container |
| power | Start, shut down, stop and restart |
| create | Creating from templates or from an ISO, and changing cores, memory and disk |
| snapshot | Taking, rolling back and removing snapshots |
| backup | Backing up to the backup storage |
| delete | Deleting a guest and its disks for good |
| register | Registering a guest with Allmachine as a machine |
| existing | Acting on guests Allmachine did not create |
| api | Full control: any Proxmox API call the token allows, with `allmachine vm api`. The limits and the rule about existing guests do not apply to it |

How it is kept in bounds:

- The token's secret is stored in the dashboard's data folder, readable by the dashboard only. It is never sent to a browser or a desktop, and the dashboard talks to the one confirmed certificate.
- A desktop's request travels over the same private channel as [Allmachine control](#allmachine-control-from-a-cloud-desktop), but the two are separate: Proxmox permissions work with the control level off, and a control level grants nothing on Proxmox. A desktop cannot change its permissions, the connection or the limits, and giving a desktop more asks for your password.
- Guests created here are tagged `allmachine`. Without **existing**, a desktop can act only on those, so the virtual machines you already run are visible but out of reach. Deleting asks for the guest's name as well as its number.
- Every change a desktop makes is recorded with the desktop it came from, in the same log as Allmachine control.
- What the token cannot do in Proxmox, nothing here can do. Scope the token, not only the tick boxes.
- **api** is deliberately everything else: attaching disks and ISOs, changing any setting, downloading an ISO to a storage, acting on any guest. Only user, token and permission management in Proxmox (`/access`) stays out of reach, and every call that is not a plain read is logged with its path. Tick it only for a desktop you would hand the token itself.

A new virtual machine can also be made empty, from an ISO on a storage: `allmachine vm create NAME --iso local:iso/FILE --disk GB --cores N --memory MB`. It gets a new disk on the storage for new guests, the ISO in its CD drive and a network card on the bridge. With `--ostype win11` (or `win10`, `w2k22`, `w2k25`) it is set up the way Windows expects: UEFI, a q35 machine and, for Windows 11 and Server 2025, a TPM. Windows has no VirtIO drivers of its own, so without `--drivers` the disk is SATA and the network card an e1000, which its installer handles unaided; with `--drivers local:iso/virtio-win.iso` the driver ISO becomes a second CD drive and disk and network are VirtIO. The operating system still has to be installed: an API token cannot open a guest's console, so someone clicks through the installer in the Proxmox console, unless it installs unattended. For that, `--unattend local:iso/FILE` attaches an ISO with an answer file as a further CD drive, and `allmachine vm upload FILE --storage local`, which needs the **api** permission, puts such an ISO, up to 2 MB, on a storage. `deploy/windows/devvm.py` builds one for Windows 11 and does the whole run; see [the development guide](../docs/development.md#a-windows-virtual-machine-that-installs-itself).

Registering is a choice made each time: `allmachine vm create … --register`, or `allmachine vm register ID` later. For a virtual machine with the guest agent running, the dashboard runs the Allmachine installer inside it as the Linux user you name (`ubuntu` by default), with agent commands, the remote terminal and remote updates on, and started at boot. For a container, or a virtual machine without the agent, it prints a command that works once, within 15 minutes, for the agent to run inside the guest, for example over SSH. Either way the guest then appears under **Machines**, and `allmachine run` works on it like on any machine. Treat **register** together with **create** as the ability to add machines that take commands.

Treat these permissions as a grant to everyone who can open that desktop and to every program running in it.

### Gotify: messages on your phone

[Gotify](https://gotify.net) is a small server that you run yourself, with an app that shows its messages on a phone. Allmachine can send to one:

1. In Gotify, open **Apps**, create an application and copy its token. Such a token can send messages and nothing else.
2. In **Settings → Integrations → Gotify**, enter the address, such as `https://gotify.example.com`, and the token. The dashboard's container has to reach that address, so `localhost` does not work for a Gotify on the same host: use the host's own address.
3. Tick what to hear about, save, and choose **Send a test message**.

| Tick | A message when |
|------|----------------|
| A chosen computer goes offline | One of the computers ticked below was not seen for the set minutes, 5 to begin with, and again when it is back |
| A command failed, or a long one finished | An agent's command on a registered computer failed, was interrupted or did not start, or one that took longer than the set minutes ended well. A command that somebody stopped is left out. Agents often run commands that are expected to fail, so this one can send many |
| A cloud desktop failed | It could not be started or updated, or does not keep running |
| A cloud app waits | A new app, or a version that asks for more, needs your approval |
| TrueNAS raises an alert | A connected [TrueNAS](#truenas-health-snapshots-and-changes) has a new warning or worse |
| A new version is available | The chosen update channel has a newer release. This one makes the server look once a day by itself |

Messages are short. They name the computer, the project, the program and how it ended, and never hold output or arguments. While Gotify cannot be reached, a message is tried three times and then dropped, and the page shows why.

Under **Messages from agents**, tick the cloud desktops whose agents may send you messages with `allmachine notify`. This is separate from the control level. A desktop needs an image from server 0.42.0 or later for the command. Everyone who can open the desktop, and every program in it, can then send messages in its name.

A cloud app can send messages as well, where you allowed it the permission `notify` on its card. Each carries the name of the app and "(app)", and an app can send 20 an hour too.

The settings are for administrators on the HTTPS dashboard. Of the cloud desktops only one at the Development control level can change them. The token stays in the data folder and is not shown again. It is sent only to the address it was entered for: another address asks for a token again. With an `http://` address it crosses the network unencrypted.

### TrueNAS: health, snapshots and changes

This is about the TrueNAS itself. To keep projects on one, you only need a share, as described under storage. It takes TrueNAS 25.04 or newer.

1. In TrueNAS, make a user for this under **Credentials**, with access as an administrator, and an API key for that user. What the user may not do there, nobody can do from here. A read-only administrator is enough to look. Taking snapshots needs the roles `SNAPSHOT_WRITE` and `SNAPSHOT_DELETE`, changing anything a full administrator.
2. In **Settings → Integrations → TrueNAS**, enter the address, such as `https://truenas.example.lan`, the user name and the key. It has to be HTTPS: TrueNAS revokes a key that arrives unencrypted. A TrueNAS usually has a certificate of its own making. You are shown its fingerprint to compare, and after that no other certificate is accepted.
3. Choose what each cloud desktop may do, and save.

| Level | With `allmachine nas` a desktop can |
|-------|--------------------------------------|
| See | Look at pools, disks, datasets, snapshots, alerts and backup tasks |
| Take snapshots | Also take snapshots, up to 50 at a time, and delete the ones it took itself |
| Change anything | Also call any other method of the TrueNAS API: datasets, shares, apps, virtual machines, and going back to a snapshot |

- **What a desktop sees is picked out field by field.** The answers of TrueNAS hold passwords of backup targets, and those are never passed on. For **Change anything**, fields that are named like passwords and keys are blanked.
- **Accounts, API keys, stored credentials, certificates, scheduled commands and SSH are refused** at every level. With **Change anything** a desktop can still install apps and virtual machines on the TrueNAS, and with them reach its files. Treat it as control over all your data there.
- **What cannot be undone asks for its name again:** deleting datasets and snapshots, going back to a snapshot, exporting or wiping, changing permissions, restarting and updating. Going back to a snapshot discards everything written since, for everybody.
- **Cloud apps** can be allowed `nas.read`, and `nas.snapshot` for one dataset. They cannot delete anything.
- **What was changed is recorded** with the desktop or app, in the control log of the desktop (`allmachine admin log`) or the history of the app.
- **Alerts on your phone:** tick TrueNAS under **Settings → Integrations → Gotify**. TrueNAS decides what is worth an alert, such as a pool in trouble, a failed disk or backup, or little space. The server asks every five minutes.

Connecting and allowing a desktop more ask for your password. A desktop at the Development level can do both without, and says what a desktop may do with `allmachine nas allow DESKTOP_ID read|snapshot|manage|none`. The key stays in the data folder, is not shown again and goes only to the address, user and certificate it was entered for.

### Home Assistant for agents and cloud apps

1. In Home Assistant, open your profile, then **Security**, and create a long-lived access token. Such a token can do what its user can. A user of its own without administrator rights is enough for reading and switching; changing the setup takes an administrator's.
2. In **Settings → Integrations → Home Assistant**, enter the address, such as `http://192.168.1.20:8123`, and the token. The dashboard tries both before it stores them.
3. Choose what each cloud desktop may do, and which devices may be read or switched. Save.

| A desktop with | Can |
|----------------|-----|
| Read | See the state of the chosen devices |
| Read and switch | Also switch those chosen as **May switch**, with a fixed list of actions for each kind of device |
| Change the setup | Also change automations, scripts, scenes, helpers, dashboards, areas and names, and make any other call of Home Assistant's API |

- **Nothing can be used until you choose it.** For a desktop that may read or switch, and for cloud apps, a device you did not choose does not exist: not in a list, and not when asked for by name. Of a chosen one, only the state and common details are passed on, never a location or the key to a camera picture.
- **Changing the setup reaches everything.** An automation can use any device, including locks you did not choose, so the choices below do not hold for such a desktop. It is meant for a desktop only you can open. Users, access tokens and add-ons are refused, but an automation can still do what Home Assistant lets automations do, such as restarting an add-on. Make a backup in Home Assistant first.
- **Locks, garage doors, alarms and valves** carry a warning, and so do scripts, scenes and automations, which do whatever they were made to do.
- **Cloud apps** ask for `home.read` or `home.switch` for one device each. An app needs your permission on its card and the choice here.
- **What was switched or changed is recorded** with the desktop or app, in the control log of the desktop (`allmachine admin log`) or the history of the app.

Connecting, choosing more devices and allowing a desktop more ask for your password. Taking something away does not. The settings are for administrators on the HTTPS dashboard. The exception is a cloud desktop at the Development control level: it can see all devices, choose which may be used and what each desktop may do, with `allmachine home all`, `choose` and `allow`, and without a password. It cannot read the token. Its choices are in the log and on the page. The token stays in the data folder, is not shown again and goes only to the address it was entered for. With an `http://` address it crosses the network unencrypted.

### Updating the server from the dashboard

Administrators see **Server updates** in the panel at the top of the home page. It shows the running version, checks the chosen channel for a newer published release, lists its notes and installs it. When a newer release is known, the button reads **Update to X.Y.Z**.

- **Channels:** *Stable* follows tested releases. *Edge* follows the latest published edge release. Source changes accumulate between releases, so an ordinary push to the development branch leaves installations unchanged. A build that was approved to become the next stable release is titled “Release candidate” on GitHub.
- **Host opt-in:** checking always works. Installing needs `SELF_UPDATE=1` on the container (in `.env` in the older two-service layout), followed by `docker compose up -d`. Without it the dialog explains this instead of installing, and you update on the host with `docker compose pull` and `docker compose up -d`. If the host keeps Docker's programs elsewhere, set `SELF_DEPLOY_DOCKER` and `SELF_DEPLOY_PLUGINS`.
- **What is installed:** a prebuilt image, named by digest in a manifest signed by the publisher. The manager's update container verifies the signature again with the keys in its own image and refuses anything that is not newer. It copies the compose file and the database to `backups/before-update-<version>.<random>` in the data folder, keeps the running image as `allmachine:before-update-<version>`, pulls the new image by its digest and gives it the name your compose file uses. Compose then starts the manager again, and the new manager replaces the dashboard. If the dashboard does not become healthy, the previous image is put back the same way. Your compose file is never changed. (The older two-service layout also takes a new `compose.yaml` from the image and backs up `.env` and `compose.override.yaml`.)
- **What it needs:** the container started with Compose, and an image the host can pull without signing in, since the update container has no registry credentials. After such an update the name in your compose file, such as `:latest`, points at the installed release on this host, whatever the registry's tag says.
- **What is not touched:** cloud desktops keep running on their image until you choose **Apply image update** on each, and cloud apps until you stop and start them.

Turning `SELF_UPDATE` on means an administrator of the dashboard, and whoever holds the publisher's signing key, can replace the software that has access to this host's Docker socket. See [Publishing a server release](release/README.md) for how releases are signed.

## Set up the web address

With no settings the dashboard is at `http://127.0.0.1:8790`, reachable from the host only. For other computers, use a hostname with HTTPS:

```yaml
    environment:
      - PUBLIC_URL=https://work.example.com
```

A reverse proxy on the host forwards to `http://127.0.0.1:8790`. If your proxy runs in Docker, name its network and the dashboard joins it, so the proxy forwards to `http://allmachine:8790` (the name is the manager container's):

```yaml
      - PROXY_NETWORK=proxy_default
```

The network must already exist. Configure the proxy yourself: preserve the original Host and Origin, route the whole hostname, enable WebSockets and allow long connections. For access from the internet, put a VPN or an access gateway with multi-factor sign-in in front; the dashboard itself offers password sign-in. Registered machines and the installer need HTTPS and WebSocket access to `/api/` without a sign-in page in between; Allmachine checks their own keys there. A gateway that lets only `/api/worker` through breaks installation, configuration from the dashboard, the terminal, remote desktop, folders and tunnels.

### A separate address for cloud desktops

A cloud desktop is a computer its users control, and its stream is a web page they can influence. Served from the dashboard's own address, such a page would run as the dashboard in the browser of whoever opened it, and could use that person's session. So desktops are opened from a second address, which the browser treats as a different site: a different port on the same hostname is enough.

On your network this needs nothing from you: with `LAN_IP` set, desktops open at `https://<LAN_IP>:8792`, with the same certificate as the dashboard. Allow that port where you allow 8791.

Through a reverse proxy it is one setting and one proxy change:

```yaml
      - PUBLIC_URL=https://work.example.com
      - DESKTOP_URL=https://work.example.com:8443
```

1. Make the proxy listen on the second port, with the same certificate as the first.
2. Forward it to the same place as the dashboard, `http://127.0.0.1:8790` or `http://allmachine:8790`. There is no second backend port.
3. Pass the Host header through with its port, `work.example.com:8443`. That header is how Allmachine tells the two addresses apart. In nginx use `proxy_set_header Host $http_host;`, since `$host` drops the port. Caddy and Traefik pass it unchanged.
4. Enable WebSockets and long connections there, as on the first.
5. Open the port wherever the first one is open: the firewall, the router's forward, the access gateway.

A second hostname works the same way, `DESKTOP_URL=https://desktops.example.com`, with a certificate that covers it, and needs no extra port. It is also the stricter choice, because browsers share cookies between ports of one hostname but not between hostnames.

People keep using the dashboard address. Opening a desktop there sends the browser to the desktop address with a ticket that works once and for a minute, and the desktop address keeps its own sign-in, which ends when the dashboard's does and outlives a restart of the dashboard. The desktop address serves desktops only: no dashboard page, no API, no terminal. Once it is set, the dashboard address stops serving desktops, so check the new route before relying on it; removing `DESKTOP_URL` and recreating the container goes back.

All cloud desktops share that one address. It separates every desktop from the dashboard, not the desktops from each other: a page in one desktop can reach another desktop the same person may open. To separate those too, give each desktop an address of its own with a `*` in the name:

```yaml
      - DESKTOP_URL=https://allmachine-desktop-*.example.com
```

The `*` becomes the desktop's ID, and a sign-in there is good for that desktop only. The proxy needs what [cloud apps](#addresses-for-cloud-apps) need: a wildcard DNS record, a wildcard certificate and one proxy host for `*.example.com`. If you have set that up for apps, there is nothing more to do. To check it first, open `https://allmachine-desktop-test.example.com`: Allmachine answers "Unexpected hostname". After the change, people open desktops from the dashboard as before. Bookmarks of the earlier desktop address stop working, and the browser asks once more, for each desktop, whether it may use the clipboard or the microphone. On your network, `https://<LAN_IP>:8792` stays one address for all desktops, since an IP address has no room for a name.

Without `DESKTOP_URL`, desktops opened through `PUBLIC_URL` stay on the dashboard's address as before. Give desktop access only to people you would trust with the dashboard account of anyone who opens the same desktop.

### Addresses for cloud apps

Cloud apps are experimental and off. An administrator switches them on under **Settings → Experimental features → Cloud apps** and ticks the cloud desktops that may publish. A new app runs only after an administrator reviewed and started it on the home page, and only administrators can open it. Without `APP_URL` apps run and agents can use their functions, but a browser cannot open them.

A cloud app is code that an agent wrote. Each one is opened from a hostname of its own, so that its pages cannot act as the dashboard, a desktop or another app:

```yaml
      - APP_URL=https://allmachine-app-*.example.com
```

1. Point a wildcard DNS record, `*.example.com`, at the proxy.
2. Give the proxy a certificate for `*.example.com`. It covers one level only, so use `app-*.example.com` and not `*.app.example.com`, unless you have a certificate for that. Let's Encrypt needs a DNS challenge for a wildcard.
3. Add a proxy host for `*.example.com` with the same target as the dashboard, the Host header passed through and WebSockets on. nginx, and Nginx Proxy Manager with it, takes a `*` only as the whole first part of a name. Hosts with an exact name still come first, and Allmachine refuses names it does not know.

To check the proxy before setting `APP_URL`, open `https://allmachine-app-test.example.com`: Allmachine answers "Unexpected hostname".

A page of an app can load and call only its own address. It can still send the browser on to another page, as any link does. It still shares the parent domain with your other sites and can set a cookie for all of it. A domain you use for nothing else avoids that.

### Change hostnames without a restart

Open **Settings → Web access** from a working address. Set a new primary HTTPS URL or add an alternate hostname. Use exact addresses with no wildcards or paths. Save and sign in at the new address before removing the old one. DNS and proxy routes are managed separately. Changing the primary hostname while connected to it keeps it as an alias. Changes apply immediately and are stored in the data folder. Changing `PUBLIC_URL` on the container resets the browser addresses at the next start, which is the way back in if a hostname was set wrongly.

### Direct access on your network

Set `LAN_IP` to a private IPv4 address of the host. The dashboard then also listens with HTTPS on `HTTPS_PORT` (8791) at that address, and plain HTTP listens there too. Cloud desktops use a third port, `DESKTOP_PORT` (8792). Keep all three off the internet.

`https://192.168.1.20:8791/desktop/` then reaches a cloud desktop without leaving your network; the browser is passed on to port `DESKTOP_PORT` (8792) for the desktop itself, so allow both. The server makes its own certificate for that address, so browsers warn the first time. Check the fingerprint from the host before trusting it:

```sh
docker exec -u 19001:19001 allmachine-dashboard sh -c 'openssl x509 -in "/var/lib/allmachine/lan-tls/$LAN_IP/server.crt" -noout -dates -fingerprint -sha256'
```

**Settings → This browser** offers the certificate, the same fingerprint and a choice of route. The certificate lasts one year; to renew it, move its folder out of `data/lan-tls/` in the data folder, restart the dashboard and check the new fingerprint. Plain HTTP on the LAN is unencrypted and only redirects desktop opens to HTTPS; turn it off in **Settings → Web access** once HTTPS works.

## Choose where projects live

Setup creates an administrator without requiring storage. Add named locations in **Settings → Storage**: browse to a folder, check it and save. Each folder directly inside a location is one project. Hidden folders, links and names starting with a hyphen are skipped. Edit, remove or change the default whenever no job is running; removing a location leaves its files in place.

The default location appears as **Projects** in a workspace cloud desktop, and every location under `~/Storage`. Only add folders that everyone on a shared desktop may open.

There are three kinds of place a location can be.

### In the data folder

**Server folder** is `projects/` inside `/config`. Nothing to set up. Use it when the server's own disk is where projects should live.

### A folder you map in

Map any host folder under `/storage/` and it is offered as **Mapped folder**:

```yaml
    volumes:
      - /path/to/data:/config
      - /srv/projects:/storage/projects
      - /mnt/nas/work:/storage/work
```

Allmachine treats a mapped folder as a plain folder. It does not ask whether it is a local disk, an NFS or SMB mount made on the host, or anything else: that is the host's business, as with any other container. This is the way to use a share that needs a password or special mount options, since those stay on the host.

Give the group in `PGID` read, write and traverse rights on the folder, including for new files. Cloud desktops run as user 1000 and the dashboard as user 19001; both are given that group.

Because Allmachine writes to its locations, it guards against one failure a read-only container need not care about: a network share that is not mounted, leaving an empty host folder in its place. When you choose a location, Allmachine writes a small file, `.allmachine-location`, into it. If that file is later missing, the location is shown as unavailable and nothing is written there. Mount the share again and it returns by itself. The file is hidden from people who mount or share the folder through Allmachine. If you delete it on purpose, choose the location again in Settings.

### An NFS share attached from the dashboard

With `ALLOW_NFS_MOUNTS=1` on the container, administrators see **NFS shares** under **Settings → Storage**. Enter a name, the NAS hostname or address and the export path. Docker mounts the export with NFS version 4, and it then appears among the mapped folders to choose as a location.

- The export must allow the Docker host's address. A share that needs a password is mapped in on the host instead.
- Only the server and the export path are accepted, and the mount options are fixed. Set-user-ID programs and device files on the share are ignored (`nosuid,nodev`), and attaching needs the HTTPS dashboard. Without the variable the dashboard cannot ask for any mount at all.
- Before a share is attached, and again whenever the dashboard is replaced, the manager tries it for a few seconds in a throwaway container. An unreachable share is reported under **NFS shares** and left out, and the dashboard carries on without it. It is tried again every five minutes and whenever a share is attached or detached.
- Attaching or detaching restarts the dashboard for a few seconds. Cloud desktops already running see a new share after they are recreated.
- **Detach** is refused while a location uses the share. It removes the mount, never the files on the NAS.

## GPU acceleration

In **Settings → Graphics** an administrator turns on GPU rendering and hardware video encoding for the first cloud desktop, independently. Other desktops choose a GPU under **Edit**. Registered PCs keep using their own graphics.

1. For an Intel or AMD GPU, check `ls -l /dev/dri/renderD*` on the Docker host. In a virtual machine, pass the GPU through first and check that its driver has loaded.
2. Name the render device on the container and run `docker compose up -d`:

```yaml
    environment:
      - GPU_DEVICES=/dev/dri/renderD128
```

3. Only devices listed there can be given to a cloud desktop. Allmachine finds the device's group and adds it to the desktop session.
4. **Apply and restart** in Settings recreates the first desktop with the new choice and closes its applications. Wait for jobs to finish first.

Hardware support varies by driver and codec. With a stream open, `docker logs allmachine-desktop-main 2>&1 | grep -F '[X11] Encoder:' | tail -1` shows the encoder in use; software encoding can still appear when the GPU cannot encode the requested format. Remove the variable to go back to software graphics.

The stream uses H.264 unless you choose another **Encoder** in the sidebar of the open desktop: VP9, AV1 or JPEG. Each browser keeps its own choice. If the stream keeps resetting with a video error, try VP9. What the GPU cannot encode is encoded on the server's processor, which costs far more: on most Intel graphics before Arc that is AV1.

## Linux client and additional machines

### Install from Clients

Open **Clients** on the HTTPS dashboard and choose the **Linux** or the **Windows** tab. Both Linux clients support monitoring, agent commands, shared folders, a remote terminal and optional dashboard management. Choose **Desktop** for the graphical client with screen sharing or, on Linux, **Headless** for the terminal interface. The headless client has no remote desktop server. **Temporary** registers a computer for one hour to seven days with one command and installs nothing; see [A temporary machine](../docs/usage.md#a-temporary-machine).

Select **Copy install command** and run the generated command under the intended unprivileged Linux account. You need curl, Python 3.11 or newer, and a trusted HTTPS connection to the primary dashboard address. The command carries a single-use download capability in an HTTP header. It expires in ten minutes or on dashboard sign-out. Do not share it. The installer checks the downloaded package before running it. Only use commands from a server you trust. On Windows the command is pasted into PowerShell and installs for that user only, without administrator rights; [Using Allmachine](../docs/usage.md#machines) says what the Windows client does and needs.

Admins can check **Register and start this machine during installation**, choose a new ID and display name, and choose the services (folders, agent commands, remote terminal, remote desktop and port tunnels) and permissions. Review the settings on the target machine and type `yes` when requested. A second single-use enrollment code expires in twenty minutes. The machine key is issued to the client over HTTPS after enrollment. Sign in separately for account-specific features like shared folder access. An installed machine can start approved services without a browser login.

- **Automatic startup** uses an application menu entry in the graphical user's autostart directory, which starts the client without opening its window, or a systemd user unit on a headless server. A user service starts when the user's systemd manager starts. Without lingering, that manager stops when the account's last session ends, so a headless server goes offline when you log out and returns at your next login. With Automatic startup on, the headless client turns lingering on for its own account, so the service starts at boot and keeps running after logout. Turning Automatic startup off leaves lingering as it is, since other services may rely on it. `allmachine status` reports `stays_running_after_logout`; where login policy refuses the change it prints the administrator command.
- **Remote configuration** lets an admin change all supported service options, including those initially disabled. This includes startup, resource reporting, folders, agent commands, time limits, terminal access, graphical desktop sharing and port tunnels. Switching folders needs a graphical client of version 0.26.0 or newer. Terminal and command access can control files anywhere the Linux user has access. Choose this only for trusted administrators. Local dependencies and Linux display permission still apply.
- **Remote updates** separately allows an admin to request installation of a newer client from its configured server. The updater checks the release version, HTTPS origin and SHA-256 digest. The server must have client updates enabled. The machine's card on the home page refreshes its status automatically. Clients wait for active jobs, terminal sessions, viewers and temporary folder sessions. Starting with 0.6.5 the dashboard asks you to save open files before an update can interrupt mounted or published folders. A saved sign-in restores remembered folders when possible. A temporary sign-in may need to be repeated. On older graphical clients, use **Updates → Check for updates** locally if an open folder prevents a remote update.
- Account credentials, connection settings, enrollment keys and the two dashboard permissions stay under local control. Use **Preferences → Machine** or `allmachine config-menu` on the machine to change permissions. Without remote configuration, the service settings stay local.

Use **Home → Machines** to configure or request an update on machines that have granted the corresponding permission. Clients contact the dashboard periodically, so allow a few seconds. A paused or offline service picks up saved changes when running again. Revoke a lost registration by rotating or removing its key.

### Shared command line

Both client installers include the `allmachine` command in `~/.local/bin`. An upgraded graphical client installs the command at its next start. If a separate CLI already has that name, use `allmachine-gui` to control the graphical installation. The existing command stays untouched.

Use `allmachine --help` for the installed variant. On a desktop, `allmachine status` shows the GUI's registration and active services. `allmachine config-menu` uses that same registration and includes remote desktop and the client's preferences. `allmachine login` can sign the running GUI in. Use `allmachine run --mount Projects` or `allmachine run --publish ~/Projects/Game` with the GUI running, or manage local parent approvals with `allmachine approve-root ~/Projects`. Desktop service commands start, stop or restart the GUI. `allmachine update` updates both the GUI and its command line. The GUI handles agent commands and mounts, so there is no second registration or background service. With the GUI stopped, a saved configuration applies on the next launch. The live control socket accepts only the same Linux user.

### Headless Linux servers

After installation, run `allmachine config-menu` over SSH. It has [every setting of the client](../docs/usage.md#the-menu-in-a-terminal): services, folders, tunnel ports, sign-in, registration, tools, updates and the service itself. Use the arrow keys to navigate and Enter to choose. Press S to save changed services or Escape to go back. A running client reads saved changes. If your shell hasn't picked up the installation directory, use `~/.local/bin/allmachine`.

| Command | Purpose |
| --- | --- |
| `allmachine status` | Show the registration, local service preferences and last reported status without revealing the key. |
| `allmachine register` | Register interactively with a dashboard admin account. |
| `allmachine import build-server.toml` | Import the machine ID, server and key from a private registration. Commands remain off. |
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
| `allmachine run --mount Projects` | Connect a named folder under `~/allmachine-mounts` and make its projects available to agent commands. Repeat the flag to connect several. |
| `allmachine run --publish /srv/source` | Share a specific local folder after local confirmation. Add `--once` to limit sharing to this session. Use `--publish-desktop` to also allow the shared desktop to edit it. |
| `allmachine update --check` | Check the configured server. Use `allmachine update` to install a newer version. |
| `allmachine forget` | Forget the local registration after stopping the client. |

[Using Allmachine](../docs/usage.md#the-allmachine-command) has the full list, with `allmachine set` for single settings and `allmachine tunnels` for port tunnels.

Run one client per machine ID. The configured installer starts a systemd user service where available. Leave that service running for `allmachine login` and dashboard management. On an upgrade from 0.6.3, the login command recognizes the original unmodified unit and updates it so the Linux FUSE helper can mount folders. Restart the user service once when prompted and idle. Agent commands and, by default, headless terminals still run with Linux no-new-privileges enabled. Custom service files stay untouched.

For foreground use, stop the service with `allmachine service stop`, then use `allmachine run` with folder options. The client remembers connections and confirmed publications for that account and registration when persistent sign-in is available. Use `--once` for temporary choices. Ctrl+C closes mounts and lets the active command finish. Restart your service with `allmachine service start` when done. Folder mounts need SSHFS, FUSE and a private Linux runtime directory. A user service starts when the user's service manager starts. Boot-time access without an interactive login depends on the system's user-service configuration.

### Manage folders from the dashboard

1. Enable **Remote configuration** locally. Sign in with an account that has folder access. On a headless machine use `allmachine login` and run `allmachine tools --mount` if needed. Agent commands and the terminal can stay off.
2. As an administrator, open **Home → Machines → Folders** over HTTPS. **Connect folder** mounts a shared location on the selected machine. Choose **Refresh** to see its status after the next client poll. **Disconnect** removes a dashboard request. A connection made independently on the machine stays under local control.
3. To serve files from that machine, approve a dedicated parent under **Folders → Approved parents** or run `allmachine approve-root /srv/projects`. The dashboard receives the parent name and a random identifier. Enter an existing relative path such as `Games/Prototype`. Folder users can edit and delete files under the chosen subfolder. The parent itself cannot be selected. Paths through symbolic links, hidden directories or nested mounts are rejected. A replaced folder requires a new request.
4. To allow shared desktop edits, enable that permission on the parent locally and explicitly select it again in the dashboard when sharing. Server desktop mounts and account access must also be enabled. **Stop sharing** ends that publication. Removing the parent approval locally ends all managed publications under it at the next check.

Remote configuration also grants admins the power to enable a terminal and agent commands as the local Linux user. Parent approvals constrain the folder sharing controls. They cannot restrict what a shell running as that user can access. Enable remote configuration only for trusted administrators.

### Open a browser terminal

The headless client uses Linux no-new-privileges by default for agent commands and terminal shells. This prevents normal sudo elevation. A trusted machine owner can opt into the account's normal privilege policy for **the terminal only** in `allmachine config-menu` or with `allmachine terminal-sudo enable`. Check with `allmachine terminal-sudo status` and revert with `allmachine terminal-sudo disable`. Changing this setting can disconnect the terminal. If the CLI reports an older service unit was migrated, run `allmachine service restart` when idle. Custom systemd restrictions remain in effect.

This setting is local to the headless installation. The dashboard configuration API cannot change it. The client continues running as the same non-root Linux user. Existing sudo password requirements, passwordless rules and access to other privileged programs apply to everyone with that terminal. Use only a trusted HTTPS dashboard. Allmachine does not change sudoers. Anyone already allowed to run commands as this user can also modify the user's files and settings.

Choose **Remote terminal → Install terminal tools** and enable access on a registered graphical client, or use the headless configuration menu. The installer can set this up during enrollment. On the HTTPS dashboard, choose **Terminal** on the machine's card. The server allows only admins by default. Change that under **Settings → General → Open client terminals**.

The client uses Terminado on a private socket pair. The browser uses a locally served xterm.js client. No SSH listener or incoming terminal port is required. Each approved session runs as the non-root Linux user and has access to that account's files and programs. Terminal access is independent of agent commands and remote desktop. Closing a session closes its terminal. The shell can retain its own history. Allmachine does not store the terminal stream. Only one browser can use the terminal at a time.

### Graphical client and sign-in

For a file-based install, download the graphical client ZIP from **Clients** and run `sh install.sh` in the extracted Allmachine directory as your usual Linux user. Each computer needs a desktop session with a private runtime directory, access to `/dev/fuse` and Python 3.11+. The installer checks the system for Python, Qt, Open Folder support, findmnt, FUSE 3, SSHFS and WebSockets. It uses distribution packages and user-private Python environments as needed. Package setup requires access to the relevant repositories. On distributions without APT, DNF, Pacman, Zypper or APK, the app lists missing system tools. On managed systems Linux may require an administrator to approve installations or enable FUSE.

In **Preferences → Connection**, use your HTTPS domain for access at home and away. The client obtains the LAN certificate automatically when direct LAN access is available. If signing in directly by private IP with a self-signed certificate, get the verified file from **Settings → This browser → Download LAN certificate** on your trusted dashboard. The LAN certificate picker appears only for private IPv4 addresses. Browser-only mode skips folder mounts.

Under **Login**, select **Keep me signed in after updates and restarts** and sign in once. Both clients use a user-private sign-in file scoped to the HTTPS server and account. The server stores a hash. The client restores folder access without saving a password. A restored session cannot manage the dashboard, register machines or open browser terminals. For a new registration, sign out and sign in directly. **Also save password in the Linux keyring** remains an independent option using Secret Service and `secret-tool`. **Forget password** removes the keyring entry.

Under **Settings → General**, set the offline limit from 1 to 365 days. The default is 30 days. Connected clients renew every 15 minutes. Disabling renewal revokes saved sign-ins. Browser sessions retain their own timeout. Use **Settings → My account → Saved client sign-ins** to revoke a single sign-in. Admins can revoke other accounts' saved sign-ins. Password resets and account changes also end existing sign-ins. Once revoked or expired, sign in again on the machine. Save open files before disconnecting. Machine registration and the agent command permission are independent.

### Connect storage

1. Configure each NAS or Docker-host location under **Settings → Storage**. Keep the NAS on the server network. The dashboard service account and the desktop both need read and write permissions on the project data.
2. **Settings → General → Mount folders through Allmachine** defaults to admins. You can enable operators or disable mounting. The account must also have client access. The permission grants read and write access to all configured storage locations, subject to server filesystem permissions. Only enable it for people you trust with those files. Removing a location or revoking access disconnects affected sessions.
3. On each Linux machine choose **Folders → Connect folder** for each desired location. **Connect and share folders** at the top of that page has to be on, as it is by default; turning it off disconnects and stops sharing, and remembers both. Setup offers to install any missing tools. To retry, open **Folders → Check connection tools**. Newly connected folders are remembered per account, server and location. **Forget** closes the connection and clears that choice. Your own local folders remain private unless you choose to share them.
4. Save changes directly in the mounted folder. Keep the client running. The app reconnects remembered locations after sign-in and retries a lost connection while the session is valid. Close files before signing out, updating or quitting. After a network interruption, reopen affected files and verify unsaved changes. An interrupted write may have failed. There is no offline copy. Symlinks and special files inside shared storage are excluded. For symlink-heavy builds, use the server desktop.

By default, each connected server location has a shortcut under `~/allmachine-mounts/` on that computer. For example, open `~/allmachine-mounts/Projects` in your file manager to work directly on a location called **Projects**. This works for manual connections, remembered locations and agent requests. If a name is taken, the client uses a numbered name such as `Projects (2)`. Disconnecting removes the client’s shortcut and leaves the files on the server.

In the graphical client, open **Preferences → Folder shortcuts**. Browse to an existing parent location, enter a folder name and choose **Save preferences**. For example, choosing `~/Documents` and `Work` puts the Projects shortcut at `~/Documents/Work/Projects`. Use a personal folder that other users cannot write to. Saving moves active shortcuts without interrupting mounts. The old directory and unrelated files stay in place. Choose **Restore default** and save to return to `~/allmachine-mounts`.

### Share from a Linux PC

Register the source PC under **Preferences → Registration**, then choose **Folders → Add local folder** and select a dedicated project parent directory. Choose **Share folder** and approve any missing tools. To share an existing entry, select it under **Folders** and choose **Share folder**. **Keep private** adds a local bookmark only. You can use these features with agent commands and remote desktop turned off.

- Another signed-in client with folder permission can select the machine and folder under **Folders** and use **Connect folder**. Everyone with this permission can read, change and delete the contents, including hidden files. Share only directories intended for collaborators. Symlinks, hard-linked files, nested mounts and special files are excluded from machine shares.
- The dashboard shows immediate project directories and their storage source. For example, a project under a shared `Games` folder on `laptop` shows **laptop · Games**. Files live on that PC. Keep it online and the client signed in. Signing out disconnects viewers and mounts. Sharing resumes on the same account, server and registered PC after signing in.
- Close open files before selecting **Stop sharing**. To change the desktop choice, stop sharing and share again. Other PCs must connect to the newly shared folder again. A moved or replaced directory requires a new selection.

### Folders from your PCs inside cloud desktops

Registered PCs can always share folders with each other. Showing such a folder **inside a cloud desktop** as well is a separate, optional step that needs one setting on the container:

```yaml
    environment:
      - MACHINE_FOLDERS=1
```

Understand what this grants before turning it on. To mount a PC's folder for the desktops, the dashboard container needs to be able to mount filesystems, so with this setting the manager gives the dashboard, and only the dashboard:

- the `/dev/fuse` device,
- the `SYS_ADMIN` capability,
- an unconfined AppArmor profile.

That is a real loosening of the one container that faces the network. Cloud desktops keep Docker's default restrictions. The mounts appear in `machine-folders/` inside the data folder, which must sit on a host filesystem with shared mount propagation (`findmnt -T /path/to/data -o PROPAGATION` should say `shared`). Docker Desktop and hosts with private propagation cannot do this.

With the setting on, nothing is mounted until someone shares a folder from a PC and also ticks **Also mount on the shared cloud desktop**. The person sharing needs folder and desktop access. Everyone who can open that desktop can then read, change and delete the files. The folder appears under `~/Machine folders/<folder> · <machine>` for as long as the source PC stays connected.

### How the connection works

The same transport handles local, machine, NFS and SMB storage. Source PCs open outbound WebSockets to the server at `/api/share` and `/api/folder-stream`. No incoming port is needed on client machines. The Linux client runs [SSHFS in passive mode](https://man7.org/linux/man-pages/man1/sshfs.1.html) in the user session. Allmachine serves SFTP inside a secure WebSocket at `/api/share` on the existing dashboard hostname. The server grants a short-lived, single-use ticket for one configured folder and destination. The file service runs without root privileges. Clients need no SSH account, NFS client, matching NAS group or VPN.

Automatic mode verifies the advertised LAN TLS certificate and prefers the direct server for new connections. If that path is unavailable, the client uses its sign-in address. An active connection stays on its current route until it disconnects. The account session and ticket requests use the sign-in address. A private-only address requires LAN access.

Allow WebSocket upgrades and long connections through your HTTPS reverse proxy. The tunnel uses TLS to the HTTPS endpoint. Any proxy terminating TLS can see the file stream. Keep the upstream private, use trusted infrastructure and keep NFS, SMB and SSH off the public internet. The app sends keepalives because [proxies may close idle or long-running connections](https://developers.cloudflare.com/network/websockets/). File-heavy work is usually faster on a cloud desktop over a slow connection.

### Allow agent commands on a machine

1. On the powerful machine, sign in with an administrator account. Use **Preferences → Registration** in the client to create a unique ID and display name. **Rotate key** on its card under **Home → Machines** issues a new private registration file, and **Preferences → Registration → Import file** in the client reads its identity and key only. Keep the primary server URL consistent across both devices.
2. The machine shows as online as soon as its registered client is running, signed in or not, except in browser-only mode. Nothing needs enabling for that; **Preferences → Client → Report system details** controls whether usage figures are sent.
3. To let agents run commands, check **Allow agent commands** and review the warning. People and programs on the shared cloud desktop can run arbitrary commands as this Linux user while agent commands are allowed. A project sets the working directory. Commands can access files outside the project. Changing this permission, the command timeout or monitoring settings reconnects the client after the current command finishes. Remote desktop stays independent.
4. **Command time limit** defaults to 1,800 seconds. Set it to **0** for **No limit**. This applies to new commands, and to each of them by itself when several run at once. Cancel an existing job from the HTTPS dashboard if needed.
5. On supported desktops, right-click the system tray icon to turn folders, agent commands, the remote terminal, remote desktop and port tunnels on or off independently, or to open a cloud desktop. Port tunnels let a cloud desktop or another computer reach a port of this one through the server; see [Port tunnels](../docs/usage.md#port-tunnels). Closing the window keeps the app active by default. Choose **Quit** to stop it. On desktops without a tray, minimize the window instead.

When an action needs agent commands or remote desktop to stop, the client pauses only the affected services before asking you to confirm. For example, forgetting a folder pauses agent commands, and changing the shared display pauses remote desktop. Updates, quitting, signing out and forgetting a registration pause these and the remote terminal. **If a remote desktop viewer is connected, the question appears first, while the viewer can still answer it.** With no answer in two minutes nothing changes. Canceling resumes the previously active services. You can also cancel while waiting for a long command to finish. A running command is allowed to finish either way. After a successful update, sign back in to resume saved services.

The machine key lives in a user-private `~/.config/allmachine/machine.json`. Forgetting the registration removes that computer's local copy. Revoke or rotate it under **Home → Machines**. The remote desktop and terminal choices are stored with the machine key, port tunnels in `tunnels.json`, and agent commands, other preferences and mount choices in `preferences.json`. A registration set up from the dashboard also keeps its service settings with the key. Keep secrets out of command arguments and output. A machine set up from a checkout can still use [worker.example.toml](worker.example.toml) with `python3 -m allmachine worker /path/to/worker.toml`, or adapt the [user service](allmachine-worker.service). Run one per machine ID.

### Cancel a job

In the HTTPS dashboard, **Active jobs** shows queued and running jobs across projects and machines, even when they fall outside the recent history limit. Select **Cancel job**, check the job number and machine, then confirm. The button requires both desktop and agent command permissions. Viewers cannot cancel jobs.

A queued job is removed before it can start. For a running job the server saves the request and waits for the assigned machine to check in. **Cancel pending** indicates the machine is offline. The client signals the command’s process group to stop, then forces it to exit if it still runs after five seconds. Detached processes may keep running. Files already changed are not rolled back. The job output remains available under **Jobs** on the home page. The agent API reports canceled jobs as interrupted.

### Any agent on a cloud desktop

Run `allmachine guide` inside the cloud desktop for the current guide. **Guide for any agent** in the Allmachine window shows the one of the desktop's image. The same [SKILL.md](container/allmachine/SKILL.md) is in the desktop user's `~/.agents/skills/allmachine` directory. When Claude Desktop or Hermes is chosen for a desktop, the guide is also installed in that tool's skill directory. Existing user-authored skills are preserved. Other tools can load the Markdown directly. For a tool without automatic discovery, tell it to run `allmachine guide` and `allmachine context` first.

```sh
allmachine context
allmachine list
allmachine run desktop --project "My Game" -- cmake --build build
allmachine run desktop --project "My Game" --wait 0 -- ctest --test-dir build
allmachine status 42
```

Use real machine IDs, project names and returned job numbers. The local tool contacts the running dashboard over a Unix socket restricted to the shared desktop account. Context is a live snapshot of settings, storage, project mappings, machines, reported resources and recent job metadata. It excludes accounts, credentials, command arguments and logs. **Settings → General** controls context access and command submission separately. For commands, everyone allowed under **Shared cloud desktop → Who may open it** must also be allowed under **Agent commands → Who may use them**.

On a cloud desktop's card, open its menu and pick a machine under **Default machine for agent commands** to set that desktop's preferred test machine. Opening a cloud desktop from a work-enabled client also sets this hint, for the default desktop only. The preference is shared by the desktop and lasts while that machine stays connected. Give the agent a specific machine name to override it.

When a signed-in client enables work, it advertises which server storage locations it can mount. The agent can pass a new project to `--project` without manual mounting. The client checks folder access, opens the share if necessary and runs the command in the actual project directory. Use **Folders → Connect folder** to keep a connection across sign-ins. Otherwise a work-triggered mount lasts until sign-out or disconnection. Project changes go straight to shared storage.

Run interactive previews with `--wait 0` and use `allmachine stop ID` to stop the preview before testing on another machine. Wait for the stopped job to end. Capture game-specific screenshots and profiles into the project from the game or test runner so the agent can inspect them. The viewer’s **Save screenshot** button saves a PNG of the entire shared display to the browser’s download location.

A command with no project runs in the client's home. Executables and arguments are sent directly without implicit shell expansion. The runner is noninteractive. Unclaimed commands expire after 30 seconds or when the machine reconnects. The tool normally waits 60 seconds, then returns the job ID if still active. Use `status` for the outcome, exit code and output tail. Only the executable name is recorded in job history. Output is visible to operators and admins. Avoid secrets in commands and output.

### Open a client desktop

Open **Remote desktop → Run checks** to see whether TigerVNC and WebSockets are installed and whether the server allows remote desktop. **Install VNC tools** asks before installation and leaves access disabled. You can install the tools before signing in. The activity log shows recent connection events and errors for this client session.

**Pop!_OS COSMIC** users upgrading from 0.5.5 or earlier should stop agent commands and sharing, save and close mounted files, then use **Updates → Check for updates** and install the client update. Choose **Install VNC tools** again even if TigerVNC was already installed. Select a single display when COSMIC prompts. The client uses a separate per-user copy and leaves the previous helper and system packages intact.

On the first connection, select one display and choose **Always allow** to remember it. Choose **Allow once** to be asked again next time. TigerVNC keeps this choice on the client for this registration. The desktop portal may ask again if the chosen display changes or permission is revoked. To choose another display, choose **Forget display**. The client pauses sharing before asking for confirmation and resumes it if it was active. Forgetting the machine registration also clears its saved display choice. A remembered choice never starts sharing automatically.

The Docker build compiles a modified [TigerVNC 1.16.2](https://github.com/TigerVNC/tigervnc/tree/v1.16.2) for the image architecture. The patch enables RGBA and BGRA negotiation, refreshes the whole frame when PipeWire omits header or damage metadata and keeps the portal response available while TigerVNC reads the user’s display choice. The client gets this optional archive from the original HTTPS update server, checks the architecture, version and SHA-256 digest and runs the helper's version check. The server must have client updates enabled. The archive includes the license, upstream source, changes and build script. Find it alongside the helper under `~/.local/share/allmachine/tools/1.16.2-cosmic2/`. The helper requires compatible Linux runtime libraries.

**Other Wayland desktops** on Pop!_OS and Ubuntu also need a Wayland server. For these sessions on supported Ubuntu-based distributions the client downloads the [TigerVNC 1.16.2 Ubuntu package](https://sourceforge.net/projects/tigervnc/files/stable/1.16.2/), verifies its SHA-256 digest and checks the executable before installing only `~/.local/share/allmachine/tools/w0vncserver`. This works alongside existing X11 packages. The client supports the Ubuntu 24.04 build on amd64 and arm64 for newer releases, and the 22.04 build on amd64. Other distributions use their own package manager. If the desktop does not offer remote input and screen capture, update the desktop and portal packages or use a supported session.

On the registered computer, turn on **Remote desktop → Enable remote desktop** and confirm access. This choice is saved for this registration and dashboard account. Access stops on sign-out or quit and resumes on your next sign-in with that account. The sidebar shows whether the service is running. X11 requires x0vncserver and Wayland requires w0vncserver with a compatible compositor or RemoteDesktop portal. Some releases lack Wayland packages. Grant any desktop permission prompt locally. The existing session must remain open. Agent commands can stay off.

In the HTTPS dashboard, choose **Remote desktop** on the machine's card. Only one viewer connects at a time. Use **View only**, **Full screen** or **Disconnect** in the viewer. Uncheck **Enable remote desktop** or choose **Disable remote desktop** in the tray to remove access and prevent it from resuming. **Settings → General → Open client desktops** grants access to admins by default. All connections go through the Allmachine HTTPS endpoint. The Linux client runs [TigerVNC](https://github.com/TigerVNC/tigervnc) over a private Unix socket with TCP disabled and opens an outbound secure WebSocket. The browser uses [noVNC](https://github.com/novnc/noVNC) from the image. No VNC port or additional proxy configuration is needed when the existing proxy handles WebSockets. The server and TLS-terminating proxies are trusted with screen and input data.

### Client updates

**Updates → Check for updates** contacts the original configured HTTPS update source. Checks remain available while working, including when already up to date. When a newer version is found, choose **Install X.Y.Z**. From 0.6.2 onward the client pauses agent commands and remote desktop before the confirmation prompt. Earlier versions still need to be stopped manually once. Save and close open files before confirming. Shared folders disconnect on restart. The installer checks the version, SHA-256 digest and expected package file list and preserves local settings. Only update from a trusted server. Administrators can disable the code-only feed under **Settings → General**. Existing clients can upgrade in place. Older direct NFS approvals are unused. Select **Connect folder** once for each location. Version 0.5.7 retires named tasks. Old definitions are ignored. Job history and existing role restrictions on agent commands are preserved. Existing system mounts are left alone. If the Qt interface is unavailable following an upgrade, install PySide6 or run the latest ZIP installer once.

By default the dashboard shows the latest 25 jobs with up to 8 KiB of output per job. Keep secrets out of command output. A machine shows as offline after about 20 seconds without a heartbeat. Check the original machine for running processes after a disconnect. When a machine comes back, the unfinished jobs it no longer runs are marked interrupted.

## Updates and recovery

**Update** by pulling the new image and starting the container again:

```sh
docker compose pull
docker compose up -d
```

The manager restarts on the new image and replaces the dashboard with it. Cloud desktops keep running on the image they were created from; choose **Apply image update** on each card when its work is saved, since that recreates the desktop and closes its windows. Cloud apps stay on their image until you stop and start them.

**Back up** before an update: the data folder, the desktop home volumes and the data volumes of cloud apps, with Allmachine stopped, plus a note of the image you were running (`docker inspect allmachine --format '{{.Image}}'`). To go back, start that image again with the saved data folder.

**Stop everything:** `docker compose down` stops the manager only. The dashboard, the desktops and the cloud apps keep running until you stop them:

```sh
docker compose down
docker ps -aq --filter label=lt.allmachine.project=allmachine | xargs -r docker stop
```

Nothing above removes data. The data folder, the home volumes and the volumes of cloud apps stay until you delete them yourself.

**Recovery notes**

- If the dashboard will not start, `docker logs allmachine` gives the reason and the manager keeps trying every 15 seconds.
- If a wrong hostname locks you out, set `PUBLIC_URL` to a working address and run `docker compose up -d`.
- If you lose the only administrator's password, there is no back door: restore the data folder from a backup.
- Run one dashboard per data folder. Never point two installations at the same `/config`.

## The older two-service layout

Installations made before the single-container layout run two Compose services, `allmachine` and `manager`, from an image built in a checkout, with settings in `.env` and `compose.override.yaml` and data in named volumes. [compose.two-service.yaml](compose.two-service.yaml) still describes that layout, and it keeps working: the manager picks the layout by whether a `/config` folder is mapped.

Updating the server from the dashboard and redeploying from a Development desktop work in both layouts.

Differences to keep in mind when reading older notes: settings were in `.env`, storage was attached through `compose.override.yaml`, a GPU was a `devices:` entry on the dashboard service, PC folder mounts used [compose.folders.yaml](compose.folders.yaml), and the build took `DESKTOP_PROFILE` and `APT_PACKAGES` arguments, which no longer exist: every installation now runs the same image and apps are chosen per cloud desktop.

Moving an existing installation to the single-container layout means copying the contents of its named volumes into one data folder. That migration is not automated yet.
