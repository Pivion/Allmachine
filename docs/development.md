# Developing Allmachine

This guide is for people changing the code. [AGENTS.md](../AGENTS.md) has the same rules in the short form agents read first, and the [deployment guide](../deploy/README.md) covers running a server.

- [Set up](#set-up)
- [Check your change](#check-your-change)
- [The demo](#the-demo)
- [Where things live](#where-things-live)
- [Dashboard conventions](#dashboard-conventions)
- [Client conventions](#client-conventions)
- [Releasing](#releasing)
- [Deploying](#deploying)

## Set up

Use Linux with Python 3.11 or newer. PySide6 enables the client tests; without it they are skipped.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pip install 'PySide6-Essentials>=6.6,<7'
```

Node.js checks the syntax of the dashboard scripts and runs their tests. Docker with the Compose plugin is only needed to validate `compose.yaml` and to build the image.

## Check your change

Run all of these before committing:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
.venv/bin/python -m pip install ruff
.venv/bin/ruff check --isolated --select E4,E7,E9,F,I,B allmachine deploy/container tests
for script in allmachine/web/*.js; do node --check "$script"; done
node --test tests/web/*.test.mjs
bash -n deploy/container/prepare.sh
.venv/bin/python deploy/release/check_docs.py
git diff --check
docker compose --env-file /dev/null config --quiet
docker compose --env-file /dev/null -f deploy/compose.two-service.yaml config --quiet
```

The `checks` workflow on GitHub runs nearly the same on every pull request. A push to `edge-source` stores source without starting a workflow. The release workflow runs the checks on `edge-release` and `stable` before publishing.

One test module or test at a time:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests.test_linux_client.ServiceControlsTest
```

What the suite covers:

| Module | Covers |
| --- | --- |
| `tests/test_admin.py` | Accounts, settings, the update feed and change log |
| `tests/test_agent.py` | The desktop tool and worker jobs |
| `tests/test_job_files.py` | Files that go with a command and come back |
| `tests/test_desktops.py` | Desktop settings and the manager protocol |
| `tests/test_integrations.py` | Enrollment, the headless CLI and its updates |
| `tests/test_linux_client.py` | The Qt client, the graphical CLI, pause and prompt behaviour |
| `tests/test_shares.py`, `tests/test_workspace.py` | Folder sharing and storage |
| `tests/test_setup.py` | First-run setup, storage and the sign-in limit |
| `tests/test_single.py` | The single-container layout: settings, the dashboard's container, NFS shares |
| `tests/test_desktop_origin.py` | The separate cloud desktop address, one for all desktops or one for each, and the protocol number |
| `tests/test_self_deploy.py` | Redeploying from a Development desktop, with backup and rollback |
| `tests/test_server_update.py` | Signed server releases and the update feed |
| `tests/test_proxmox.py` | The Proxmox connection against a local TLS server, permissions and guest operations against a stand-in host |
| `tests/test_notify.py` | Messages through a stand-in Gotify: the token, what counts as news and who may send |
| `tests/test_truenas.py` | TrueNAS against a stand-in and a TLS server: the certificate, what is passed on, levels and steps that cannot be undone |
| `tests/test_homeassistant.py` | Home Assistant against a stand-in: what was chosen, the allowed actions and changing the setup |
| `tests/test_hosted.py` | How the dashboard's listeners are set up |
| `tests/test_windows_client.py` | What differs for the client on Windows; written to pass on Linux and on Windows itself |
| `tests/test_windows_share.py` | Sharing a folder from Windows: name rules everywhere, and on Windows the real file server against attempts to leave the folder |
| `tests/test_desktop_settings.py` | Which desktop settings apply at once and which recreate, the manager's limits step |
| `tests/test_apps.py`, `test_app_manager.py`, `test_app_open.py`, `test_app_permissions.py` | Cloud apps: publishing and approval, their containers, their own addresses, and what they may use |
| `tests/test_admin_tool.py` | `allmachine admin`: settings of computers and of the server |
| `tests/test_console_menu.py` | The client's menu in a terminal |
| `tests/test_bridge.py` | The sockets in a desktop's bridge folder |
| `tests/test_temporary.py` | The end of a temporary machine: no command goes on, whichever way it ends |
| `tests/test_presence.py` | What agents do and the message for all, from the server to the `allmachine` command in a desktop and on a computer |
| `tests/test_parallel_jobs.py` | Several jobs at once, and older clients and servers beside newer ones |
| `tests/test_deploys.py` | The history of deployments |
| `tests/test_seccomp.py` | The system calls a cloud desktop may use |
| `tests/test_tools.py` | The published `allmachine` command: versions, going back, and that it works with nothing but its own files |
| `tests/test_notes.py` | Notes of agents: what is kept, the three ways in, and `allmachine notes` on a computer and in a cloud desktop |
| `tests/test_retired.py` | Deleting what the removed agent chat left on the server and on a computer |
| `tests/test_tunnels.py` | Port tunnels end to end: real sockets on both ends through the real broker, TCP and UDP, the allowed ports, closing |
| `tests/test_base_image.py` | The base image: what is taken out of it, and the comparison with what it was made from |
| `tests/test_release_review.py` | The security review a release candidate needs, what gets a version, the release notes and the release workflow |
| `tests/test_windows_setup.py` | The Windows `.exe` as the dashboard joins it, what gets into the image, and temporary machines on Windows |
| `tests/test_windows_runtime.py` | The bundled Windows runtime's entry program, and the installer's use of a published runtime |
| `tests/test_windows_vm.py` | The Windows answer file and its build tool; the ISO build itself runs where `xorriso` is installed |
| `tests/web/*.test.mjs`, `tests/test_web.py` | The dashboard's JavaScript, run with Node's own test runner against a small stand-in for the browser (`tests/web/dom.mjs`); the Python test runs them as part of `unittest` |

Four tests need a real FUSE mount and are skipped unless `TEST_FUSE=1` is set in a normal Linux session with `/dev/fuse`.

The tests of the dashboard scripts cover only part of them, and their stand-in for the browser draws nothing. Verify dashboard changes by hand in the demo too, in light and dark themes and at a phone width.

## The demo

```sh
./demo --port 8791
```

The demo serves the dashboard on loopback with temporary sample projects, a sample server and one sample machine. It never touches a production database.

Its limits matter when testing: it shows two sample cloud desktops that cannot be opened, and has no jobs, no HTTPS and no Settings. To see those parts of the home page, set `current` and `adminData` to sample values in the browser console and call `draw()`; set `busy = true` first so the 1.5-second poll does not overwrite them.

## Where things live

| Path | Role |
| --- | --- |
| `Dockerfile`, `compose.yaml` | One image, started as one container: the manager, which creates the dashboard and the cloud desktops |
| `deploy/container/entry.py`, `single.py` | Picks the part a started container plays, and turns the manager's own settings into the dashboard's container description |
| `deploy/compose.two-service.yaml` | The older two-service layout, still supported |
| `allmachine/server.py`, `hosted.py` | Authenticated API, job queue, the HTTP and LAN HTTPS listeners and the cloud desktop listener |
| `allmachine/sites.py`, `stream.py` | The addresses the server answers on, and streaming cloud desktops from their own address |
| `allmachine/accounts.py`, `control.py`, `devices.py` | Users and sessions, the control channel for cloud desktops, machine enrollment |
| `allmachine/release.py`, `selfupdate.py` | Server version and change log, release signing keys, the protocol minimum, signed server updates |
| `allmachine/web/` | Dashboard: `app.js` (home page), `admin.js`, `desktops.js`, `integrations.js`, `settings.js`, `apps.js` (cloud apps), `theme.js`; the notes page (`notes.*`), the browser terminal (`terminal.*`) and the remote desktop viewer (`remote.*`) |
| `allmachine/desktops.py`, `deploy/container/manager.py` | Desktop settings and the only service with the Docker socket |
| `allmachine/linux.py`, `client.py` | Qt client and its connections, on Linux and Windows |
| `allmachine/headless.py`, `console_menu.py`, `desktop_cli.py` | The `allmachine` command for headless and graphical installs |
| `allmachine/updates.py`, `download.py` | Client version, client change log, client update verification and the client packages |
| `allmachine/storage.py`, `shares.py`, `machine_folders.py`, `share_fs.py` | Server and client folders |
| `allmachine/agent.py`, `job_files.py`, `worker.py`, `deploy/container/agent.py` | The desktop tool and worker jobs |
| `allmachine/apps.py`, `app_spec.py`, `app_calls.py`, `app_proxy.py`, `deploy/container/app.py`, `app_control.py`, `app_host.py` | Cloud apps |
| `allmachine/tunnels.py`, `deploy/container/tunnel.py` | Port tunnels |
| `allmachine/proxmox.py`, `deploy/container/vm.py` | Proxmox connections and `allmachine vm` |
| `allmachine/wire.py` | WebSocket connections this server opens itself |
| `allmachine/truenas.py`, `deploy/container/nas.py` | TrueNAS and `allmachine nas` |
| `allmachine/homeassistant.py`, `deploy/container/home.py` | Home Assistant and `allmachine home` |
| `allmachine/notify.py`, `deploy/container/notify.py` | Messages through Gotify and `allmachine notify` |
| `allmachine/notes.py`, `deploy/container/notes.py` | Notes that agents share |
| `allmachine/presence.py` | What each agent is doing, told from its commands, and the message for all of them |
| `allmachine/deploys.py` | The history of deployments |
| `allmachine/tools.py`, `deploy/container/command.py` | The `allmachine` command that running desktops take from the server |
| `deploy/base/` | The base of the image, without what may not be passed on |
| `deploy/windows/`, `allmachine/windows_setup.py` | A Windows virtual machine for testing, the Windows runtime and the setup program |
| `deploy/container/` | Scripts that run inside the containers |

## Dashboard conventions

- **Cards are kept, not rebuilt.** `draw()` in `app.js` runs on every state change. `sync()` keeps a card's element while its signature is unchanged, so open menus, dropdowns and clicks in progress survive. Put everything a card shows into its signature. Values that change constantly, such as usage figures, are updated in place after `sync()`.
- **Cards are uniform.** Every card in a section has the same lines and controls. Show an unavailable control disabled with a tooltip (`unavailable()`), not missing. Keep card text on one line (`line()`).
- **Management lives in the card menu.** Pass controls to `cardShell()`; `admin.js` and `desktops.js` supply them through `machineAdminControls()` and `desktopAdminControls()`.
- **Confirm with `ask()`**, never `window.confirm`. It returns a promise and takes the confirm and cancel labels.
- **`settings()` reloads data, `openSettings()` shows the Settings view.** Home page actions call `settings("message")` so they stay on the home page.
- **Plain DOM and CSS.** There is no build step and no framework. Support the light and dark themes in `style.css`.

## Client conventions

- **Never block the Qt thread.** Run slow work through `self.background(job, ok, fail)`.
- **Stop services before disruptive actions with `pause_for()`.** It pauses the worker, remote desktop and terminal, asks, and resumes on cancel or failure. Prompts that paused something expire after `PROMPT_SECONDS`.
- **Errors are sentences with a next step.** Raise `ValueError` or `OSError` with text the user can act on; connection failures go through `client.network_failure()`.
- **The graphical and headless clients share most features.** When you add a setting or command, add it to both parsers in `headless.parser()` and to the menu in `console_menu.py`, and test all three.
- **Keep the update contract.** Installed clients accept exactly the files in `updates.MODULES`. `download.py` folds extra modules into those files; do not add a seventh file.
- **Keep consent local.** Remote access defaults to off, and enabling it asks on the machine itself.

## Releasing

Only what is published on edge or stable has a version. In between, a server deployed from a commit shows the last version and a build number, such as `0.52.0 build 1260`: the number of commits up to the deployed one.

1. **While developing,** say what changed in a line of `SERVER_NEXT` in `allmachine/release.py`, which covers the dashboard, the manager and the desktop image. For a change to the client package, add one to `NEXT` in `allmachine/updates.py` as well, and mention the new client in `SERVER_NEXT`. Leave the versions alone. **What’s new** shows these lines on a server that runs a build. A client is offered a build only while `NEXT` says something, so a change to the server alone does not make every client update.
2. Run the checks above.
3. Update `README.md`, `docs/usage.md` and `deploy/README.md` when behaviour or wording changes. Run `python deploy/release/check_docs.py` to catch broken links, missing anchors and unused or undescribed pictures.
4. **Push source** with `git push origin HEAD:refs/heads/edge-source` as often as needed. Pending notes accumulate across commits. No workflow runs and neither version changes.
5. **For an edge release**, run `python deploy/release/release.py prepare --since vX.Y.Z --server feature` with the last stable tag. Choose `fix` for fixes or small changes. Add `--client feature` or `--client fix` only if the client changed. Each component gets one bump for the batch, starting from its latest version including earlier edge releases. Commit the prepared files.
6. **To publish**, push the prepared commit with `git push --atomic origin HEAD:refs/heads/edge-source HEAD:refs/heads/edge-release`. For a stable candidate, first complete and commit both reviews on the prepared version. After the candidate is published, push that exact commit to `stable` without another bump. See [From edge to stable](../deploy/release/README.md#from-edge-to-stable).

## A Windows virtual machine that installs itself

Work on a Windows client needs a Windows machine that can be thrown away and made again the same way. `deploy/windows/` holds what makes one on a connected Proxmox host:

| File | What it is |
| --- | --- |
| `autounattend.xml` | The answer file, as a template: disk layout, edition, VirtIO drivers during setup, one local administrator, one automatic sign-in |
| `allmachine-setup.ps1` | Runs at that first sign-in: VirtIO guest tools with the QEMU guest agent, the OpenSSH server with your public keys and no password sign-in, Remote Desktop, no sleeping. It fetches nothing by itself |
| `devvm.py` | `build` renders both into a small ISO; `create` uploads it, creates the virtual machine, starts it and waits until it answers |

Run it in a cloud desktop that was given the Proxmox permissions create, power and full control, with a Windows 11 ISO and the `virtio-win` ISO on a storage of the host (`allmachine vm templates` lists them), and with `xorriso` installed (`allmachine software install xorriso`):

```sh
python3 deploy/windows/devvm.py build --account dev --computer windows-dev
python3 deploy/windows/devvm.py create windows-dev \
    --windows local:iso/Win11_26H2_English_x64.iso --drivers local:iso/virtio-win.iso
```

`build` takes `~/.ssh/id_ed25519.pub` unless `--key FILE` names other public keys. It makes a random password for the account once and keeps it, with the ISO, in `~/.local/share/allmachine/windows-vm/`, readable by you only: the rendered answer file contains that password, so neither file belongs in the repository. The password is for the console and Remote Desktop; SSH takes keys only. `create` presses a key through the Proxmox API for the "Press any key to boot from CD" prompt, then waits for the guest agent to report an address, which takes 15 to 30 minutes. `C:\allmachine-setup.log` in the guest says what the setup did.

The edition is installed with Microsoft's published generic key, which does not activate Windows. Give `--product-key` for another edition or your own key.


## The base image

`deploy/base/` makes the image that the `Dockerfile` starts from: the Selkies desktop without Google Chrome and RAR, which may not be passed on. Deleting them in a later layer would still publish them in the layers below, so `deploy/base/Dockerfile` removes them (`trim.sh`) and copies what is left into an image that starts from nothing. That makes one large layer. It is published apart from the releases and named by digest, so an update of Allmachine does not download it again.

`trim.sh` also stops at any package that Ubuntu does not count as free, or that does not come from Ubuntu, unless it is on the short list there. Before adding one to that list, read its licence: may it be included in other software and passed on? Then name it in [THIRD-PARTY.md](../THIRD-PARTY.md).

To change the base, such as for a newer Selkies image: edit the digest in `deploy/base/Dockerfile`, then start the `base-image` workflow by hand with the next number. It builds the image, compares every file and setting with what it was made from, looks through all layers for the removed programs, installs Chrome from Google the way a desktop does, and publishes `:base-<number>`. Its summary shows the `FROM` line for the `Dockerfile`. A published base is never replaced; a change gets the next number.

## The Windows runtime

A Windows PC gets the client without setting up Python. Two published files make that possible:

| File | Built from | What it is |
| --- | --- | --- |
| Runtime, a zip | `deploy/windows/runtime/` | A `python.exe` and a `pythonw.exe`, made with PyInstaller, that carry Python, Qt and the other packages and behave like the interpreter's own for what the client uses (a script, `-c`, `-m`) |
| Setup program | `deploy/windows/setup/` | A window that installs and removes the client, written in C# for the .NET Framework that Windows has |

The client's own files are deliberately in neither. They come from the server that hands out the client, and client updates keep replacing them; the two files change only when a dependency or the setup program does.

`allmachine/windows.json` records the address and SHA-256 of both. While it says `null`, the dashboard offers no `.exe`, and the PowerShell commands use a Python on the computer. With a record:

- the image build fetches both files (`deploy/container/windows_files.py`), and `allmachine/windows_setup.py` joins them with this server's client into `Allmachine-Setup.exe` when somebody downloads it,
- the install command and the temporary machine's command fetch the runtime from its published address.

Nothing with another SHA-256 is accepted, so a published file is never replaced; a change gets the next number. An installation made from Python earlier stays that way with the command, and moves to the runtime with the `.exe`.

To publish, start the `windows-runtime` workflow by hand with the next number. It builds on a Windows runner, checks both, and publishes a release `windows-runtime-<number>`. Its summary shows what to put into `windows.json`. The files are not signed.

To build locally on Windows, from the repository:

```powershell
pip install -r deploy/windows/runtime/requirements.txt
python -m PyInstaller --noconfirm --distpath build/runtime --workpath build/work deploy/windows/runtime/allmachine.spec
powershell -ExecutionPolicy Bypass -File deploy/windows/setup/build.ps1 build/setup.exe
```

## Versions and the protocol

Allmachine is released as the server. "Allmachine 0.13" is a server version: the Git tag, the GitHub release and the image tag all carry it. Everything else has a version of its own and travels inside or beside a server release.

| What | Where its version is | Released |
| --- | --- | --- |
| Server: dashboard, manager and desktop image | `SERVER_VERSION` in `allmachine/release.py` | As the release itself |
| Linux and Windows client, and command line | `VERSION` in `allmachine/updates.py` | Inside the server image; each client updates from its own server |
| A further client that is a program of its own | Its own version, same bump rules | Inside the server image, or through that platform's own channel |
| A plugin for another system | Its own version, in its own repository | On its own schedule, never in the server image |

A build that is not published has no version of its own: it shows the last one and a build number. The client's manifest names the build beside the version, so that clients from before 0.31.0, which know no builds, go on as before and are offered the next version.

The Linux and Windows clients share one version, so a fix for either is offered to both. When a server release carries a new client version, say so in its `SERVER_CHANGES` entry, by a line in `SERVER_NEXT`: the published release notes are that entry.

What keeps these working together is not matching version numbers but the protocol number, `PROTOCOL` in `allmachine/common.py`. It is one whole number for the interface that programs use: the API calls and sockets of clients, the command line and plugins.

- Every request from a program carries it in the `Allmachine-Protocol` header. Browsers send none. A program from before the number existed sends none either and counts as 1.
- The server serves protocols from `PROTOCOL_MINIMUM` (in `allmachine/release.py`) up to its own `PROTOCOL`. Outside that range it answers 426 with a sentence saying which side to update, and closes sockets. The update endpoints stay open, so an old client can still fetch its update.
- `client-info` reports the range as `protocol: {current, minimum}`.
- Raise `PROTOCOL` only for a change that would break an older program: a removed or renamed call, a field whose meaning changed, a new required step. Adding a call or an optional field does not need it. Prefer adding over changing.
- Raise `PROTOCOL_MINIMUM` later, and separately, when the old way is finally removed. Between the two, the server serves both.
- A plugin states the lowest protocol it needs and checks `client-info` before relying on anything newer.

Before 1.0 the protocol, the container's settings and the data folder layout may still change between releases, each time with a note. 1.0 is the promise that they no longer do without a 2.0; it is meant to follow a second client, once the protocol has carried one.

## Deploying

The running application is separate from the checkout; committing publishes nothing. Source goes to `edge-source`. Pushing a prepared commit to `edge-release` publishes an edge build. Pushing an approved candidate to `stable` publishes a stable release. The default branch is `stable`, so visitors see the stable source and new clones start there. In outline:

1. Check that no jobs are active and warn people using the desktop: replacing the dashboard briefly disconnects browsers and PC mounts.
2. Back up the compose file, the data folder (at least its database), the cloud desktops' home volumes, the data volumes of cloud apps and the previous image.
3. Get the new image: `docker compose pull` for a published one, or build it under the name the compose file uses.
4. Run `docker compose up -d`. Compose replaces the manager, and the manager replaces the dashboard. Running desktops keep their containers.
5. Verify the served version, the public and LAN routes, storage and that desktops were not recreated.

On a host that set `SELF_DEPLOY_SOURCE`, a cloud desktop at the Development control level does steps 3 and 4 with `allmachine admin deploy <commit>`, after backing up the compose files, the database and the previous image. It does not back up home volumes. The older two-service layout builds with `docker compose build` and replaces both services with `docker compose up -d --wait`.

Test container changes in a separate Compose project with its own image tag, ports and volumes. Never mount production homes or databases into a test. See [Updates and recovery](../deploy/README.md#updates-and-recovery).
