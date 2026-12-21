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
- **A cloud desktop cannot manage Allmachine** unless an administrator gave that desktop a control level. Below Full administration it cannot raise a control level, act on a desktop with a higher level, or delete a home for good.
- **A cloud desktop cannot read another desktop's home**, the dashboard's data or the Docker socket.
- **A registered computer does nothing until its owner turns it on there:** agent commands, the browser terminal, screen sharing, shared folders, remote configuration and remote updates are separate switches on that computer.
- **Roles hold.** A viewer cannot do what an operator can, and an operator cannot do what an administrator can.
- **Updates are only installed if signed** by a key that shipped with the running image, and only for an image named by digest.
- **Folder sharing stays inside the folder** that was shared, for as long as the sharing account is allowed.

## What is by design

These are deliberate, documented, and not vulnerabilities by themselves:

- People who can open the same cloud desktop share its windows, files and signed-in accounts.
- Allowing agent commands on a computer lets agents run anything as that user on it.
- An administrator of the dashboard is trusted. With the Full administration or Development control level, so is the cloud desktop that was given it.
- The host settings `MACHINE_FOLDERS`, `ALLOW_NFS_MOUNTS`, `SELF_DEPLOY_SOURCE` and `SELF_UPDATE` each grant something powerful to whoever can use it. The [deployment guide](deploy/README.md) says what.
- Whoever can run Docker on the host can do anything to Allmachine.

## Known limitation

Cloud desktops are currently served from the same web address as the dashboard. A page served from inside a cloud desktop therefore runs with the dashboard's identity in the browser of whoever opens that desktop. Until desktops are moved to their own address, only give access to a cloud desktop to people, and run programs in it, that you would trust with an administrator's session if an administrator opens that desktop.

## Supported versions

Only the latest release on the stable channel gets security fixes.
