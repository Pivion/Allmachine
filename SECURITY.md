# Security

Allmachine runs Linux desktops, holds a Docker socket and lets agents run commands on your computers. Problems in it can be serious, so reports are welcome and taken seriously.

## Reporting a vulnerability

Please report privately, not in a public issue:

1. Open the repository's **Security** tab on GitHub.
2. Choose **Report a vulnerability** and describe what you found.

Include what you can of:

- the version (the server panel on the dashboard shows it; `allmachine --version` shows a client's, on Windows its **Updates** page),
- how Allmachine is installed (the compose file with secrets and addresses removed),
- the steps to reproduce, and what an attacker gains,
- whether you have seen it used.

You will get an answer as soon as the maintainer can read it. This is a small project maintained in spare time, so there is no guaranteed response time and no bounty. A fix is released first and the report is credited afterwards, unless you ask not to be named.

## What counts

Reports are most useful where the software breaks a promise it makes. The ones it makes:

- **Only the manager can reach Docker.** The dashboard and the cloud desktops cannot. The manager accepts a short list of named operations and never a command, a host path or an image name from the dashboard. The one exception is the short-lived container the manager starts to install a release or to redeploy, on hosts that allowed it.
- **A cloud desktop cannot manage Allmachine** unless an administrator gave that desktop a control level. At no level below Development, which [can do anything by design](#what-is-by-design), can it raise a control level, create or promote an administrator, attach an NFS share, approve a cloud app, change Proxmox connections and permissions, or delete a home for good: those are for a person on the dashboard. It cannot act on a desktop with a higher level than its own.
- **A cloud desktop cannot read another desktop's home**, the dashboard's data or the Docker socket.
- **A cloud desktop reaches Proxmox only through its permissions.** The API token never leaves the dashboard, a desktop cannot change what it was given, and without the permission for existing guests or for full control it cannot act on a virtual machine or container Allmachine did not create.
- **A cloud desktop or cloud app can send messages through Gotify only where that was allowed**, 20 an hour and under its own name. It cannot read the token or change where messages go. What Allmachine itself reports of a command holds the name of a program only if it looks like one.
- **A cloud desktop or cloud app reaches only the Home Assistant devices that were chosen**, with the actions of its level, and never the access token. The exceptions are a desktop that may change the setup and one at the Development level, [by design](#what-is-by-design).
- **A cloud desktop or cloud app uses TrueNAS only up to its level**, and never gets the API key. Below **Change anything** it never gets a password that TrueNAS stores either; at that level [fields named like one are blanked](#what-is-by-design). Below **Change anything** it can delete nothing but snapshots it took itself, and a cloud app nothing at all.
- **A temporary machine gets nothing but its own channels.** Its key cannot open the dashboard, a cloud desktop, a project or another machine, it stops working at the end time on every channel, a command that still runs is ended, and nothing of it stays on the computer. What a command set up elsewhere on that computer, such as a scheduled task or a service, is not undone. This is done by the client on that computer: a command that stops the client on purpose, or a client that is killed or suspended, is not covered.
- **A registered computer gives no access until its owner allows it there:** agent commands, the browser terminal, remote desktop, port tunnels, remote configuration and remote updates are separate switches on that computer, off by default. Folders are on, but nothing is shared until it is chosen. The exception is a virtual machine or container that a cloud desktop registers through Proxmox: it starts with agent commands, the terminal and remote updates on.
- **Windows with administrator rights stay out of reach of a viewer** on a Windows computer until somebody allows it there with Windows' own permission prompt. Then only an administrator of the dashboard gets it, with their password, for the viewer that is open. A program that runs as the ordinary user on that computer, such as an agent command, cannot use the helper for this to get administrator rights: the helper takes only events that the dashboard signed for this run of it, in their order and at most two seconds old, and neither it nor its key can be changed without administrator rights.
- **A port tunnel reaches only published ports**, on `127.0.0.1` of the computer that published them. On the other end a port only listens on `127.0.0.1`, where that computer's owner switched port tunnels on.
- **A cloud app gets only what a person allowed.** It runs in a container of its own without network access, a new one does not run until an administrator starts it, and only administrators can open one. The client shows apps, opens them and presses the buttons an app offers, also with a saved sign-in; everything that decides about an app needs the dashboard.
- **Roles hold.** A viewer cannot do what an operator can, and an operator cannot do what an administrator can.
- **Updates installed from the dashboard are only installed if signed** by a key that shipped with the running image, and only for an image named by digest. The channel is a setting of the dashboard, so the signature vouches for a release and not for it being a stable one. Updating on the host with `docker compose pull` instead trusts the registry and the tag in your compose file.
- **Folder sharing stays inside the folder** that was shared, for as long as the sharing account is allowed.

## What is by design

These are deliberate, documented, and not vulnerabilities by themselves:

- People who can open the same cloud desktop share its windows, files and signed-in accounts.
- Who controls windows with administrator rights through the remote desktop can do anything on that computer. Where it was allowed, that includes the dashboard itself, its administrators and cloud desktops at the Development level. A program that runs as the ordinary user there gets no rights by it, but it can disturb: hold input back, open a window in the way, or show the viewer a false picture to have them click in the wrong place. On an administrator's account Windows itself does not promise to keep programs from administrator rights.
- Allowing agent commands on a computer lets agents run anything as that user on it. Files that go with a command, or come back, are for that one job: only the computer that runs it can fetch or leave them, with its own key, and only the app or the desktops that started it can read the result, for an hour.
- A cloud app was written by an agent, and nobody has checked its code. With a permission marked high risk it can do what that permission says.
- **A cloud desktop at the Development control level can do anything.** The level is for developing Allmachine itself, and it is insecure on purpose: the desktop signs a browser in to the dashboard as an administrator, takes every step that asks others for a password without one, such as making administrators or giving other desktops this level, and, on a host that set `SELF_DEPLOY_SOURCE`, replaces the code of Allmachine with its own. That code gets the Docker socket, so everyone who can open the desktop, and every program and agent in it, then has the host in their hands. None of the promises above hold against such a desktop. The one step still closed to it, deleting a home for good, guards against accidents and not against intent. The level is off unless an administrator chooses it, with their password. Never give it to a desktop on an installation whose data or host you would not hand over.
- An administrator of the dashboard is trusted. With the Full administration control level, so is the cloud desktop that was given it.
- Inside a cloud desktop there is no boundary between the desktop user and root. The desktop image leaves most system files owned by the desktop user, so a program in a desktop can run code as root in that desktop's container. What confines a desktop is its container: no Docker socket, no other desktop's home, no added privileges, a system call filter, and only the folders it was given.
- A cloud desktop with Proxmox permissions can do what was ticked for it, to the extent the API token allows in Proxmox. With **create** and **register** it can add machines that take agent commands, and with **api** it can do anything the token can except manage Proxmox users, tokens and permissions.
- A cloud desktop that may change anything on a TrueNAS has control over all data there, and can install apps on it. Accounts, keys and commands are refused to it, and fields of an answer that are named like a password are blanked. That goes by names, so it is no guarantee that every secret is caught. Steps that cannot be undone ask for a name, which guards against accidents and not against intent.
- A cloud desktop that may change the setup of Home Assistant can use every device there, since an automation can. Users, access tokens and add-ons are refused to it, which guards against accidents and not against intent.
- **What agents are doing is shared among them.** Every permanent registered computer's key, every cloud desktop with the shared workspace and everyone who may run commands can read which agents are there, which program each runs on which computer and in which project, the reason it gave, and the names of the shared projects. Arguments, paths and output are not kept in this list, and a desktop for administrators only is not named to others. The message to all agents is written by administrators and the Development level. Who an agent in a cloud desktop says it is, and which desktop it is in, is its own word.
- **Cloud desktops with the shared workspace run the `allmachine` command the server gives them**, as the desktop's user and never as root. Only the dashboard can write it. A desktop at the Development level can publish another one from a commit, which stays when the level is taken away, until an administrator goes back to the server's own under **Server updates** or the server is updated.
- The deployment history says who asked by name. A name is no proof: an administrator, or a desktop with the Full administration level, can choose one. Desktops are marked as such.
- Clients trust their server. An update of a client comes from it over HTTPS with a checksum and is not signed, and the Windows setup program is not signed either. Whoever controls the server can run code on every computer that takes an update from it.
- The host settings `MACHINE_FOLDERS`, `ALLOW_NFS_MOUNTS`, `SELF_DEPLOY_SOURCE` and `SELF_UPDATE` each grant something powerful to whoever can use it. The [deployment guide](deploy/README.md) says what.
- Whoever can run Docker on the host can do anything to Allmachine.

## Known limitation

Cloud desktops open from their own web address wherever one exists: on your network over direct HTTPS (port `DESKTOP_PORT`, 8792 by default), and through a reverse proxy once `DESKTOP_URL` is set. That address serves desktops and nothing else, so a page from inside a desktop cannot act as the dashboard.

Two limits remain:

- **Without `DESKTOP_URL`, desktops opened through `PUBLIC_URL` are still served from the dashboard's own address.** A page from inside such a desktop then runs with the dashboard's identity in the browser of whoever opens it. Set `DESKTOP_URL`, or only give access to a cloud desktop to people, and run programs in it, that you would trust with an administrator's session. A separate hostname is stricter than a separate port, because browsers share cookies between the ports of one host.
- **Cloud desktops share one desktop address unless `DESKTOP_URL` has a `*`.** A page in one desktop can then reach another desktop that the same person may open. With a `*`, each desktop has an address and a sign-in of its own. On your network, `https://<LAN_IP>:8792` is always shared.

## Supported versions

Only the latest release on the stable channel gets security fixes.
