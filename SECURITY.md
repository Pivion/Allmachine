# Security

Allmachine runs Linux desktops, holds a Docker socket and lets agents run commands on your computers. Problems in it can be serious, so reports are welcome and taken seriously.

## Reporting a vulnerability

Please report privately, not in a public issue:

1. Open the repository's **Security** tab on GitHub.
2. Choose **Report a vulnerability** and describe what you found.

Include what you can of:

- the version (the server panel on the dashboard shows it; `allmachine --version` shows a client's),
- how Allmachine is installed (the compose file with secrets and addresses removed),
- the steps to reproduce, and what an attacker gains,
- whether you have seen it used.

You will get an answer as soon as the maintainer can read it. This is a small project maintained in spare time, so there is no guaranteed response time and no bounty. A fix is released first and the report is credited afterwards, unless you ask not to be named.

## What counts

Reports are most useful where the software breaks a promise it makes. The ones it makes:

- **Only the manager can reach Docker.** The dashboard and the cloud desktops cannot. The manager accepts a short list of named operations and never a command, a host path or an image name from the dashboard.
- **A cloud desktop cannot manage Allmachine** unless an administrator gave that desktop a control level. At no level can it raise a control level, create or promote an administrator, attach an NFS share or delete a home for good: the first three take an administrator's own password on the dashboard. It cannot act on a desktop with a higher level than its own.
- **A cloud desktop cannot read another desktop's home**, the dashboard's data or the Docker socket.
- **A cloud desktop reaches Proxmox only through its permissions.** The API token never leaves the dashboard, a desktop cannot change what it was given, and without the permission for existing guests or for full control it cannot act on a virtual machine or container Allmachine did not create.
- **A temporary machine gets nothing but its own channels.** Its key cannot open the dashboard, a cloud desktop, a project or another machine, it stops working at the end time on every channel, and nothing of it stays on the computer.
- **A registered computer does nothing until its owner turns it on there:** agent commands, the browser terminal, screen sharing, shared folders, remote configuration and remote updates are separate switches on that computer.
- **Roles hold.** A viewer cannot do what an operator can, and an operator cannot do what an administrator can.
- **Updates installed from the dashboard are only installed if signed** by a key that shipped with the running image, and only for an image named by digest. Updating on the host with `docker compose pull` instead trusts the registry and the tag in your compose file.
- **Folder sharing stays inside the folder** that was shared, for as long as the sharing account is allowed.

## What is by design

These are deliberate, documented, and not vulnerabilities by themselves:

- People who can open the same cloud desktop share its windows, files and signed-in accounts.
- Allowing agent commands on a computer lets agents run anything as that user on it.
- An administrator of the dashboard is trusted. With the Full administration or Development control level, so is the cloud desktop that was given it.
- Inside a cloud desktop there is no boundary between the desktop user and root. The desktop image leaves most system files owned by the desktop user, so a program in a desktop can run code as root in that desktop's container. What confines a desktop is its container: no Docker socket, no other desktop's home, no added privileges, a system call filter, and only the folders it was given.
- A cloud desktop with Proxmox permissions can do what was ticked for it, to the extent the API token allows in Proxmox. With **create** and **register** it can add machines that take agent commands, and with **api** it can do anything the token can except manage Proxmox users, tokens and permissions.
- The host settings `MACHINE_FOLDERS`, `ALLOW_NFS_MOUNTS`, `SELF_DEPLOY_SOURCE` and `SELF_UPDATE` each grant something powerful to whoever can use it. The [deployment guide](deploy/README.md) says what.
- Whoever can run Docker on the host can do anything to Allmachine.

## Known limitation

Cloud desktops open from their own web address wherever one exists: on your network over direct HTTPS (port `DESKTOP_PORT`, 8792 by default), and through a reverse proxy once `DESKTOP_URL` is set. That address serves desktops and nothing else, so a page from inside a desktop cannot act as the dashboard.

Two limits remain:

- **Without `DESKTOP_URL`, desktops opened through `PUBLIC_URL` are still served from the dashboard's own address.** A page from inside such a desktop then runs with the dashboard's identity in the browser of whoever opens it. Set `DESKTOP_URL`, or only give access to a cloud desktop to people, and run programs in it, that you would trust with an administrator's session. A separate hostname is stricter than a separate port, because browsers share cookies between the ports of one host.
- **Cloud desktops share one desktop address unless `DESKTOP_URL` has a `*`.** A page in one desktop can then reach another desktop that the same person may open. With a `*`, each desktop has an address and a sign-in of its own. On your network, `https://<LAN_IP>:8792` is always shared.

## Supported versions

Only the latest release on the stable channel gets security fixes.
