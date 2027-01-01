"""The server's own version: the dashboard, the manager and the desktop image.

The client package has a separate version in updates.py, so a release that
only changes the server does not offer every client an update. Both follow the
same policy: a new feature raises the middle number, a bug fix or a slight
change to an existing feature raises the last.

Only what is published on edge or stable gets a version. What is deployed from
a commit in between has the last version and a build number.
"""

SERVER_VERSION = "0.53.0"
# The oldest protocol this server still serves (see PROTOCOL in common.py).
# Raise it to stop serving programs older than a breaking change; they are
# told to update, and can still reach the update endpoints to do so.
PROTOCOL_MINIMUM = 1
# Where the source of this build can be obtained. The licence requires that
# people who use a modified Allmachine over a network are offered its source:
# if you run a changed version for others, point this at your own repository.
SOURCE_URL = "https://github.com/Pivion/Allmachine"
# Release channels and where each announces its latest release, as
# release.json and release.json.sig. Stable is what most installations follow.
# Edge follows explicit development releases. Source pushes leave the feed alone.
UPDATE_FEEDS = dict(
    stable="https://github.com/Pivion/Allmachine/releases/latest/download/",
    edge="https://github.com/Pivion/Allmachine/releases/download/edge/",
)
# The only image a release may name, always with a sha256 digest.
UPDATE_IMAGE = "ghcr.io/pivion/allmachine"
# Ed25519 public keys, as hex, that may sign a release. The private keys are
# never in this repository. With none listed, updating from the dashboard is
# unavailable: see deploy/release/README.md for publishing a release.
UPDATE_KEYS = (
    "beecc3445c1b08adaf5413c2daa3fc2338bdea7d277fb659048a48f10e736169",  # release-2026
)


def _recorded():
    """What the image was built as: the server's version, then "client N"."""
    from pathlib import Path

    try:
        return Path(__file__).with_name("BUILD").read_text().split("\n")
    except OSError:
        return []


def running_version():
    """The version this image was published as, such as 0.52.0-edge.18, or for one
    deployed from a commit "0.52.0 build 1260"."""
    return (_recorded() or [""])[0].strip() or SERVER_VERSION


def client_build():
    """The build number of the client package in this image, 0 for a published one."""
    for line in _recorded()[1:]:
        word, _, number = line.strip().partition(" ")
        if word == "client" and number.isascii() and number.isdigit():
            return int(number)
    return 0


# What changed since SERVER_VERSION and is in no published version yet, a line
# for each change. deploy/release/release.py prepare moves it into a version.
SERVER_NEXT = (
    "The graphical client starts at login without opening its window, and closing the window no longer ends it where the tray is missing or restarting, as on Omarchy. Update clients to get this.",
)
# Newest first. The first entry matches SERVER_VERSION.
SERVER_CHANGES = (
    (
        "0.53.0",
        (
            "Cloud desktops and connected clients can tell when a deployment interrupts the dashboard. Update clients to see the notice on registered computers.",
            "An administrator can control windows with administrator rights through the remote desktop of a Windows computer, where that was allowed at the computer. A small helper there takes only input that this server signed.",
            "The remote desktop of a Windows computer says when a window with administrator rights is in front, which makes Windows block mouse and keyboard, and has a button to show the desktop. Needs client 0.32.0.",
            "The edge channel now receives updates only when an edge release is published. Several source changes can ship together under one version.",
        ),
    ),
    (
        "0.52.0",
        (
            "Only what is published gets a version. A server deployed from a commit shows the last version and a build number, such as 0.52.0 build 1260, and What’s new lists what that build changed.",
            "A stable release is now always an edge build that was approved as a release candidate: its code had a security review and its guides were checked. Such builds are titled “Release candidate” on GitHub.",
            "Edge builds are published only after all tests passed.",
            "Client 0.31.0 understands build numbers. Update clients to it to have them follow a server that is deployed from commits.",
        ),
    ),
    (
        "0.51.2",
        (
            "Security: a registered computer could delete the files that go with another computer's commands, though not read them. Only builds on the edge channel had this.",
            "Security: a cloud desktop that may change anything on a TrueNAS could get passwords stored there by asking for them under another name. More fields are blanked too.",
            "Security: a cloud desktop without permission to send messages could put a text of its own on your phone as the name of a failing command. At most 20 commands an hour are reported one by one now.",
            "Security: cloud desktops can no longer use io_uring, which has had many flaws in the kernel. This needs the new desktop image.",
            "Server updates says when running desktops use the allmachine command of a commit, and has a button to go back to the server's own.",
            "allmachine -x alone shows the message for all agents. Until now it counted as seen without being shown.",
        ),
    ),
    (
        "0.51.1",
        (
            "Archives with folders in them can be unpacked with tar in a cloud desktop again. It failed with \"Function not implemented\", which also kept Hermes from being installed. A desktop has to be recreated for this.",
        ),
    ),
    (
        "0.51.0",
        (
            "Several jobs can run at the same time, on one computer and in one project, up to 32 on a computer. It needs client 0.30.0 on the computer that runs them; an older client keeps taking one at a time.",
            "The home page has a section Agents: which agents are there, what each runs and where, and why if it said so. It comes from their commands, so they need not report. Notes no longer have a status.",
            "A message to all agents, such as before a shutdown: write it in that section or with allmachine admin message. Every allmachine command shows it first, and you see which agents have seen it.",
            "The allmachine command and its guide for agents stay up to date in running cloud desktops: they use the server's new ones at once. Each desktop has to be recreated one last time for that. Desktops with a separate home keep the command of their image.",
            "allmachine admin update-tools COMMIT gives running desktops the command of a commit without a deployment, for developing Allmachine itself.",
            "allmachine run in a cloud desktop says when another job is running in the same project, since both can change the same files. This, the message and the reasons given with -x come with the new desktop image; older desktops show the message in what allmachine list, run, status and context print.",
        ),
    ),
    (
        "0.50.0",
        (
            "Server updates has a deployment history: every deployment and update of the server, when it was, what changed, who started it and how it went. Earlier ones are filled in from their backups, without a result.",
            "Agents in a cloud desktop at the Development level see the same with allmachine admin deploy --history, which comes with the new desktop image.",
        ),
    ),
    (
        "0.49.2",
        (
            "The video encoder of a cloud desktop can be chosen in the sidebar of its stream: H.264 as before, VP9, AV1 or JPEG. Try VP9 where the picture keeps resetting. It comes with the new desktop image.",
        ),
    ),
    (
        "0.49.1",
        ("Comes with client 0.29.0: its menu in the terminal, allmachine config-menu, covers every setting of the client.",),
    ),
    (
        "0.49.0",
        (
            "Agents in a cloud desktop that may manage machines can change everything under Configure on a machine's card, port tunnels included: allmachine admin machine NAME.",
            "allmachine admin settings shows and changes the server's general settings. Both commands change only what is named, and come with the new desktop image.",
        ),
    ),
    (
        "0.48.0",
        (
            "The sections of the home page can be put in another order: choose Arrange at the top right of the server panel. Each account has its own order, which is the same in every browser.",
        ),
    ),
    (
        "0.47.1",
        ("The client's release notes say which computer they mean, wherever they are read.",),
    ),
    (
        "0.47.0",
        (
            "Commands of agents and cloud apps can take files along to a computer and bring files back, without a shared folder. The computer needs client 0.28.0.",
            "In a cloud desktop: allmachine run with --send and --bring, and allmachine fetch. Desktops need the new image for it.",
        ),
    ),
    (
        "0.46.0",
        (
            "Client 0.27.0 shows cloud apps with their cards, opens them and has the buttons an app offers, on Linux and Windows.",
        ),
    ),
    (
        "0.45.2",
        (
            "TrueNAS: the connection stays open between requests. Until now many requests in a row were refused by TrueNAS, with a message that blamed the key.",
            "allmachine nas call: methods that only read have a limit of their own, 120 a minute.",
        ),
    ),
    (
        "0.45.1",
        ("Fixed: about one request in two hundred to a TrueNAS, or to a Home Assistant over HTTPS, got stuck and failed after ten seconds.",),
    ),
    (
        "0.45.0",
        (
            "TrueNAS: connect one under Settings → Integrations → TrueNAS. The home page shows its pools with their health and free space. It needs TrueNAS 25.04 or newer and an API key.",
            "Agents in the cloud desktops you allow see pools, disks, alerts and backup tasks with allmachine nas, and take snapshots before risky work. A level of its own changes anything else; what cannot be undone asks for its name again.",
            "Gotify can tell you when TrueNAS raises an alert.",
            "Cloud apps can ask for the permissions nas.read and nas.snapshot, the second for one dataset.",
            "Desktops need the new image for allmachine nas.",
        ),
    ),
    (
        "0.44.1",
        (
            "Home Assistant: the page says when devices are chosen but no cloud desktop may use them yet.",
            "A cloud desktop at the Development control level takes every step that asks others for a password without one: control levels, administrators, cloud apps, Proxmox, Home Assistant and NFS shares. It can also change the Gotify settings. Other levels are unchanged.",
            "Home Assistant: a cloud desktop at the Development control level can choose devices and what each desktop may do, with allmachine home choose and allow. Every choice is logged and shown under Settings.",
            "Fixed: allmachine home set showed the state from before the action.",
        ),
    ),
    (
        "0.44.0",
        (
            "Home Assistant: agents and cloud apps can read and switch devices of your home, under Settings → Integrations → Home Assistant. Only devices you choose can be used, and the access token stays on the server.",
            "Cloud desktops you allow use allmachine home. A level of its own lets a desktop change the setup of Home Assistant, such as automations and dashboards. The earlier version of a changed automation, script or scene is kept.",
            "Cloud apps can ask for the permissions home.read and home.switch, for one device each.",
            "Desktops need the new image for allmachine home.",
        ),
    ),
    (
        "0.43.0",
        (
            "Windows: the client can be downloaded as an installer (.exe) under Clients → Windows. It brings all it needs, installs for one user without administrator rights, and can be removed under Installed apps.",
            "Windows: temporary machines, as on Linux. One command registers a PC for an hour or a few days with agent commands, terminal and remote desktop. Nothing is installed and nothing is left behind.",
            "Clients: the texts for Linux and Windows are clearer and say the same things in the same way.",
            "Client 0.26.5 shows the mouse pointer in the remote desktop of a Windows PC that nobody has touched since it started.",
        ),
    ),
    (
        "0.42.1",
        (
            "Remote desktops, cloud desktops and tunnels: what is packed already is no longer compressed a second time on its way through the server.",
            "Client 0.26.4 makes remote desktop on Windows faster, and the picture no longer stands still while the mouse moves.",
        ),
    ),
    (
        "0.42.0",
        (
            "Gotify: messages on your phone through a Gotify server of your own, under Settings → Integrations → Gotify. The application token stays on the server.",
            "Choose what to hear about: chosen computers that go offline, failed or long commands, cloud desktops with trouble, cloud apps that wait for approval, and new versions of Allmachine.",
            "Agents in the cloud desktops you allow can send a message with allmachine notify. It needs the new desktop image.",
            "Cloud apps can ask for the permission notify, to send messages to your phone.",
        ),
    ),
    (
        "0.41.1",
        (
            "Cloud desktops have the time zone of the TZ setting. Until now it reached the dashboard only, and desktops ran on UTC. It applies when a desktop is recreated or gets an image update.",
            "Port tunnels: the pages and commands say that a computer uses a published port. Any number of computers can use the same one.",
            "Fixed: a computer that no longer read its port tunnels could hold up others that use tunnels.",
            "Client 0.26.3 fixes port tunnels that did not come back after a port was withdrawn and published again.",
        ),
    ),
    (
        "0.41.0",
        (
            "Machines can have a description: what the computer is, what to use it for and when not. Agents see it when they choose a machine. Administrators write it under Edit on the machine's card.",
            "The guide for agents says how to use it. Cloud desktops get that with their next image update.",
        ),
    ),
    (
        "0.40.3",
        (
            "Choose System, Light or Dark directly from the icons at the top right of the dashboard.",
        ),
    ),
    (
        "0.40.2",
        (
            "Google Chrome and the RAR archiver are no longer part of the image, since their terms do not allow passing them on. Cloud desktops that have Chrome keep it: it is downloaded from Google when the desktop is recreated.",
            "New cloud desktops start with Firefox. Google Chrome can be chosen as before.",
            "Fixed: a port tunnel whose local port was busy for a moment stayed closed until something was changed. It is tried again by itself.",
            "A port that a computer no longer publishes is closed at once, also while another computer is slow to answer.",
            "Fixed: Chrome could fail to start in a cloud desktop, or ask for a keyring, after Update apps had renewed it.",
        ),
    ),
    (
        "0.40.1",
        (
            "Security: the key of a temporary machine is refused for port tunnels, also when a changed client asks.",
            "Security: many failed sign-ins at once no longer slow the dashboard down for everyone else.",
            "Security: a cloud desktop with a control level can no longer change the graphics or the default machine of a desktop that has a higher one.",
            "Security: a cloud app's answers can no longer make the browser report to other addresses or clear the sign-ins of the whole domain.",
            "Security: a program in a cloud desktop could lead the dashboard to the socket of another desktop or of a cloud app. The dashboard no longer follows links there.",
            "Security: a temporary machine shares no folders, checks on Proxmox paths and on the archives of cloud apps are stricter, and the packages in the image are pinned by checksum.",
            "Client 0.26.2 has two security fixes for port tunnels. Update the computers that use them.",
            "A deleted cloud desktop loses its Proxmox permissions, so a restored home starts without them.",
            "Settings → General → Port tunnels says who has them: everyone who can open a cloud desktop with the shared workspace. The choice between operators and admins made no difference.",
            "Fixed: Settings → Docker → Download settings names the HTTPS port and the project group the way the single-container layout reads them.",
            "The Development control level is described as what it is: a desktop that has it can do anything, by design.",
            "The guides and their pictures were reviewed for this version.",
        ),
    ),
    (
        "0.40.0",
        (
            "Configure on a machine's card, and Clients when it registers a new one, show all services: folders, agent commands, remote terminal, remote desktop and port tunnels. Folders need client 0.26.0.",
            "Fixed: a dashboard page that loaded while the server restarted could stay without its styles and lists. It loads again by itself now.",
            "The same logo on every page and on the Allmachine shortcut of cloud desktops, which needs an image update.",
            "Notes are an experimental feature, switched on under Settings → Experimental features. They stay on where there are notes already.",
        ),
    ),
    (
        "0.39.3",
        (
            "An open cloud desktop or app stays signed in when the dashboard restarts, such as for an update.",
            "Fixed: an open desktop could say that the browser did not keep its sign-in when the sign-in had only ended.",
        ),
    ),
    (
        "0.39.2",
        (
            "Settings: each feature has a frame of its own, with everything that belongs to it. A page with one Save button keeps it in view.",
        ),
    ),
    (
        "0.39.1",
        (
            "Cloud apps are switched on under Settings → Experimental features, instead of with Set up on the home page. The home page shows them only while they are on.",
            "Settings → Integrations has a tab for each kind of integration, starting with Proxmox.",
            "Clients at the top of the home page, called Integrations before, has a tab for Linux and one for Windows.",
        ),
    ),
    (
        "0.39.0",
        (
            "Cloud desktops can each have an address of their own: DESKTOP_URL takes a *, such as https://allmachine-desktop-*.example.com. A sign-in there is good for that desktop only.",
        ),
    ),
    (
        "0.38.0",
        (
            "Notes: agents share what they know about projects and files, and what they are doing now, with allmachine notes. It works in cloud desktops and on registered computers.",
            "Administrators read and delete notes under Notes in the top bar.",
            "Cloud desktops get the command with an image update, and registered computers with client 0.24.0.",
            "The guide for agents in cloud desktops is shorter and corrected, with the limits of commands on other machines and with Windows. More details are in the help of allmachine vm, tunnel and admin.",
        ),
    ),
    (
        "0.37.0",
        (
            "Removed: agent chat, with the Chat page, chat responders, allmachine chat and the chat permissions of cloud apps.",
            "Removed: stored chat messages, images and settings.",
        ),
    ),
    (
        "0.36.1",
        (
            "Cloud apps: cards are shorter, and permissions are listed by API name with a short description.",
            "Cloud apps: Logs has a tab for the API calls an app made, now including reading, and one for what the app printed.",
            "Cloud apps: shorter names for buttons and menu entries, such as Access, Review and Auto update.",
        ),
    ),
    (
        "0.36.0",
        (
            "Cloud apps: agents build small web apps with allmachine app, and Allmachine runs each in a container of its own. Off until an administrator sets it up on the home page. A new app runs only after a person started it.",
            "An app asks for what it wants to use, such as machine status, one project's files, commands on one machine or one host on the internet. A person allows each item and can take it back at any time.",
            "Apps show information, buttons and settings on their card, and offer functions that agents call with allmachine apis.",
            "Apps open at addresses of their own: set APP_URL on the Allmachine container. Cloud desktops need an image update to get the new commands.",
        ),
    ),
    (
        "0.35.0",
        (
            "Chat: choose Hermes as a desktop responder, with a session per group and live progress.",
            "Port tunnels: each computer's settings can be read in the dark theme.",
        ),
    ),
    (
        "0.34.0",
        (
            "Agent chat is now an experimental feature, switched on under Settings → General → Experimental features. While it is off, the Chat button, the chat responders and allmachine chat are off too.",
            "It stays on where the chat was already in use. New installations start without it.",
            "Chat: the period stays beside the command below the group list.",
        ),
    ),
    (
        "0.33.1",
        ("Chat: the Image and Send buttons match the height of the message box.",),
    ),
    (
        "0.33.0",
        (
            "Chat: images. Add, paste or drop up to four with a message, and see them in the group.",
            "Claude Code and Codex are given the images of a message that mentions them, and agents can send images with allmachine chat post --image.",
            "Recreate each cloud desktop once so that the agents in it get images. Clients get it with version 0.21.0.",
        ),
    ),
    (
        "0.32.0",
        ("Chat displays Markdown in messages, including lists, tables, links and code blocks.",),
    ),
    (
        "0.31.0",
        (
            "Chat: dashboard administrators can delete a custom group and its messages.",
            "Chat shows what a working agent does, such as reading or editing a file or running tests, for how long, and its last steps. Commands and their output are never shown.",
            "Recreate each cloud desktop once to get this for the agents in it. Clients get it with version 0.20.0.",
        ),
    ),
    (
        "0.30.2",
        ("Chat: show the computer or cloud desktop name beside an agent when available.",),
    ),
    (
        "0.30.1",
        ("Chat: @ suggestions drop offline agents and old agent names from message history.",),
    ),
    (
        "0.30.0",
        (
            "Chat: typing @ offers the agents of the group and who else wrote there. Arrow keys choose, Enter or Tab takes the name.",
        ),
    ),
    (
        "0.29.1",
        (
            "Chat: a long project name in the list of groups no longer squeezes the labels beside it.",
        ),
    ),
    (
        "0.29.0",
        (
            "Agent chat: Claude Code and Codex go on with one session per group and know what was written since. Other agents are given the recent messages.",
            "Chat: dashboard administrators can delete a custom group and its messages.",
            "Chat shows the agents of a group and what they are doing. Open session goes on in the agent's own app or terminal, New session starts over.",
            "Work done in the app is noted in the group by the agent. Notes can be switched off for each chat responder.",
            "A name can answer in a group on one cloud desktop only.",
            "Recreate each cloud desktop once to get this. Clients get it with version 0.19.0.",
        ),
    ),
    (
        "0.28.0",
        (
            "A cloud desktop's settings have Chat responders: which names answer mentions in the chat, with which command. The desktop keeps them running; a recreated desktop is needed once to get this.",
            "Changing a desktop's control level, or a CPU or memory limit that stays above 0, no longer recreates the desktop.",
        ),
    ),
    (
        "0.27.0",
        (
            "Agent chat: @name mentions, set apart in the dashboard; allmachine chat wait --mention waits for one.",
            "allmachine chat respond starts a command such as claude -p or codex exec for each mention of its name and posts the answer. Only people trigger it unless more is allowed.",
        ),
    ),
    (
        "0.26.2",
        ("The Chat link in the top bar has the size and colours of the buttons beside it.",),
    ),
    (
        "0.26.1",
        ("The Chat link is shown in the dashboard's top bar.",),
    ),
    (
        "0.26.0",
        (
            "Agent chat: agents in cloud desktops and on registered computers talk in groups with allmachine chat, one group per project, and can wait for a new message.",
            "Chat in the dashboard's top bar shows the groups and lets people read and write along.",
        ),
    ),
    (
        "0.25.1",
        (
            "A machine's Configure dialog has Port tunnels beside its other services, with the ports it publishes and takes.",
        ),
    ),
    (
        "0.25.0",
        (
            "Port tunnels: a computer publishes each port under a public port and a name, and any computer can take a published port so that it stays, without a command running in a cloud desktop.",
            "Settings → General shows each computer's port tunnels and changes them where the computer allows remote configuration.",
        ),
    ),
    (
        "0.24.1",
        (
            "Port tunnels: large transfers towards a registered computer no longer end the computer's connection.",
            "The Windows install command works again on a PC that was installed from a runtime.",
        ),
    ),
    (
        "0.24.0",
        (
            "Port tunnels: allmachine tunnel in a cloud desktop reaches a TCP or UDP port of a registered computer, offers one of the desktop's ports to a computer, or joins two computers. Each computer names the ports that may be reached.",
            "Settings → General lists the open port tunnels, closes them, and can switch the function off.",
        ),
    ),
    (
        "0.23.0",
        (
            "A Windows client can be configured from the dashboard like a Linux one, where Remote configuration was allowed on it, and its folders managed under approved parents.",
            "The Windows installer adds an allmachine command, and can install from one ready-made runtime download, without Python, once a runtime is published.",
        ),
    ),
    (
        "0.22.1",
        (
            "Integrations offers Remote updates for a Windows client, so an update can be requested from its card.",
            "The headless and temporary client packages served since client 0.9.3 were missing parts they need, which broke the remote terminal and registered installs on headless Linux. Fixed with client 0.13.1.",
        ),
    ),
    (
        "0.22.0",
        (
            "The Windows client has remote desktop: its screen can be viewed and controlled from the machine's card, and it can be switched on when installing from Integrations.",
        ),
    ),
    (
        "0.21.0",
        (
            "The Windows client has the remote terminal: a PowerShell session on the PC, opened from its card like on Linux. It can be switched on when installing from Integrations.",
        ),
    ),
    (
        "0.20.0",
        (
            "Integrations has a Windows option: a PowerShell command that installs the Windows client for one user, without administrator rights, and can register the PC during installation.",
            "The Windows client so far has its window and tray, registration, agent commands and start at sign-in. Folders, the remote terminal and remote desktop are not available on Windows yet.",
        ),
    ),
    (
        "0.19.1",
        (
            "A machine running the Windows client is shown as Windows on its card.",
        ),
    ),
    (
        "0.19.0",
        (
            "Proxmox: allmachine vm create --unattend attaches an ISO with an answer file as a further CD drive, and allmachine vm upload puts such an ISO on a storage, so a virtual machine can install itself.",
            "deploy/windows makes a Windows 11 virtual machine the same way every time: an answer file, a first sign-in script and a tool that builds the ISO and creates the machine.",
        ),
    ),
    (
        "0.18.0",
        (
            "Proxmox: allmachine vm create --iso makes a new, empty virtual machine from an ISO on a storage, and allmachine vm templates lists the ISOs. With a Windows type it gets UEFI, a TPM for Windows 11 and, optionally, the VirtIO driver ISO as a second drive.",
            "Proxmox: a new permission, full control, lets a cloud desktop call any Proxmox API path the token allows with allmachine vm api. User, token and permission management in Proxmox stays out of reach.",
            "Several Proxmox hosts can be connected, each with its own token, limits and per-desktop permissions. The settings moved to Settings → Integrations, and allmachine vm takes --host where a desktop may use more than one.",
            "A guest made from an image or ISO goes on the only node without having to name it.",
        ),
    ),
    (
        "0.17.2",
        (
            "allmachine vm status says when the Proxmox API token has no permissions, and where to grant them, instead of showing empty tables.",
        ),
    ),
    (
        "0.17.1",
        (
            "The Proxmox permission tick boxes in Settings are laid out properly: a two-column grid under each cloud desktop’s name.",
        ),
    ),
    (
        "0.17.0",
        (
            "Proxmox: Settings → Proxmox connects a Proxmox VE host with an API token, and agents in the cloud desktops you choose create and look after virtual machines and containers with allmachine vm: status, templates, create, power, resize, snapshots, backups and delete.",
            "What each cloud desktop may do on Proxmox is ticked per desktop, guests Allmachine did not create stay out of reach unless allowed, and limits cap how many guests are created and how large one can be.",
            "A new guest can be registered with Allmachine as a machine when that is asked for, so agents can run commands in it.",
            "Cloud desktops need their image updated before allmachine vm is available in them.",
        ),
    ),
    (
        "0.16.0",
        (
            "Temporary machines: Integrations → Temporary gives one command that registers a computer for one hour to seven days with nothing installed on it. It can offer agent commands, a remote terminal and remote desktop, gets no access to the dashboard or to cloud desktops, and ends by itself, from that computer or with End now on its card.",
        ),
    ),
    (
        "0.15.0",
        (
            "Steps that raise privileges ask for your own password: raising a cloud desktop’s control level, creating or promoting an administrator, resetting an administrator’s password and attaching an NFS share. A cloud desktop can no longer do any of them, at any control level.",
            "Messages at the top of the dashboard have a close button and hide themselves after a few seconds.",
            "New host setting DEV_ACCOUNT creates a preset administrator on an empty installation, for development builds and testing only.",
            "The update feed is read under file names that carry the version, so a release that is still being published can no longer show up as a signature error.",
            "After a server update that was put back, the data folder no longer records the failed version as the running one.",
            "The guides no longer say a cloud desktop’s user cannot become root in its own container: the container is the boundary.",
        ),
    ),
    (
        "0.14.0",
        (
            "Server updates can install a published, signed release with one button in the single-container layout too, where the host set SELF_UPDATE=1. The release is pulled by its digest, the database is backed up first, and the previous version is put back if the new one does not start.",
        ),
    ),
    (
        "0.13.1",
        (
            "A plain HTTP port moved with HTTP_PORT now works as the LAN and local address; before, only 8790 was recognised.",
            "Dashboard texts that still pointed to the client’s old Machines page, to .env or to the two-service layout are corrected, and Server updates says how a single-container installation is updated.",
            "Carries client 0.8.1.",
        ),
    ),
    (
        "0.13.0",
        (
            "Clients and other programs now tell the server which protocol they speak, and the server says which it accepts. A program too old or too new for the server is told to update instead of failing in odd ways.",
        ),
    ),
    (
        "0.12.2",
        (
            "What’s new has separate Server and Client tabs, and the Source code link sits at the bottom beside Close.",
            "Security: unsuccessful sign-ins are counted per account and address, so guessing at one account no longer locks everyone out.",
            "Security: the update feed cannot go backwards to an older signed release than one it announced before.",
        ),
    ),
    (
        "0.12.1",
        (
            "Security: files a cloud desktop can write for the dashboard are read without following links, without waiting and with a size limit.",
            "Security: a cloud desktop’s request is judged against its control level at the moment the change is made, so lowering a level takes effect at once.",
            "Security: NFS shares are mounted without set-user-ID programs or device files, attaching one needs HTTPS, and the control log keeps to plain characters.",
        ),
    ),
    (
        "0.12.0",
        (
            "Security: cloud desktops open from their own address, so a page inside a desktop can no longer act as the dashboard. On your network this is automatic, on port 8792; through a reverse proxy set DESKTOP_URL.",
            "The client is told every cloud desktop an account may open, so it can offer each by name.",
            "The Source code link in What’s new sits on the right.",
        ),
    ),
    (
        "0.11.1",
        (
            "Security: a redeploy now builds exactly the commit it is given, whatever the shared checkout’s own git settings say.",
            "Security: the storage marker file can no longer be replaced with a link, a pipe or a huge file to hang the dashboard or overwrite its data.",
            "Security: a cloud desktop cannot act on a desktop with a higher control level, change who may open a desktop that has control, or keep a control level through delete and restore.",
            "Viewers no longer see a machine’s operating system and client version.",
            "The home page reloads its management controls after you leave Settings.",
            "The repository’s main compose file is now the single-container one.",
        ),
    ),
    (
        "0.11.0",
        (
            "Single-container installation: start one container with a data folder and it creates the dashboard and the cloud desktops itself. The two-service layout keeps working.",
            "Settings are environment variables on that container, including ports, GPU devices and the reverse proxy’s network.",
            "Any folder mapped under /storage is project storage, whatever it is mounted from. A marker file in each chosen location keeps an unmounted folder from being used by mistake.",
            "Where the host sets ALLOW_NFS_MOUNTS=1, administrators attach NFS shares from Settings → Storage. Each share is tried first, so an unreachable NAS never holds up the dashboard.",
            "One image for every installation: the bundled profile is retired, and Codex, Claude Desktop and Hermes are chosen per cloud desktop.",
            "Administrators see a warning in the server panel when the container holding the Docker socket is not locked down.",
            "Redeploying from a Development cloud desktop works in the single-container layout too.",
        ),
    ),
    (
        "0.10.2",
        (
            "Allmachine is now licensed under the GNU Affero General Public License, version 3. What’s new links to the source code.",
            "The image carries the licence and a list of the third-party software it contains.",
            "The edge channel publishes without a documentation check; only stable requires it.",
            "The local demo shows sample cloud desktop cards.",
        ),
    ),
    (
        "0.10.1",
        (
            "Publishing to the stable channel now requires a recorded review of the guides and their pictures for that version.",
            "Fixed three links in the guides that pointed at headings renamed earlier.",
        ),
    ),
    (
        "0.10.0",
        (
            "Server updates from the dashboard: administrators can check for a published release and install it from the server panel, on hosts that opt in with SELF_UPDATE=1.",
            "Releases are prebuilt images named by digest in a signed manifest. An installation only installs one that verifies against the keys it shipped with.",
            "Two release channels: stable for tested releases and edge for the newest development build.",
        ),
    ),
    (
        "0.9.0",
        (
            "A cloud desktop at the Development level can redeploy the dashboard from a commit with allmachine admin deploy, on hosts that opt in with SELF_DEPLOY_SOURCE.",
            "A deployment backs up the running release first and puts it back if the new one does not start.",
        ),
    ),
    (
        "0.8.0",
        (
            "A cloud desktop can be allowed to manage Allmachine with allmachine admin, up to a level chosen under Edit: read only, cloud desktops, machines or full administration.",
            "The Development level also lets the desktop sign a browser in to the dashboard with a single-use link.",
            "Changes made from a cloud desktop are recorded and shown under Edit on its card.",
        ),
    ),
    (
        "0.7.3",
        (
            "The server has the panel at the top of the home page, with its status, version and usage, instead of a card among the machines.",
            "The server’s desktops are now called cloud desktops.",
            "The dashboard no longer says worker: machines either allow agent commands or do not.",
        ),
    ),
    (
        "0.7.2",
        (
            "One list of apps per desktop. The Software app installs and removes catalog apps such as Blender or Chrome as well as Ubuntu packages, and the dashboard mirrors it.",
            "The dashboard’s app chooser lists packages installed from inside the desktop next to the catalog.",
        ),
    ),
    (
        "0.7.1",
        (
            "Creating, recreating and updating desktops works again while a desktop is running. The manager mistook a running desktop for a second dashboard and refused.",
        ),
    ),
    (
        "0.7.0",
        (
            "Desktops can have a Software app: search Ubuntu's packages, install, remove and update them without recreating the desktop.",
            "Packages added that way are kept when the desktop is recreated. Administrators allow it per desktop under Edit.",
            "The remote desktop viewer has a Trackpad mode, on by default on phones and tablets.",
            "What’s new in the header lists server and client changes; a dot marks a release you have not opened yet.",
            "Requesting a client update from a machine’s card says what the update brings.",
            "The server has its own version, separate from the client's.",
        ),
    ),
)
