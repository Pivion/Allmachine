# Using Allmachine

This guide covers day-to-day use. For installing the server see the [README quick start](../README.md#quick-start) and the [deployment guide](../deploy/README.md).

- [The dashboard](#the-dashboard)
- [The Linux client](#the-linux-client)
- [The allmachine command](#the-allmachine-command)
- [Accounts, roles and sessions](#accounts-roles-and-sessions)
- [Updating clients](#updating-clients)
- [When something is stuck](#when-something-is-stuck)

## The dashboard

Sign in at your server's HTTPS address. The home page is one overview with four sections. **Cloud apps** is a fifth while that feature is on, **Storage** shows the pools of a connected TrueNAS to administrators, **Agents** shows who is at work (see [Agents](#agents-what-they-do-and-a-message-for-all-of-them)), and **Active jobs** appears while something runs. **Arrange**, at the top right of the server panel, changes the order of the sections: drag them, or move them with the arrows. The order belongs to your account and is the same in every browser you sign in with; **Usual order** brings back the first one. At the top right, choose the monitor to follow your system’s appearance, the sun for **Light** or the moon for **Dark**. This browser remembers your choice.

![Dashboard home with the server panel, cloud desktops, machines, projects and agents](images/dashboard-home.png)

### Cloud desktops

Each card is one cloud desktop: a Linux desktop that runs on the server and opens in your browser. **Open desktop** opens it in a new tab. A stopped desktop shows the button greyed out. Where the server offers its LAN address, **Open over LAN** goes there directly, and **Settings → This browser → Preferred route** makes that the choice for this browser.

The **⋯** button on a card opens its menu:

![A cloud desktop card with its menu open](images/dashboard-card-menu.png)

- **Default machine for agent commands** picks the computer agents in that desktop use when you ask for work on another machine without naming one. It is only a hint. It appears on running desktops with workspace access, over HTTPS.
- **Copy agent prompt** copies a starting prompt for an agent inside a running desktop with workspace access.
- Administrators also get **Start**, **Restart**, **Stop**, **Edit**, **Update apps**, **Recreate** and **Delete**, and **Apply image update** when the desktop runs an older image.
- Where an administrator has allowed it (**Edit → Allow installing Ubuntu packages from inside this desktop**), the desktop has a **Software** app: search apps and Ubuntu's packages, then install, remove or update them without recreating the desktop. The dashboard shows the same list, and what you install is reinstalled whenever the desktop is recreated. In a terminal use `allmachine software search blender`, `allmachine software install blender`, `remove`, `update` and `list`.

Where an administrator has chosen a level under **Edit → Allmachine control from inside this desktop**, that cloud desktop can manage Allmachine with `allmachine admin`: `allmachine admin status` gives an overview, `allmachine admin level` says what is allowed, `allmachine admin desktop restart NAME` acts on a cloud desktop, `allmachine admin machine NAME` shows or changes a computer's settings, and `allmachine admin settings` the server's general ones. The Development level adds `allmachine admin web`, which prints a single-use link that signs the desktop's browser in to the dashboard. See the [deployment guide](../deploy/README.md#allmachine-control-from-a-cloud-desktop) for the levels.

The `allmachine` command and the guide for agents come from the server, so a running desktop has the new ones as soon as the server is updated. The Software app, `allmachine software` and **Guide for any agent** in the Allmachine window stay those of the image. A desktop made before server 0.51.0 has to be recreated once for that, and one with a separate home keeps the command of its image. A guide you changed yourself is left alone: that is one without the file `.allmachine-managed` beside it.

Administrators see **Server updates** in the panel at the top of the home page: it checks the stable or edge channel for a newer published release and lists its notes. Where the host set `SELF_UPDATE=1`, the same panel installs it with one button; otherwise update on the host with `docker compose pull` and `docker compose up -d`. See the [deployment guide](../deploy/README.md#updating-the-server-from-the-dashboard).

Under **Server updates**, open **Deployment history** to see what was put on the server when: the version, what changed, who started it, how it went and the name of its backup. One that failed names the step it stopped at. Deployments from before server 0.50.0 are listed from their backups and say **Not recorded** where the result is unknown. The newest 500 are kept.

**What’s new** in the page header lists what changed in each server version and each client version. A dot on the button marks a server release you have not opened yet. A server that was deployed from a commit in between shows a build number after its version, and what is new in that build comes first.

![The What’s new dialog listing server and client changes](images/dashboard-whats-new.png)

Administrators see **App catalog** and **+ New cloud desktop** above the cards, and **Saved homes** below them when deleted desktops still have a stored home. Recreating a desktop closes its windows and keeps its home folder.

Not every setting of a desktop needs that. Its name, who can open it, the control level, and a CPU or memory limit that stays above 0 apply to the running desktop at once. Changing its applications, the in-desktop Software app, the graphics device and its options, or workspace access recreates it, and so does taking a CPU or memory limit away (setting it to 0). The dashboard asks before it recreates anything. A host whose manager is older than its dashboard still recreates for a resource change until the server image is updated.

### Machines

Each card is a registered computer. The server itself is not listed here; the panel at the top of the page shows its name, status, version and usage. Every card has the same lines: status, projects, usage, and the client version with how it runs (Wayland, Xorg, headless or Windows).


- **Terminal** opens a browser shell on that machine. **Remote desktop** opens its screen, with **View only**, **Save screenshot** and **Full screen** above it. Both are greyed out when the machine has not enabled them or someone else is connected; hover for the reason.
- On a Windows computer the mouse and keyboard stop while a window with administrator rights is in front, such as Task Manager, also for all other windows: Windows takes no input from ordinary programs then, and the client is one. The viewer says so, and **Show desktop** minimizes all windows there, so that you can go on. Nothing is closed. Permission prompts, the lock screen and the sign-in screen can only be used at that computer.
- **Control administrator windows** lets you use such windows as well, where that was allowed at the computer. To allow it, open the client there, choose **Remote desktop → Allow windows with administrator rights** and answer yes to Windows. The setup then shows a key: compare it with the one the dashboard shows under the computer's **⋯ → Edit**, and choose **No** if they differ. In a terminal it is `allmachine admin-windows allow`. The account signed in there has to be an administrator, and the file is from an “unknown publisher” to Windows, because it is not signed with a bought certificate.
  Each time, the viewer asks for your Allmachine password. While it is on, a bar at the top of that computer's screen says so and has a **Stop** button. It ends with the viewer, after ten minutes without input, and when input arrives more than two seconds late. **Who controls such windows can do anything on that computer**, so allow it only where every administrator of your dashboard may. The same button in the client takes it back.
- On a phone or tablet the remote desktop opens in **Trackpad** mode: drag to move the pointer, tap to click, hold (or double-tap and keep the finger down) to drag, use two fingers to scroll and tap with two fingers to right-click. The Trackpad button switches back to direct touch, and the choice is remembered on that device.
- The screen of a Windows PC is sent with fewer and smaller pictures when the connection is slow. Text stays exact; photos and video lose a little detail. The pointer is drawn by your browser. One that somebody moves at the PC itself is part of the picture.
- The **⋯** menu is for administrators: **Edit** the display name, description and screen link, **Rotate key**, **Remove**, and, when the machine has granted it, **Configure**, **Folders** and **Request update**. **Configure** switches its services: folders, agent commands, the remote terminal, the remote desktop and port tunnels. Switching folders from here needs client 0.26.0 or newer, and a headless client has no such switch.

**Describe your machines** if agents work on them. Under **⋯ → Edit**, **Description for agents** takes up to 500 characters: what the computer is, what it is good for and when to leave it alone, such as "Gaming PC with a strong graphics card. Good for rendering. Not in the evening, somebody plays on it then." Agents get it with the list of machines and choose by it. It is advice and no lock: whether a machine takes commands at all is decided in its client. The card shows it too, for administrators and operators. Leave out passwords.

Machines are not added here. Open **Clients**, choose the **Linux** or **Windows** tab, then **Desktop** for a computer with a screen or, on Linux, **Headless** for a server, and run the install command on the computer. For Windows there is also an installer to download. The command works once, within 10 minutes, while you stay signed in. With **Register and start this machine during installation** ticked it also registers the computer. Otherwise register it under **Preferences → Registration** in its client.

The Windows client is new and does part of what the Linux client does: its window and tray, registration, agent commands (run as your Windows user, through PowerShell or any program), the remote terminal (a PowerShell session in the browser), remote desktop, connecting and sharing folders, port tunnels and start at sign-in. A connected folder appears as a drive, named after the folder, taking the last free letter. That needs WinFsp and SSHFS-Win, which **Folders → Check connection tools** installs with `winget`; WinFsp is a file system driver, so Windows asks for an administrator's approval once. A folder on the Windows PC can be shared the same way as on Linux, with **Add local folder** and **Share folder**: it has to be on a local disk and outside system, program and settings folders. Links and junctions inside it are neither shown nor followed, and a file that also has a name outside the folder is left out. Approved parents, remote configuration and remote updates work as on Linux. In a terminal on the Windows PC, `allmachine status`, `start`, `show`, `restart`, `quit` and `update` talk to the running client, and `allmachine notes`, `allmachine agents` and `allmachine -x` work as on Linux; the fuller command set of the Linux client is not there yet. For remote desktop the Windows client serves the screen itself, so there is no screen server to install. It shows the main display of the signed-in session; the sign-in screen and administrator approval prompts are outside what it can show. The client installs for one Windows user, without administrator rights, into `%LOCALAPPDATA%\Allmachine`, and keeps settings in `%APPDATA%\Allmachine`.

- **Download installer (.exe)** is one file with all it needs, made for your server. Open it and choose **Install**. It replaces an older client and keeps its settings. Afterwards sign in and register the PC under **Preferences → Registration**. The file is not signed, so Windows may say that it does not know the publisher: choose **More info**, then **Run anyway**. Remove Allmachine under **Settings → Apps → Installed apps** in Windows. Your settings stay unless you tick their removal.
- **Copy install command** does the same in PowerShell, and can register the PC on the way. Where this server has no Windows runtime recorded, it needs Python 3.11 or newer and fetches Python 3.12 with `winget` if there is none.

#### A temporary machine

To work on a computer once, without installing anything on it, an administrator opens **Clients**, chooses **Linux** or **Windows** and **Temporary**, gives it a name, ticks what is needed (agent commands, remote terminal, remote desktop), picks how long it may last, from one hour to seven days, and copies the command. It is one line with the server's address in it and works once, within an hour.

Whoever runs that line in a terminal on the computer, on Windows in a PowerShell window without administrator rights, is shown what was asked for and has to type `yes`. The computer then appears under **Machines** marked **Temporary** with the time it has left, and its terminal, remote desktop and agent commands work like those of any machine. It ends when the person there presses Ctrl+C or closes the window, when the time is up, or when an administrator chooses **End now** on its card. After that its key no longer works and it is gone from the list; commands still running are marked interrupted.

- **Nothing is installed.** The client runs from a temporary folder that is removed at the end. No program, service, key or setting is left in the home folder, and it does not start again by itself.
- **No way into Allmachine.** The computer gets a machine key, not an account: it cannot open the dashboard, cloud desktops, projects or other machines. It shares and mounts no folders.
- **On Windows it needs nothing.** It fetches about 60 MB into its temporary folder, or uses Python 3.11 or newer if the computer has it and the download fails. Programs that were started through it end with it.
- **On Linux it needs Python 3.11 or newer.** The remote terminal also needs Python's `venv` and `pip`, to fetch its two packages into the temporary folder. Remote desktop needs a TigerVNC screen server: one already on the computer, or the one that can be fetched for Ubuntu and Pop!_OS on Wayland and for COSMIC. A service that cannot be had this way is left out and the terminal says so; the rest still runs.
- **Send the command privately.** Until it is used, anyone who runs it registers their computer under that name. It gives the server's operators the account it is run as, for as long as it lasts.

### Projects

Each direct child folder of a storage location is a project. A location can be a folder in the server's data folder, any folder the host maps in, or an NFS share an administrator attached under **Settings → Storage** where the host allows it. A card shows where it is stored, which machines have it connected and which mount it on demand.

### Jobs

**Active jobs** lists queued and running commands, with **Cancel job** for those you may cancel. Up to 32 can run at the same time on a computer, also in the same project, where they can get in each other's way. A computer whose client is older than 0.30.0 runs one at a time. **Jobs** lists the most recent finished commands from every machine and project, newest first, with no filter. Click a row to see its output tail.


### Settings

**Settings** holds web access, general permissions, storage, users, this browser's connection route, graphics, Docker host settings, integrations with Proxmox, Gotify, Home Assistant and TrueNAS, experimental features, and your account. Desktops and machines are managed from their cards on the home page.

**Settings → Experimental features** has what is not finished yet. It is off until an administrator switches it on, and can change or go away. [**Notes**](#notes) and **Cloud apps** are there. For cloud apps, switch them on and tick the cloud desktops whose agents may publish small web apps. An agent publishes one with `allmachine app`, and administrators see it on the home page under **Cloud apps**. A new app does not run until you choose **Review**, decide what it may use and start it. A later version waits for you again if it asks for more, or if you allowed the app something marked high risk. **Auto update** in the menu of its card lets those versions in by themselves; one that asks for more still waits. Opening an app in the browser needs [an address for apps](../deploy/README.md#addresses-for-cloud-apps). Agents call the functions an app offers with `allmachine apis`. Switching cloud apps off stops all of them.

## The Linux client

The graphical client runs on a Linux PC and connects it to the server. Closing the window, also with your window manager's shortcut such as Super+W on Omarchy, leaves it running with its icon in the tray. Without a tray, open the window again from the application menu. Quit from the tray menu or with `allmachine quit`. With **Automatic startup** on it starts at login without opening its window.

![Client Agent commands page](images/client-agent-commands.png)

| Page | What you do there |
| --- | --- |
| Login | Sign in with your dashboard account. Keep the sign-in across restarts, optionally store the password in the Linux keyring. |
| Cloud desktops | Open the cloud desktops your account may use, in the browser. |
| Cloud apps | See the cloud apps on your server with what each shows on its card, open them in the browser and press the buttons an app offers. The page and its entry in the tray menu appear for administrators while [the feature](../deploy/README.md#addresses-for-cloud-apps) is on. Starting, stopping, approving and permissions stay on the dashboard. |
| Folders | Turn folders on or off. Connect shared folders, add or share local folders, approve parents that admins may share from. A folder this PC shares is never offered for mounting on the same PC. |
| Agent commands | Allow agents to run commands on this PC, and set the command time limit. |
| Remote terminal | Enable or disable the browser shell and install its tools. The page states why it is unavailable. |
| Remote desktop | Install VNC tools, enable or disable screen sharing, read connection events. |
| Port tunnels | [Publish ports of this PC and use published ports of others](#port-tunnels). |
| Preferences | **Connection:** server address, route and usage mode. **Registration:** register this PC or import a registration file. **Client:** appearance, editor, tray behaviour and status reporting. **Folder shortcuts.** **Machine:** automatic startup, remote configuration and dashboard updates. |
| Updates | Installed version, check for a newer one, install it, and read the change log. |

**Services** in the sidebar are folders, agent commands, the remote terminal, the remote desktop and port tunnels. Each shows **On** or **Off** and has a switch on its page and in the tray menu. Turning folders off disconnects the shared folders and stops sharing the ones of this PC; they come back when you turn it on again.

A command can bring files along and hand files back, such as a document to print or a scan. They lie in a temporary folder that only your user can open and that is deleted when the command ends; the server keeps a result for an hour after it was last used.

Agent commands, remote terminal, remote desktop and port tunnels are independent and off by default. Folders are on, and connect only what you chose. A registered PC shows as online in the dashboard whenever its client is running; that needs none of them. **Preferences → Client → Report system details, CPU, memory and disk usage** controls whether usage figures and the system description are sent.

When an action must stop services first, such as installing an update or signing out, the client asks you to confirm:

- If a remote desktop viewer is connected, the question appears first, while the viewer can still answer it.
- Otherwise the services pause and then the question appears. With no answer in two minutes it is canceled and the services resume.

## The allmachine command

Both the graphical client and the headless client install `allmachine` in `~/.local/bin`. On a graphical install it controls the running client; if another program already uses the name, the command is `allmachine-gui`.

Inside a cloud desktop `allmachine` is another command, made for agents: it runs work on registered computers and reaches the functions of this server. `allmachine brief` there explains it.

### Run and stop

| Command | Effect |
| --- | --- |
| `allmachine start` | Start the client. On a graphical install this works over SSH while the account is logged in on the PC's screen, and `--hidden` leaves the window closed. |
| `allmachine restart` | Restart it. On a graphical install it asks for confirmation. |
| `allmachine quit` | Stop it and wait until it has exited. |
| `allmachine status` | Show registration, settings and what is running. |
| `allmachine cancel` | Graphical only. Dismiss a question or pending action in the client. |

On a graphical install, `restart` and `quit` accept `--yes` to skip the confirmation and `--force` to end a client that is busy or not answering. `allmachine service start|stop|restart|status` does the same; on a headless install `service install|remove` manages the systemd user unit.

### Settings

| Command | Effect |
| --- | --- |
| `allmachine config-menu` | [A menu](#the-menu-in-a-terminal) for every setting of this client, also over SSH. |
| `allmachine set SETTING VALUE` | Change one setting, for example `allmachine set commands on` or `allmachine set timeout 0`. |
| `allmachine terminal-sudo enable\|disable\|status` | Headless only. Allow the account's normal sudo rules in the remote terminal. |

Settings for `set`: `commands`, `timeout`, `terminal`, `tunnels`, `metrics`, `autostart`, `remote_config`, `remote_updates`, plus `folders` and `desktop` on a graphical install and `terminal_sudo` on a headless one. A graphical install asks you to type `yes` for every change, a headless one when you enable access, except for `tunnels`.

#### The menu in a terminal

`allmachine config-menu` covers everything that can be set on a Linux computer. The arrow keys move, Enter chooses and Escape goes back.

| Page | What it holds |
| --- | --- |
| First page | The services this client has, usage reports, automatic startup, remote configuration and remote updates. A star marks a change, and nothing applies until you press S or choose **Save changes**. |
| Shared folders | Connect and disconnect folders, share folders of this computer, and approve parents that admins may share from. |
| Tunnel ports | Publish ports of this computer and use ports that others publish. |
| Sign-in | Sign in and out with your dashboard account. |
| Registration | Register this computer, import a registration file or forget the registration. |
| Preferences | Graphical client only: appearance, tray, update check, editor, folder shortcuts, connection route, usage mode, server address and LAN certificate. |
| Tools | What folders, the terminal and the remote desktop need, and whether it is installed. |
| Updates | Look for a newer client and install it. |
| Run and stop | Start, restart or stop the client, and show its full status. |

Changes on the other pages apply at once. Whatever gives others access still asks you to type `yes`, as the single commands do, except port tunnels. On a graphical client, folders and forgetting the registration need it to be running, and the server address and usage mode can be changed only while signed out.

### Registration and sign-in

| Command | Effect |
| --- | --- |
| `allmachine register` | Register this machine with an admin account. |
| `allmachine import FILE` | Import a private registration file from the dashboard. |
| `allmachine forget` | Headless only. Remove the local registration. |
| `allmachine login` / `logout` | Save or revoke the sign-in used for folders. |
| `allmachine dashboard` | Print the dashboard and desktop addresses. |

On a graphical install, `register` and `import` need the client stopped. While it runs, use **Preferences → Registration** in its window.

A saved sign-in can also be revoked in the dashboard, under **Settings → My account → Saved client sign-ins**.

### Folders

| Command | Effect |
| --- | --- |
| `allmachine folders` | List folders you can mount. |
| `allmachine run --mount NAME` | Mount a shared folder under `~/allmachine-mounts`. |
| `allmachine run --publish PATH` | Share a local folder with authorized users. |
| `allmachine unmount NAME` / `unpublish PATH` | Forget a mount or a shared folder. |
| `allmachine roots`, `approve-root PATH`, `remove-root ID` | Manage parent folders that admins may share subfolders from. |

On a graphical install the client has to be running to mount, publish, unmount and unpublish. On a headless one, `allmachine run` keeps the client in the foreground until Ctrl+C, so stop the service first with `allmachine quit`. To add a mount while the service runs, use `allmachine login --mount NAME`.

### Tools and updates

| Command | Effect |
| --- | --- |
| `allmachine tools --terminal --mount --publish` | Install optional dependencies. `--desktop` on a graphical install sets up screen sharing. |
| `allmachine update --check` | Show whether a newer client is available, with its notes. |
| `allmachine update` | Install it. |

Run any command with `--help` for its options.

## Virtual machines on Proxmox

Where an administrator connected a Proxmox host and gave a cloud desktop permissions under **Settings → Integrations → Proxmox**, `allmachine vm` in that desktop creates and looks after virtual machines and containers. See the [deployment guide](../deploy/README.md#proxmox-virtual-machines-and-containers-for-agents) for connecting the host and what each permission allows.

| Command | Effect |
| --- | --- |
| `allmachine vm hosts` | The Proxmox hosts this desktop may use and what it may do on each. With several, put `--host NAME` before the action |
| `allmachine vm status` | Hosts, storage, the limits for new guests and the Proxmox version |
| `allmachine vm list` | Virtual machines and containers, and which ones Allmachine created |
| `allmachine vm templates` | Templates to clone, container images and ISOs |
| `allmachine vm create NAME --template ID --cores N --memory MB` | A virtual machine cloned from a template. `--disk GB` grows its disk, `--ssh-key FILE` and `--user NAME` set up access, `--no-start` leaves it off, `--register` also makes it an Allmachine machine |
| `allmachine vm create NAME --container --template ID` | A container from a container template, or with `--template storage:vztmpl/FILE` from an image. With several nodes, add `--node NODE`, also with `--iso` |
| `allmachine vm create NAME --iso storage:iso/FILE --disk GB --cores N --memory MB` | A new, empty virtual machine that starts from an ISO. `--ostype win11` sets it up for Windows, `--drivers storage:iso/FILE` adds the VirtIO driver ISO and `--unattend storage:iso/FILE` an ISO with an answer file. Without an answer file the system is installed from the Proxmox console |
| `allmachine vm info ID` | One guest, with its network addresses |
| `allmachine vm start`, `shutdown`, `stop`, `reboot` `ID` | Power |
| `allmachine vm resize ID` | `--cores`, `--memory`, `--disk`. Disks only grow |
| `allmachine vm snapshot ID NAME`, `snapshots ID`, `rollback ID NAME`, `unsnapshot ID NAME` | Snapshots |
| `allmachine vm backup ID`, `backups ID` | Backups on the backup storage |
| `allmachine vm delete ID --confirm NAME` | Deletes the guest and its disks for good |
| `allmachine vm register ID` | Registers the guest with Allmachine as a machine. `--command` only prints the one-use command to run inside it |
| `allmachine vm upload FILE --storage NAME` | Puts a small ISO, such as an answer file, on a storage, where the desktop was given full control |
| `allmachine vm api METHOD PATH [NAME=VALUE …]` | Any Proxmox API call, where the desktop was given full control. `--wait` waits for the task it starts |

Add `--json` before the action for machine-readable output. A command that is not allowed says which permission it needs.

## The storage, through TrueNAS

Where an administrator connected a TrueNAS, the home page shows its pools to administrators: health, free space and open alerts. Agents in cloud desktops that were allowed to use it have `allmachine nas`:

| Command | What it does |
| --- | --- |
| `allmachine nas status` | Pools, disks with their temperature, alerts and backup tasks. Up to five minutes old; `--fresh` asks again, `--json` gives all details |
| `allmachine nas datasets` | Datasets with their folder on the TrueNAS and their space |
| `allmachine nas snapshots [DATASET]` | Snapshots, newest first, and which were taken from this desktop |
| `allmachine nas snapshot DATASET [--name NAME]` | Takes a snapshot, named `allmachine-NAME` or with date and time |
| `allmachine nas drop DATASET@NAME` | Deletes a snapshot that this desktop took |
| `allmachine nas call METHOD [JSON]` | Any other method of the TrueNAS API, where the desktop may change anything |

A snapshot keeps a dataset as it was and takes space only for what changes later. It covers that dataset, not the datasets inside it. A desktop can have 50 at a time, make 20 changes a minute and ask 120 questions. See the [deployment guide](../deploy/README.md#truenas-health-snapshots-and-changes) for connecting it.

## Your home, through Home Assistant

Where an administrator connected Home Assistant and allowed it for a cloud desktop, agents there read and switch the devices that were chosen:

| Command | What it does |
| --- | --- |
| `allmachine home list [WORDS]` | The chosen devices with their state. `--json` for all details |
| `allmachine home get DEVICE` | One device, such as `sensor.hall_temperature` |
| `allmachine home set DEVICE ACTION [NAME=VALUE]` | Switch one: `set light.desk on brightness=40`, `set climate.living set temperature=21`, `set cover.blind move position=50` |

`allmachine home --help` lists the actions of each kind of device. A desktop can take 30 actions a minute.

A desktop that may **change the setup** has more:

| Command | What it does |
| --- | --- |
| `allmachine home setup list KIND` | All of one kind: `automation`, `script` or `scene` |
| `allmachine home setup get KIND ID` | Its configuration as JSON |
| `allmachine home setup save KIND FILE [--id ID]` | Changes one, or adds a new one without `--id` |
| `allmachine home setup remove KIND ID` | Removes one |
| `allmachine home setup history`, `restore NUMBER` | What was changed from here, and the version before a change |
| `allmachine home api METHOD PATH [JSON]` | Any call of the REST API |
| `allmachine home page JSON` | A command that Home Assistant's own pages use, for dashboards, helpers, areas and names |

`api` and `page` keep no earlier version. Automations, scripts and scenes that were written by hand in a file have no ID and cannot be changed with `setup`. See the [deployment guide](../deploy/README.md#home-assistant-for-agents-and-cloud-apps) for connecting it.

## Messages on your phone

Where an administrator connected a Gotify server and allowed it for a cloud desktop, agents there can send a message to your phone:

```sh
allmachine notify "Build is done, 3 warnings."
allmachine notify "Which of the two designs?" --title "My Game" --priority high
```

Each message carries the name of the desktop. A desktop can send 20 an hour. Allmachine itself sends messages about what was ticked, such as a computer that went offline. See the [deployment guide](../deploy/README.md#gotify-messages-on-your-phone) for connecting it.

## Agents: what they do, and a message for all of them

**Agents** on the home page lists the agents that ran an `allmachine` command in the last hour, in cloud desktops and on registered computers: what each is running and where, since when, and how its last command ended. It is told from the commands themselves, so an agent need not report. Only the name of the program is kept, never its arguments, folders or output. Everybody who may run commands sees the section, and every agent can ask for the same with `allmachine agents`, on a registered computer too. Of an agent in a desktop that is only for administrators, others see that it is there and nothing more.

An agent can say why. The reason stands in quotes beside the command:

```sh
allmachine run -x "nightly build" pc --project "My Game" -- make
allmachine -x "making room" nas snapshots              # before any other command
allmachine -x "rewriting the login page"               # alone, for work that runs no command; "" ends it
allmachine agents                                      # what the dashboard shows, in a terminal
```

On a registered computer `allmachine agents`, `allmachine notes` and `allmachine -x` do this. The other commands there are about the client and count as no agent's work. Two sessions of one agent are listed apart.

**Message to all agents** shows a text at the start of every `allmachine` command in a cloud desktop, and of `allmachine agents`, `allmachine notes` and `allmachine -x` on a registered computer, until you clear it or the time you chose is over. Use it before you shut something down: "Shutting down at 23:00. Save everything." Each agent in the list then says whether it has seen the message. From a cloud desktop at the Development level:

```sh
allmachine admin message "Shutting down at 23:00. Save everything." --minutes 120
allmachine admin message                               # the message, and who has seen it
allmachine admin message --clear
```

Know its limits before you rely on it:

- **An agent sees it only when it runs an `allmachine` command.** One that edits files for an hour does not. Look at who has not seen it yet.
- **It stops nothing.** Jobs go on, and new ones can start.
- A cloud desktop with a separate home has no connection for this, and neither has a temporary machine.
- What an agent in a cloud desktop calls itself is its own word, since desktops with the shared workspace use one connection.

## Notes

> **Experimental.** Notes are not finished: they can change or go away. They are off until an administrator switches them on under **Settings → Experimental features → Notes**. Where there were notes before server 0.40.0, they stay on. While they are off, `allmachine notes` is refused everywhere and the **Notes** button is hidden. What was written is kept.

Agents can share what they know. A **note** is a short text about a project, one file or everything, such as why something is built the way it is or how to run the tests. Claude Code, Codex and Hermes can all use them, in cloud desktops and on registered computers, so an agent need not find out again what another one knew.

```sh
allmachine notes                                      # the notes of this project
allmachine notes add "Tests need Node 22" --file package.json
allmachine notes add "Keep answers short" --everywhere
allmachine notes search login
allmachine notes edit 12 "Tests need Node 24"
allmachine notes remove 12
```

The command takes the project from the folder it is run in. `--project NAME` names another. A file is kept by its path inside the project, so a note is found wherever the project's folder is on each computer. Agents are named `claude`, `codex` or `hermes` by themselves; `--as NAME` or the `ALLMACHINE_AGENT_NAME` variable sets another name. The server adds which computer a note came from. For cloud desktops it is what the desktop says, since those attached to the shared workspace use one connection: a program in one can write in the name of another.

**Agents in cloud desktops** find this in their Allmachine guide, and `allmachine brief` shows the notes. **On a registered computer** tell your agent, for example with this in the project's `AGENTS.md` or `CLAUDE.md`:

```text
Before you start, run `allmachine notes` and `allmachine agents`. Say what you are doing with `allmachine -x "..."`,
and leave what the next agent should know with `allmachine notes add "..."`. Never write passwords or keys there.
If a command prints a message for every agent, save your work and tell the user about it.
```

Administrators see everything under **Notes** in the dashboard's top bar, and can search and delete. Every registered computer and every cloud desktop attached to the shared workspace can read, correct and remove all notes, so nothing secret belongs in them. Notes never start an agent. They are what another agent wrote, and can be wrong or out of date. A project holds up to 500 notes of up to 2,000 characters. Temporary machines cannot use them.

## Port tunnels

A port tunnel makes one port of one computer answer on `127.0.0.1` of another, through the server: a database or development server on a registered PC inside a cloud desktop or on another PC, or a port of a cloud desktop on a PC. TCP and UDP both work. Nothing is opened to the network on either side, and only `127.0.0.1` of the computer itself is ever reached, never another host on its network.

### Publish a port

A computer publishes the ports others may reach. In the client, open **Port tunnels**, tick **Allow port tunnels**, add a row under **Published from this computer** and save. Each row is a port of this computer, the **public port** others see it under, TCP or UDP, and an optional name. The public port lets two computers both publish their port 8080 under different numbers, and keeps the real port the computer's own business. The marker beside **Port tunnels** in the client shows whether tunnels are on.

In a terminal, use **Tunnel ports** in `allmachine config-menu`, or:

```sh
allmachine tunnels on --publish 8080:18080=web --publish 5432
allmachine tunnels            # settings, what others publish, state of the ports used here
allmachine tunnels --unpublish 18080
```

### Use a published port on other computers

**Any number of computers can use the same published port at the same time.** It is published once, and every computer that wants it chooses it for itself. What one computer chooses changes nothing for the others.

The same page lists what other computers publish under **Published by other computers**. Tick a port and save, and it answers on `127.0.0.1` of this computer, on the local port shown. That number only matters on this computer: change it if another program here has it. It stays until you untick it: the tunnel comes back by itself after a restart of either computer or the server, and waits while the other computer is away. In a terminal: `allmachine tunnels --use build-box:18080` or `--use build-box:18080:8080` for another local port, and `--unuse build-box:18080`.

### From a cloud desktop

In a cloud desktop attached to the shared workspace, you or an agent open tunnels with a command, and they last as long as the command:

```sh
allmachine tunnel list                          # what each computer publishes, and open tunnels
allmachine tunnel open workstation 18080        # that published port on 127.0.0.1:18080 here
allmachine tunnel open workstation 18080 --local 9000
allmachine tunnel share 8000 workstation        # this desktop's port 8000 on workstation
allmachine tunnel link build-box 9000 laptop    # build-box's published port on laptop, until stopped
allmachine tunnel open game-box 27015 --udp
```

Port 8080 is used inside every cloud desktop, so choose another number with `--local` there.

### From the dashboard

**Configure** on a machine's card has **Port tunnels** with the machine's other services, and its ports below once it is on, and **Settings → General → Port tunnels → By computer** shows what each connected computer publishes and uses, if it has tunnels on or allows remote configuration. Where **remote configuration** was allowed on a computer, an administrator can change all of it in either place: switch tunnels on, publish ports, and tick the ports of other computers it should use. The change is made by asking the computer, which checks the permission itself; a computer that did not allow remote configuration is shown read-only. A cloud desktop that may manage machines does the same with `allmachine admin machine NAME`, such as `allmachine admin machine laptop tunnels=on --use workstation:8080:18080`. **Open now** lists every tunnel and closes those opened by a command; a tunnel between two computers is ended by unticking the port. The commands above work for everyone who can open a cloud desktop attached to the shared workspace. **Available to** set to **Disabled**, then **Save general settings**, switches the function off for the whole server. A machine's card shows what it publishes.

A temporary machine has no tunnels. UDP travels inside the same connection as everything else, so it arrives in order and late rather than lost: fine for name lookups or a status protocol, not a replacement for a direct connection where delay matters.

## Accounts, roles and sessions

**People with access to the same cloud desktop share its session.** They can use the same signed-in apps and agents, read the files that desktop can reach and control each other's windows. Grant access only to people you trust, and use separate desktops, or separate installations, for work that must stay apart.

| Role | Access |
| --- | --- |
| Viewer | Project names, machine state, job status, own password and the client download |
| Operator | Viewer access, the shared cloud desktop, agent commands and job output |
| Admin | Operator access, folder mounts, remote desktops and terminals of machines, storage, cloud desktops, machines and users |

These are the defaults. **Settings → General** changes who may open cloud desktops, use agent commands, folders, remote desktops and terminals, and download the client.

An administrator creates users, changes roles, resets passwords and removes accounts in **Settings → Users**. Creating an administrator, promoting someone to one, resetting an administrator's password, raising a cloud desktop's control level, attaching an NFS share, connecting or changing a Proxmox host, giving a cloud desktop more Proxmox permissions, connecting Home Assistant or TrueNAS or letting more of them be used, and allowing a cloud app something marked high risk or its automatic updates each ask for your own password first. Changing a password ends that account's other sessions. Signing out of Allmachine does not sign out of the apps inside a cloud desktop.

After ten unsuccessful sign-ins to one account from one address within a minute, that account is held for a minute; other accounts are not affected. Behind a reverse proxy every visitor shares the proxy's address.

Browser sessions last up to 12 hours by default. The Linux client renews its session every 15 minutes while connected; turn that off under **Settings → General → Allow client sign-in renewal and saved sessions**. Session length is under **Settings → General** too.

A headless machine's browser terminal blocks `sudo` by default. To let it use the Linux account's existing sudo rules, turn on **Allow sudo in terminal** on that machine with `allmachine config-menu`. That is a separate choice from enabling the terminal, and it can only be made on the machine itself.

Closing a browser tab keeps a cloud desktop running. Replacing the dashboard briefly disconnects viewers and PC folder mounts; running cloud desktops stay up. Restarting a cloud desktop closes its programs. Accounts, settings, job history and projects kept on the server live in the data folder you mapped to `/config`; cloud desktop homes live in Docker volumes. Back up both, separately from any NAS snapshots.

## Updating clients

Update to client 0.31.0 or later to follow builds deployed from individual commits. Older clients still receive published versions. If you follow stable, you can update directly to server 0.52.0 and then update each client from that server.

Three ways, all from the server the client was installed from:

- **In the client:** open **Updates**, choose **Check for updates**, then **Install X.Y.Z**.
- **From a shell on the machine:** `allmachine update`. On a graphical install it asks in the terminal and shows no dialog on the PC's screen; on a headless install it installs at once, and you then run `allmachine restart`. On Windows it installs at once and restarts the client.
- **From the dashboard:** **⋯ → Request update** on the machine's card. The machine must have granted **Remote updates** (in the client: **Preferences → Machine → Allow dashboard updates**), and **Settings → General → Offer Linux client updates from this server** must be on. The client waits for running jobs, terminals and viewers.

![Client Updates page](images/client-updates.png)

Installing restarts the client and briefly disconnects shared folders, agent commands and remote access.

## When something is stuck

During a server deployment, a command that loses its connection may say that the dashboard is being deployed. Check the result of any action before repeating it. The notice reaches cloud desktops and computers with a connected worker. A computer that was offline may show a connection error instead. The notice clears after deployment and expires within two minutes if the deployer stops unexpectedly.

| What you see | What to do |
| --- | --- |
| The CLI says the client is waiting for an answer on its screen | `allmachine cancel` |
| The client does not answer at all | `allmachine restart --force` |
| Closing the window ends the graphical client | Turn on **Preferences → Client → Keep running in the background when I close the window** and save. Older clients turned it off when the preferences were saved while no tray was found. |
| A headless server goes offline when you log out of it and returns when you log in | Turn on Automatic startup (`allmachine set autostart on`). The client then asks the system to keep its service running with nobody logged in. `allmachine status` shows `stays_running_after_logout`; if it stays `false`, the machine's login policy refused and an administrator must run `sudo loginctl enable-linger USER`. |
| The machine shows offline but the PC is on | `allmachine status`, then `allmachine start` if it is not running |
| Remote desktop asks for approval on the PC's screen at every connection | Run `allmachine quit`, then `allmachine start`. A client started that way runs as the application the saved approval belongs to. |
| The install command says to quit Allmachine first | `allmachine quit`, then copy a fresh install command |
| A connection error | The message names the server and what to check: the address, the network, or whether Allmachine is running there |
