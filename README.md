# Allmachine

A small, single-user project launcher for Linux machines sharing a TrueNAS export. Pick a project from a laptop, start a build on another computer and come back to its log after closing the browser. The source stays on the NAS.

## Try it locally

With Python 3.11+ and the dashboard dependencies installed, run `./demo` from the checkout. Open **http://127.0.0.1:8790** in a browser. Use the exact address shown. If starting with a clean Python installation, set up a virtual environment first.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./demo
```

Select **Ridgeline → Main desktop → Build**, expand the job and refresh. Then select **Field Notes → Docker VM → Test**. The two workers are local threads that start real subprocesses in temporary sample directories. Ctrl+C ends the demo and removes those files. This loopback-only mode needs no NAS, proxy or credentials. Keep it off any reverse proxy.

## What runs where

| Component | Location | Role |
|---|---|---|
| Dashboard | Docker VM | Project list, machine availability, job selection and recent output |
| Agent desktop | One Selkies container | Persistent home for Codex, Claude Code and Hermes, reached from the dashboard |
| Worker | Each participating Linux machine | Validates the NFS mount, advertises tasks and runs jobs locally |
| Launcher | Linux clients | Opens an NFS folder, local editor, dashboard or Selkies |
| Projects | TrueNAS | One directory per project, mounted at `/mnt/projects` |

The browser only needs HTTPS. A laptop away from home can use the dashboard without mounting NFS. Local editing through the launcher requires access to the private share. Workers make outbound requests and keep working when a browser disconnects.

### Running an interactive application

A build or test needs only the worker. A live 3D editor needs a desktop stream from the computer rendering it. Set that machine's optional `screen` URL to an existing protected stream. **Open remote screen** opens that session. The central **Open Selkies** button always takes you to the shared agent desktop. Both links are independent of job execution.

## Homelab deployment

See [the setup guide](deploy/README.md) for NFS, Docker Compose, Nginx, Linux worker services, the launcher and access controls. The optional Selkies profile starts a base desktop. Install and sign in to the agent applications there separately. No account data, domain names or machine credentials are embedded in the code.

## Current scope

- The dashboard discovers top-level directories through workers. It stores job metadata and bounded output in local SQLite. It never needs a project mount itself.
- Individual workers run one task at a time. A project may have one queued or running job across workers. Editing through other apps is independent. Coordinate concurrent edits and use version control and snapshots.
- The scheduler accepts task names from the worker's local configuration. Anyone able to change a project's build scripts can influence what a trusted build runs. Only allow trusted projects and use a dedicated unprivileged user.
- No automatic power-on, unattended agent installation, remote GUI provisioning, offline source cache, editor-state migration or file sync. A selected worker must stay online. Running jobs are never automatically restarted on another host.

## Tests

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests -v
```
