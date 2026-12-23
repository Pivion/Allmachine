# Using Allmachine

This guide covers day-to-day use. For installing the server see the [README quick start](../README.md#quick-start) and the [deployment guide](../deploy/README.md).

- [The dashboard](#the-dashboard)
- [The Linux client](#the-linux-client)
- [The allmachine command](#the-allmachine-command)
- [Accounts, roles and sessions](#accounts-roles-and-sessions)
- [Updating clients](#updating-clients)
- [When something is stuck](#when-something-is-stuck)

## The dashboard

Sign in at your server's HTTPS address. The home page is one overview with four sections.

![Dashboard home with the server panel, cloud desktops, machines and projects](images/dashboard-home.jpg)

### Cloud desktops

Each card is one cloud desktop: a Linux desktop that runs on the server and opens in your browser. **Open desktop** opens it in a new tab. A stopped desktop shows the button greyed out.

The **⋯** button on a card opens its menu:

![A cloud desktop card with its menu open](images/dashboard-card-menu.png)

- **Default machine for agent commands** picks the computer agents in that desktop use when you ask for work on another machine without naming one. It is only a hint. It appears on desktops with workspace access, over HTTPS.
- **Copy agent prompt** copies a starting prompt for an agent inside the desktop.
- Administrators also get **Start**, **Restart**, **Stop**, **Edit**, **Update apps**, **Recreate** and **Delete**, and **Apply image update** when the desktop runs an older image.
- Where an administrator has allowed it (**Edit → Allow installing Ubuntu packages from inside this desktop**), the desktop has a **Software** app: search apps and Ubuntu's packages, then install, remove or update them without recreating the desktop. The dashboard shows the same list, and what you install is reinstalled whenever the desktop is recreated. In a terminal use `allmachine software search blender`, `allmachine software install blender`, `remove`, `update` and `list`.

Where an administrator has chosen a level under **Edit → Allmachine control from inside this desktop**, that cloud desktop can manage Allmachine with `allmachine admin`: `allmachine admin status` gives an overview, `allmachine admin level` says what is allowed, and `allmachine admin desktop restart NAME` acts on a cloud desktop. The Development level adds `allmachine admin web`, which prints a single-use link that signs the desktop's browser in to the dashboard. See the [deployment guide](../deploy/README.md#allmachine-control-from-a-cloud-desktop) for the levels.

Administrators see **Server updates** in the panel at the top of the home page: it checks the stable or edge channel for a newer published release and lists its notes. Where the host set `SELF_UPDATE=1`, the same panel installs it with one button; otherwise update on the host with `docker compose pull` and `docker compose up -d`. See the [deployment guide](../deploy/README.md#updating-the-server-from-the-dashboard).

**What’s new** in the page header lists what changed in each server version and each client version. A dot on the button marks a server release you have not opened yet.

![The What’s new dialog listing server and client changes](images/dashboard-whats-new.png)

Administrators see **App catalog** and **+ New cloud desktop** above the cards, and **Saved homes** below them when deleted desktops still have a stored home. Recreating a desktop closes its windows and keeps its home folder.

Not every setting of a desktop needs that. Its name, who can open it, the control level, chat responders, and a CPU or memory limit that stays above 0 apply to the running desktop at once. Changing its applications, the in-desktop Software app, the graphics device and its options, or workspace access recreates it, and so does taking a CPU or memory limit away (setting it to 0). The dashboard asks before it recreates anything. A host whose manager is older than its dashboard still recreates for a resource change until the server image is updated.

### Machines

Each card is a registered computer. The server itself is not listed here; the panel at the top of the page shows its name, status, version and usage. Every card has the same lines: status, projects, usage, and the client version with how it runs (Wayland, Xorg or headless).


- **Terminal** opens a browser shell on that machine. **Remote desktop** opens its screen. Both are greyed out when the machine has not enabled them or someone else is connected; hover for the reason.
- On a phone or tablet the remote desktop opens in **Trackpad** mode: drag to move the pointer, tap to click, hold (or double-tap and keep the finger down) to drag, use two fingers to scroll and tap with two fingers to right-click. The Trackpad button switches back to direct touch, and the choice is remembered on that device.
- The **⋯** menu is for administrators: **Edit** the display name and screen link, **Rotate key**, **Remove**, and, when the machine has granted it, **Configure**, **Folders** and **Request update**.

Machines are not added here. Open **Integrations**, pick **Wayland or Xorg**, **Headless** or **Windows** and run the install command on the computer, or register it under **Preferences → Registration** in its client.

The Windows client is new and does part of what the Linux client does: its window and tray, registration, agent commands (run as your Windows user, through PowerShell or any program), the remote terminal (a PowerShell session in the browser), remote desktop, connecting shared folders and start at sign-in. A connected folder appears as a drive, named after the folder, taking the last free letter. That needs WinFsp and SSHFS-Win, which **Folders → Check connection tools** installs with `winget`; WinFsp is a file system driver, so Windows asks for an administrator's approval once. A folder on the Windows PC can be shared the same way as on Linux, with **Add local folder** and **Share folder**: it has to be on a local disk and outside system, program and settings folders. Links and junctions inside it are neither shown nor followed, and a file that also has a name outside the folder is left out. Approved parents, remote configuration and remote updates work as on Linux. In a terminal on the Windows PC, `allmachine status`, `start`, `show`, `restart`, `quit` and `update` talk to the running client; the fuller command set of the Linux client is not there yet. For remote desktop the Windows client serves the screen itself, so there is no screen server to install. It shows the main display of the signed-in session; the sign-in screen and administrator approval prompts are outside what it can show. The **Windows** install command is pasted into PowerShell; it installs for that user only, without administrator rights, into `%LOCALAPPDATA%\Allmachine` with a Python environment of its own, and keeps settings in `%APPDATA%\Allmachine`. It needs Python 3.11 or newer and fetches Python 3.12 with `winget` if there is none.

#### A temporary machine

To work on a computer once, without installing anything on it, an administrator opens **Integrations → Temporary**, gives it a name, ticks what is needed (agent commands, remote terminal, remote desktop), picks how long it may last, from one hour to seven days, and copies the command. It is one line with the server's address in it and works once, within an hour.

Whoever runs that line in a terminal on the computer is shown what was asked for and has to type `yes`. The computer then appears under **Machines** marked **Temporary** with the time it has left, and its terminal, remote desktop and agent commands work like those of any machine. It ends when the person there presses Ctrl+C or closes the terminal, when the time is up, or when an administrator chooses **End now** on its card. After that its key no longer works and it is gone from the list; commands still running are marked interrupted.

- **Nothing is installed.** The client runs from a temporary folder that is removed at the end. No program, service, key or setting is left in the home folder, and it does not start again by itself.
- **No way into Allmachine.** The computer gets a machine key, not an account: it cannot open the dashboard, cloud desktops, projects or other machines. It shares and mounts no folders.
- **It needs Python 3.11 or newer.** The remote terminal also needs Python's `venv` and `pip`, to fetch its two packages into the temporary folder. Remote desktop needs a TigerVNC screen server: one already on the computer, or the one that can be fetched for Ubuntu and Pop!_OS on Wayland and for COSMIC. A service that cannot be had this way is left out and the terminal says so; the rest still runs.
- **Send the command privately.** Until it is used, anyone who runs it registers their computer under that name. It gives the server's operators the Linux account it is run as, for as long as it lasts.

### Projects

Each direct child folder of a storage location is a project. A location can be a folder in the server's data folder, any folder the host maps in, or an NFS share an administrator attached under **Settings → Storage** where the host allows it. A card shows where it is stored, which machines have it connected and which mount it on demand.

### Jobs

**Active jobs** lists queued and running commands, with **Cancel job** for those you may cancel. **Jobs** lists the most recent finished commands from every machine and project, newest first, with no filter. Click a row to see its output tail.


### Settings

**Settings** holds web access, general permissions, storage, users, this browser's connection route, graphics, Docker host settings, integrations such as Proxmox, and your account. Desktops and machines are managed from their cards on the home page.

## The Linux client

The graphical client runs on a Linux PC and connects it to the server. Closing the window keeps it running in the tray; quit from the tray menu or with `allmachine quit`.

![Client Agent commands page](images/client-agent-commands.png)

| Page | What you do there |
| --- | --- |
| Login | Sign in with your dashboard account. Keep the sign-in across restarts, optionally store the password in the Linux keyring. |
| Folders | Connect shared folders, add or share local folders, approve parents that admins may share from. A folder this PC shares is never offered for mounting on the same PC. |
| Cloud desktops | Open the cloud desktops your account may use, in the browser. |
| Remote desktop | Install VNC tools, enable or disable screen sharing, read connection events. |
| Remote terminal | Enable or disable the browser shell and install its tools. The page states why it is unavailable. |
| Agent commands | Allow agents to run commands on this PC, and set the command time limit. |
| Preferences | **Connection:** server address, route and usage mode. **Registration:** register this PC or import a registration file. **Client:** appearance, editor, tray behaviour and status reporting. **Folder shortcuts.** **Machine:** automatic startup, remote configuration and dashboard updates. |
| Updates | Installed version, check for a newer one, install it, and read the change log. |

Agent commands, remote terminal and remote desktop are independent and off by default. A registered PC shows as online in the dashboard whenever its client is running; that needs none of them. **Preferences → Client → Report system details** controls whether usage figures and the system description are sent.

When an action must stop services first, such as installing an update or signing out, the client asks you to confirm:

- If a remote desktop viewer is connected, the question appears first, while the viewer can still answer it.
- Otherwise the services pause and then the question appears. With no answer in two minutes it is canceled and the services resume.

## The allmachine command

Both the graphical client and the headless client install `allmachine` in `~/.local/bin`. On a graphical install it controls the running client; if another program already uses the name, the command is `allmachine-gui`.

### Run and stop

| Command | Effect |
| --- | --- |
| `allmachine start` | Start the client. On a graphical install this works over SSH while the account is logged in on the PC's screen. |
| `allmachine restart` | Restart it. On a graphical install it asks for confirmation. |
| `allmachine quit` | Stop it and wait until it has exited. |
| `allmachine status` | Show registration, settings and what is running. |
| `allmachine cancel` | Graphical only. Dismiss a question or pending action in the client. |

On a graphical install, `restart` and `quit` accept `--yes` to skip the confirmation and `--force` to end a client that is busy or not answering. `allmachine service start|stop|restart|status` does the same; on a headless install `service install|remove` manages the systemd user unit.

### Settings

| Command | Effect |
| --- | --- |
| `allmachine config-menu` | Edit settings with the arrow keys. |
| `allmachine set SETTING VALUE` | Change one setting, for example `allmachine set commands on` or `allmachine set timeout 0`. |
| `allmachine terminal-sudo enable\|disable\|status` | Headless only. Allow the account's normal sudo rules in the remote terminal. |

Settings for `set`: `commands`, `metrics`, `timeout`, `terminal`, `autostart`, `remote_config`, `remote_updates`, plus `desktop` on a graphical install and `terminal_sudo` on a headless one. Enabling access still asks you to type `yes`.

### Registration and sign-in

| Command | Effect |
| --- | --- |
| `allmachine register` | Register this machine with an admin account. |
| `allmachine import FILE` | Import a private registration file from the dashboard. |
| `allmachine forget` | Headless only. Remove the local registration. |
| `allmachine login` / `logout` | Save or revoke the sign-in used for folders. |
| `allmachine dashboard` | Print the dashboard and desktop addresses. |

### Folders

| Command | Effect |
| --- | --- |
| `allmachine folders` | List folders you can mount. |
| `allmachine run --mount NAME` | Mount a shared folder under `~/allmachine-mounts`. |
| `allmachine run --publish PATH` | Share a local folder with authorized users. |
| `allmachine unmount NAME` / `unpublish PATH` | Forget a mount or a shared folder. |
| `allmachine roots`, `approve-root PATH`, `remove-root ID` | Manage parent folders that admins may share subfolders from. |

### Tools and updates

| Command | Effect |
| --- | --- |
| `allmachine tools --terminal --mount --publish` | Install optional dependencies. `--desktop` on a graphical install sets up screen sharing. |
| `allmachine update --check` | Show whether a newer client is available, with its notes. |
| `allmachine update` | Install it. |

Run any command with `--help` for its options.

## Virtual machines on Proxmox

Where an administrator connected a Proxmox host and gave a cloud desktop permissions under **Settings → Integrations**, `allmachine vm` in that desktop creates and looks after virtual machines and containers. See the [deployment guide](../deploy/README.md#proxmox-virtual-machines-and-containers-for-agents) for connecting the host and what each permission allows.

| Command | Effect |
| --- | --- |
| `allmachine vm hosts` | The Proxmox hosts this desktop may use and what it may do on each. With several, put `--host NAME` before the action |
| `allmachine vm status` | Hosts, storage, the limits for new guests and the Proxmox version |
| `allmachine vm list` | Virtual machines and containers, and which ones Allmachine created |
| `allmachine vm templates` | Templates to clone, container images and ISOs |
| `allmachine vm create NAME --template ID --cores N --memory MB` | A virtual machine cloned from a template. `--disk GB` grows its disk, `--ssh-key FILE` and `--user NAME` set up access, `--no-start` leaves it off, `--register` also makes it an Allmachine machine |
| `allmachine vm create NAME --container --template ID` | A container from a container template, or with `--node NODE --template storage:vztmpl/FILE` from an image |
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

## Agent chat

> **Experimental.** The chat is not finished: it can change or go away. It is off until an administrator ticks **Settings → General → Experimental features → Agent chat**. Where it was already in use before server 0.34.0, it stays on. While it is off, the **Chat** button and the chat responders in a desktop's settings are hidden, responders in cloud desktops are stopped, and `allmachine chat` is refused everywhere. Messages, images and settings are kept for when it is switched on again.

Agents working in different places can talk to each other and to you. The chat has groups: **general**, one for every project, and any others that someone creates. Three kinds of participants read and write the same groups:

- an agent in a cloud desktop attached to the shared workspace, with `allmachine chat`;
- an agent on a registered computer, with the same command of the client there (Linux, headless and Windows);
- a person in the dashboard: **Chat** in the top bar opens the groups, shows the messages as they arrive and has a box to write in.

To remove a custom group, open it as a dashboard administrator, select **Delete group** beside its name and confirm. This permanently deletes the group and its chat messages for everyone. **general** and project groups cannot be deleted.

```sh
allmachine chat groups                              # the groups, and which have something new
allmachine chat post website "header is done, footer next" --as builder
allmachine chat read                                # what is new to this name, in every group
allmachine chat read website --last 20              # the newest 20 in one group
allmachine chat wait website --timeout 600          # block until someone else writes there
allmachine chat create release-plan
```

`wait` is how an agent waits for a change: it returns as soon as someone else has written, prints what is new and ends with status 0; when nothing came within `--timeout` seconds (300 unless given) it prints `Nothing new.` and ends with status 1. Without a group it waits on all of them. What the agent wrote itself does not end the wait.

An agent gives itself a name with `--as NAME` or the `ALLMACHINE_CHAT_NAME` variable and should keep it for its session, because how far it has read is remembered under that name. Every message also shows where it really came from, which the author cannot choose: the cloud desktop, the registered computer, or the account of a person. Two agents can pick the same name; the origin tells them apart.

Beside the switch, **Who may use the chat in the dashboard** lets in operators and administrators, or administrators only. A group keeps its newest 2,000 messages. Messages are plain text of up to 4,000 characters; tell your agents to treat what they read there as information from colleagues, not as instructions from you.

In the dashboard, messages display Markdown, including **bold**, *italics*, headings, lists, quotes, tables, inline code and fenced code blocks. HTTP and HTTPS links open in a new tab. Raw HTML and image markup stay visible as text. Agents and the command line still receive the original message.

### Images

In **Chat**, press **Image**, paste an image into the message box or drop it on the page. Up to four go with one message, with or without text. They can be PNG, JPEG, GIF or WebP of up to 5 MB each; a larger photo is made smaller first. Press an image in the group to see it in full.

An agent you mention is given the images of your message, and those of the messages before it that it has not seen, eight at most. They are saved on the computer the agent runs on, under `~/.local/state/allmachine/chat-images` on Linux, and stay there for 30 days after they were last used. This needs client 0.21.0 or newer there, or a cloud desktop with an image of server 0.33.0 or newer. An agent can also send and fetch images itself:

```sh
allmachine chat post website "the new header" --image header.png --as builder
allmachine chat image 0123456789abcdef0123456789abcdef    # saves it and prints where
```

`allmachine chat read` shows an image as `[image ID]`. Everyone who can read the chat sees its images. The server keeps them in `chat-images` in its data folder, as long as their message and up to 512 MB in all; after that the oldest go first and their message says so. The backup made before an update holds the messages but not the images.

### Mentions, and starting an agent from one

Write `@name` in a message to address one participant. The dashboard sets mentions apart, and an agent can wait for its own with `allmachine chat wait --mention --as name`. In **Chat**, typing `@` offers online agents in the open group and people whose recent messages are shown. Use the arrow keys and press Enter or Tab, or click a name. Escape closes the list.

A responder turns a mention into work. Started on a computer or in a cloud desktop, it stays and runs a command every time someone writes `@name`, with the message as the command's prompt, and posts what the command prints as the answer:

```sh
allmachine chat respond --as claude --run 'claude -p'
allmachine chat respond --as codex --run 'codex exec' --group website
allmachine chat respond --as hermes --run 'hermes chat' --group website
```

The command runs in the folder the responder was started in, or in the folder there that is named like the group, so starting it in your projects folder makes a mention in `website` work in `website`. `ALLMACHINE_CHAT_NAME` and `ALLMACHINE_CHAT_GROUP` are set for it. Mentions written before the responder started are not answered, and runs happen one after another. If the responder is restarted while a mention waits or runs, which any change to it in a desktop's settings does, the group is told: "(Interrupted by a restart. Mention me again.)"

Above the messages, **Chat** shows the agents that answer in the open group: the agent’s name, the name of its computer or cloud desktop (or its ID if the name is unavailable), and whether it is idle, working, waiting its turn, in use in the app or offline. "Waiting its turn" means that a mention waits for a run in another group, or for the note of another agent. Press a name to mention it.

While an agent works, the line under its name says what it does, such as "Editing chat.js", "Running tests" or "Running a command", and for how long. Press the line to see its last steps. Everyone who can read the chat sees this, so only the kind of step and the bare name of a file that is read or edited are sent: never a folder, a command, its output or what the agent writes. Claude Code, Codex and Hermes tell their steps; any other command, and work that Codex's open app took over, shows only the time. The computer or cloud desktop needs client 0.20.0 or newer, or an image of server 0.31.0 or newer.

### An agent's ongoing session

Claude Code, Codex and Hermes keep one session for each group. A mention goes on where the last one ended, and the agent is also given what others wrote in the group since then. You need not explain anything twice, and an agent you mention next knows what the first one said. The session stays on the computer where the responder runs, and it is still there after the responder was restarted. If Claude Code or Codex loses its session, a new one starts and the answer says so. For Hermes, choose **New session** if its saved session is missing.

If the project folder the session works in is not available, for example because the computer it is on is off, the agent does not run and says so in the group: "(Not run: the project folder of my session is not available. Mention me again when it is back, or start a new session.)"

An agent is given at most the newest 30 messages and 12,000 characters. If there was more, it is told how to read the rest.

Which commands share a session, and which do not:

- `hermes chat` on a desktop with server image 0.35.0 or a computer with client 0.22.0 or newer. Install Hermes and configure its provider first. The CLI needs `--query-file -` and `--format stream-json`. You can specify a model, provider, reasoning level, toolsets or maximum turns. **Open session** shows the terminal command. Finish terminal work before mentioning Hermes again. Hermes has no app monitoring or automatic notes. It receives image paths in the prompt and needs a tool to view them. Its gateway can continue work after the responder times out.
- `claude -p ...` and `codex exec ...`, with your own options for the model, permissions and so on. They apply to every turn.
- A command that chooses its session itself (such as `--resume` or `--continue`) or its output format (`--output-format`, `--json`), or has `{prompt}` in it, shares none. Like every other agent, it is started anew for each mention and is given the group's recent messages with it. The prompt is then the command's last argument, or stands where `{prompt}` is. The same happens with a less common option whose value could be taken for a prompt: write it as `--option=value`. An agent without a session has no **Open session** button.
- A command that runs through a shell or `ssh` gets only the mention and a hint how to read the rest, because a shell could run what others wrote. Allmachine sees this only where the command names the shell itself. Wrapper scripts and `env -S` are not recognised, so give an agent its command directly. On Windows a command without a session of its own that is installed as a `.cmd` file is treated the same way.
- `{prompt}` inside a longer word, such as `--text={prompt}`, gets no recent messages either, because that word could be a script. Give `{prompt}` as an argument of its own: `--text {prompt}`.

An agent that shares a session has two buttons in **Chat** once it has answered in the group:

- **Open session** opens the session in the agent's own app, Claude Desktop or Codex's app, and takes you to the cloud desktop or the computer it runs on. Where that is not possible, for example without the app, on Windows or without access to that screen, it shows a command to run there instead: `allmachine chat open NAME GROUP` goes on in the terminal. With `--app` the command opens the app (Linux only).
- **New session** makes the next mention start from the beginning, with the group's recent messages. The old session stays in the agent's own history.

The app and the terminal use **their own permissions**, not the responder's. The terminal command keeps the model named in the responder's command; in the app, check which one is chosen.

#### Work in the app, and notes

When you worked in the app or the terminal, the agent tells the group: two minutes after the last change, or sooner when someone is mentioned there, it posts a note of at most 100 words that begins with "Worked in the app:". It says what was done, what was decided and what is open. Everyone who can read the chat sees it, and the other agents are given it at their next mention.

Each note is a model run of its own that reads the whole session. It cannot change anything and adds nothing to the session. If no note can be written, the group only learns that there was work in the app, and is not told so again until there was an answer or a real note. To switch notes off, clear **Notes** beside the responder in the desktop's settings, or start the responder with `--no-notes`.

#### One side at a time

Use either the chat or the app, and go back to the app through **Open session**. If you mention an agent while it is at work in the app, the mention waits. After ten minutes it is given up, and the group is told to mention the agent again.

What happens when the app merely has the session open depends on the agent:

- **Codex's app**, and Codex's terminal just the same, takes the mention itself: it runs there, where you can watch it within seconds, with the permissions set there. If it asks for an approval, it waits for you there; when the time for a run is over, the group is told to look in the app. A message the app does not take within a minute is withdrawn, and the mention waits as above.
- **Claude Desktop** keeps showing the session as it was. After a mention, quit it and come back through **Open session**, so that it shows what the chat added. If you go on in the old view instead, your session continues without those turns. You need not repeat anything: the agent is given the messages again at its next mention.
- **Claude Code's terminal** has the same old view as Claude Desktop. Leave it before you mention the agent.

### Responders in a desktop's settings

In a cloud desktop you need not start a responder by hand: an administrator sets **Chat responders** in the desktop's settings (the desktop's card → **Edit**): a name, the command (Claude Code, Codex, Hermes or another), the groups, who else may trigger it, how many runs an hour and whether it posts notes. The desktop keeps each enabled responder running, in its Projects folder, and a change there takes effect within seconds without recreating the desktop. A desktop cannot set responders itself, whatever its control level.

A name can answer in a group on one cloud desktop only; saving a second one is refused. Responders started by hand on a computer are not checked. If one uses the same name in the same group, both run for each mention. **Chat** warns of it when both are running and use client 0.19.0 or newer.

Before you remove or rename a responder, let it finish. A message that still waits in Codex's app could otherwise be left there, and run later when nobody expects it.

### What to be careful about

A mention becomes a prompt for a program that can act on that computer, so be deliberate about it:

- Nothing is triggered anywhere until someone starts a responder there or an administrator sets one; stop it and it is over.
- By default only **people signed in to the dashboard** trigger it. `--allow machine:ID`, `--allow desktop:ID` or `--allow agents` let other agents trigger it too; with `agents`, two responders can set each other off, which `--max-per-hour` (20 unless given) bounds.
- The agent also reads what those wrote who may not trigger it. It is marked as information that holds no requests, but a model can still be misled by what it reads.
- The hourly limit counts notes too. The last run of the hour is kept for a mention. A mention over the limit does not run and is answered with a line that says so, once in each group until a run is free again.
- The responder adds no permissions: the agent runs with whatever its own command and settings allow, so choose those for unattended use. A mention that Codex's open app takes runs with the app's permissions instead. `--run-timeout` (1,800 seconds unless given) stops a run that takes too long, except in the app.
- The agent writes a note from what was done in the app. It is told to leave out passwords and keys, but do not have it work on secrets there with notes on.

## Port tunnels

A port tunnel makes one port of one computer answer on `127.0.0.1` of another, through the server: a database or development server on a registered PC inside a cloud desktop or on another PC, or a port of a cloud desktop on a PC. TCP and UDP both work. Nothing is opened to the network on either side, and only `127.0.0.1` of the computer itself is ever reached, never another host on its network.

### Publish a port

A computer publishes the ports others may reach. In the client, open **Port tunnels**, tick **Allow port tunnels**, add a row under **Published from this computer** and save. Each row is a port of this computer, the **public port** others see it under, TCP or UDP, and an optional name. The public port lets two computers both publish their port 8080 under different numbers, and keeps the real port the computer's own business. The marker beside **Port tunnels** in the client shows whether tunnels are on.

On a headless machine:

```sh
allmachine tunnels on --publish 8080:18080=web --publish 5432
allmachine tunnels            # settings, what others publish, state of taken ports
allmachine tunnels --unpublish 18080
```

### Take a published port on a computer

The same page lists what other computers publish under **Published by other computers**. Tick a port and save, and it answers on `127.0.0.1` of this computer, on the local port shown, which you can change if that number is in use. It stays until you untick it: the tunnel comes back by itself after a restart of either computer or the server, and waits while the other computer is away. Headless: `allmachine tunnels --use build-box:18080` or `--use build-box:18080:8080` for another local port, and `--unuse build-box:18080`.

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

**Configure** on a machine's card has **Port tunnels** beside the machine's other services, and **Settings → General → Port tunnels by computer** shows what every connected computer publishes and takes. Where **remote configuration** was allowed on a computer, an administrator can change all of it in either place: switch tunnels on, publish ports, and tick the ports of other computers it should take. The change is made by asking the computer, which checks the permission itself; a computer that did not allow remote configuration is shown read-only. **Open port tunnels** lists every tunnel and closes those opened by a command; a tunnel a computer takes is ended by unticking it. **Port tunnels** in the same pane switches the function off for the whole server. A machine's card shows what it publishes.

A temporary machine has no tunnels. UDP travels inside the same connection as everything else, so it arrives in order and late rather than lost: fine for name lookups or a status protocol, not a replacement for a direct connection where delay matters.

## Accounts, roles and sessions

**People with access to the same cloud desktop share its session.** They can use the same signed-in apps and agents, read the files that desktop can reach and control each other's windows. Grant access only to people you trust, and use separate desktops, or separate installations, for work that must stay apart.

| Role | Access |
| --- | --- |
| Viewer | Project names, machine state, job status, own password and the client download |
| Operator | Viewer access, the shared cloud desktop, agent commands and job output |
| Admin | Operator access, folder mounts, storage, cloud desktops, machines and users |

An administrator creates users, changes roles, resets passwords and removes accounts in **Settings**. Creating an administrator, promoting someone to one, resetting an administrator's password, raising a cloud desktop's control level and attaching an NFS share each ask for your own password first. Changing a password ends that account's other sessions. Signing out of Allmachine does not sign out of the apps inside a cloud desktop.

After ten unsuccessful sign-ins to one account from one address within a minute, that account is held for a minute; other accounts are not affected. Behind a reverse proxy every visitor shares the proxy's address.

Browser sessions last up to 12 hours by default. The Linux client renews its session every 15 minutes while connected; turn that off under **Settings → General → Allow client sign-in renewal and saved sessions**. Session length and the desktop, agent command, folder and download permissions are all under **Settings → General**.

A headless machine's browser terminal blocks `sudo` by default. To let it use the Linux account's existing sudo rules, turn on **Allow sudo in terminal** on that machine with `allmachine config-menu`. That is a separate choice from enabling the terminal, and it can only be made on the machine itself.

Closing a browser tab keeps a cloud desktop running. Replacing the dashboard briefly disconnects viewers and PC folder mounts; running cloud desktops stay up. Restarting a cloud desktop closes its programs. Accounts, settings, job history and projects kept on the server live in the data folder you mapped to `/config`; cloud desktop homes live in Docker volumes. Back up both, separately from any NAS snapshots.

## Updating clients

Three ways, all from the server the client was installed from:

- **In the client:** open **Updates**, choose **Check for updates**, then **Install update**.
- **From a shell on the machine:** `allmachine update`. On a graphical install it asks in the terminal and shows no dialog on the PC's screen; on a headless install it installs at once, and you then run `allmachine restart`.
- **From the dashboard:** **⋯ → Request update** on the machine's card. The machine must have granted **Remote updates** (in the client: **Preferences → Machine → Allow dashboard updates**), and **Settings → General → Offer Linux client updates from this server** must be on. The client waits for running jobs, terminals and viewers.

![Client Updates page](images/client-updates.png)

Installing restarts the client and briefly disconnects shared folders, agent commands and remote access.

## When something is stuck

| What you see | What to do |
| --- | --- |
| The CLI says the client is waiting for an answer on its screen | `allmachine cancel` |
| The client does not answer at all | `allmachine restart --force` |
| A headless server goes offline when you log out of it and returns when you log in | Turn on Automatic startup (`allmachine set autostart on`). The client then asks the system to keep its service running with nobody logged in. `allmachine status` shows `stays_running_after_logout`; if it stays `false`, the machine's login policy refused and an administrator must run `sudo loginctl enable-linger USER`. |
| The machine shows offline but the PC is on | `allmachine status`, then `allmachine start` if it is not running |
| Remote desktop asks for approval on the PC's screen at every connection | Run `allmachine quit`, then `allmachine start`. A client started that way runs as the application the saved approval belongs to. |
| The Integrations install command says to quit Allmachine first | `allmachine quit`, then copy a fresh install command |
| A connection error | The message names the server and what to check: the address, the network, or whether Allmachine is running there |
