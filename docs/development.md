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

Node.js is only used to syntax-check the dashboard scripts. Docker with the Compose plugin is only needed to validate `compose.yaml` and to build the image.

## Check your change

Run all of these before committing:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
for script in allmachine/web/*.js; do node --check "$script"; done
git diff --check
docker compose --env-file /dev/null config --quiet
```

One test module or test at a time:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest tests.test_linux_client.ServiceControlsTest
```

What the suite covers:

| Module | Covers |
| --- | --- |
| `tests/test_admin.py` | Accounts, settings, the update feed and change log |
| `tests/test_agent.py` | The desktop tool and worker jobs |
| `tests/test_desktops.py` | Desktop settings and the manager protocol |
| `tests/test_integrations.py` | Enrollment, the headless CLI and its updates |
| `tests/test_linux_client.py` | The Qt client, the graphical CLI, pause and prompt behaviour |
| `tests/test_shares.py`, `tests/test_workspace.py` | Folder sharing and storage |
| `tests/test_setup.py` | First-run setup |

Four tests need a real FUSE mount and are skipped unless `TEST_FUSE=1` is set in a normal Linux session with `/dev/fuse`.

The dashboard scripts have no automated tests beyond the syntax check. Verify dashboard changes by hand in the demo, in light and dark themes and at a phone width.

## The demo

```sh
./demo --port 8791
```

The demo serves the dashboard on loopback with temporary sample projects and two sample machines. It never touches a production database.

Its limits matter when testing: it has no desktops, no jobs, no HTTPS and no Settings. To see those parts of the home page, set `current` and `adminData` to sample values in the browser console and call `draw()`; set `busy = true` first so the 1.5-second poll does not overwrite them.

## Where things live

| Path | Role |
| --- | --- |
| `Dockerfile`, `compose.yaml` | One image, started as one container: the manager, which creates the dashboard and the cloud desktops |
| `deploy/container/entry.py`, `single.py` | Picks the part a started container plays, and turns the manager's own settings into the dashboard's container description |
| `deploy/compose.two-service.yaml` | The older two-service layout, still supported |
| `allmachine/server.py`, `hosted.py` | Authenticated API, job queue, HTTP and LAN HTTPS listeners |
| `allmachine/web/` | Dashboard: `app.js` (home page), `admin.js`, `desktops.js`, `integrations.js`, `settings.js` |
| `allmachine/desktops.py`, `deploy/container/manager.py` | Desktop settings and the only service with the Docker socket |
| `allmachine/linux.py`, `client.py` | Qt client and its connections |
| `allmachine/headless.py`, `console_menu.py`, `desktop_cli.py` | The `allmachine` command for headless and graphical installs |
| `allmachine/updates.py`, `download.py` | Version, change log, update verification and the client packages |
| `allmachine/storage.py`, `shares.py`, `machine_folders.py`, `share_fs.py` | Server and client folders |
| `allmachine/agent.py`, `worker.py`, `deploy/container/agent.py` | The desktop tool and worker jobs |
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
- **The graphical and headless clients share most features.** When you add a setting or command, add it to both parsers in `headless.parser()` and test both.
- **Keep the update contract.** Installed clients accept exactly the files in `updates.MODULES`. `download.py` folds extra modules into those files; do not add a seventh file.
- **Keep consent local.** Remote access defaults to off, and enabling it asks on the machine itself.

## Releasing

1. Bump the version of what changed, following the version policy: a new feature raises the middle number and resets the last (`0.6.12` → `0.7.0`); a bug fix or a slight change to an existing feature raises the last number (`0.7.0` → `0.7.1`). Several changes released together take one bump, the larger of the two. There are two versions. `SERVER_VERSION` in `allmachine/release.py` covers the dashboard, the manager and the desktop image, and gets an entry at the top of `SERVER_CHANGES`. `VERSION` in `allmachine/updates.py` covers the client package; bump it only when the client changes, because every client is then offered an update.
2. Add an entry at the top of `SERVER_CHANGES` in `release.py` for a server change; the dashboard's **What’s new** shows it. For a client change, add an entry at the top of `CHANGES` in `updates.py`; What’s new shows that too. The client's Updates page and `allmachine update` show it, and a test checks that the first entry matches `VERSION`.
3. Run the checks above.
4. Update `README.md`, `docs/usage.md` and `deploy/README.md` when behaviour or wording changes. Run `python deploy/release/check_docs.py` to catch broken links, missing anchors and unused or undescribed pictures. Before a stable release, review every guide and picture against the product and record it with `--approve`; publishing to stable refuses without a current record. See [Publishing a server release](../deploy/release/README.md#documentation-review-before-a-stable-release).

## Deploying

The running application is separate from the checkout; committing or pushing publishes nothing. In outline:

1. Check that no jobs are active and warn people using the desktop: replacing the dashboard briefly disconnects browsers and PC mounts.
2. Back up the Compose configuration, the previous sources and image, and the dashboard database.
3. Copy the release into the deployment directory and build the image with `docker compose build`.
4. Replace the dashboard and manager with `docker compose up -d --wait`. Running desktops keep their containers.
5. Verify the served version, the public and LAN routes, storage and that desktops were not recreated.

Test container changes in a separate Compose project with its own image tag, ports and volumes. Never mount production homes or databases into a test. See [Updates and recovery](../deploy/README.md#updates-and-recovery).
