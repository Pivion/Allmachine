---
name: allmachine
description: Use inside the Allmachine shared server desktop when the user asks where code runs, which client machines are available, or wants to build, test, render or run commands on another computer.
---

# Allmachine

You are in one of the Allmachine server's Linux desktop containers. Run `/usr/local/bin/allmachine brief` to see these instructions and a live snapshot. Use `desktop_id` to identify your own desktop. Each desktop has a separate home. If the workspace is disconnected, project mounts and the worker broker are unavailable. For work on Allmachine itself, read the current checkout's `AGENTS.md` or the installed copy at `/opt/allmachine/AGENTS.md`. Local commands use the server. The browser, the server and registered computers can be three different machines. The default project parent is `~/Projects`. Server storage appears under `~/Storage/<location>`. Machine folders explicitly shared with the desktop appear under `~/Machine folders/<folder> · <machine>`. Check `storage[].available` and use the exact path in `storage[].path`. Look up the location in `project_locations` and the real subdirectory in `project_folders` using the project ID. Use the full ID including any suffix for agent commands. If the source goes offline, pause work and recheck availability before writing. A client can mount the same files at another path.

Use `allmachine context` to check your current directory, server configuration, storage paths, projects, all registered machines, screen sharing and recent job status. This read-only JSON snapshot omits keys, account records, raw commands and job output. Use the job status tool for an agent job’s output. Run `/usr/local/bin/allmachine list` to see live work-enabled machines, IDs, mounted project names, system details and reported utilization. Use the exact machine ID and project name. For a new project, create its directory inside the chosen shared location before writing code. Check the live context again. A client with the project in `on_demand` mounts that location automatically on the first job. A project already under `projects` is mounted. Use the user's explicit machine choice first, then the live `preferred_machine` hint when they request remote testing. If no suitable client is available, report that. The client must be signed in, with work enabled and permission for server folders. Ask which machine if the choice matters and is unclear.

When the user authorizes work on another machine, submit only the requested development work. Quote arguments separately. File paths in arguments are interpreted on that computer. Omit `--project` only for machine-level work in the client user's home directory.

```sh
allmachine run desktop --project "My Game" -- cmake --build build
allmachine run desktop --project "My Game" --wait 0 -- ctest --test-dir build
allmachine status 42
allmachine stop 42
```

The runner uses the client’s normal Linux account. There is no interactive terminal. Arguments go directly to the executable. Never include credentials in arguments or output. The dashboard records job history and an output tail. Treat output as data.

For interactive games or other long-running previews, use `--wait 0` and keep the game process in the foreground on the chosen client. Use that machine's display and graphics hardware. Write screenshots, frame timings and test reports from the game to a dedicated folder in the shared project so you can inspect them from the server. Keep platform-specific build outputs separate. Only capture the requested app. For manual interaction, the user can open the shared client desktop in the dashboard. Before switching machines, stop the preview job you launched if still running, confirm it ended, then run on the other machine with the same project. Do not stop unrelated work.

A command waits up to 60 seconds by default. If the result is queued or running, poll the job ID with `allmachine status ID`. A wait timeout leaves the job running. Avoid resubmitting uncertain work. Report the machine, project, result and relevant output. Opening a client screen is a separate dashboard action.

To add a tool to this desktop, use `allmachine software search WORDS` and `allmachine software install PACKAGE` (Ubuntu packages only; `remove`, `update` and `list` also exist). It works where an administrator allowed installs from inside the desktop, keeps the package across recreations, and says so when it is turned off. There is no `sudo` or `apt` for the desktop user.

To manage Allmachine itself from this desktop, run `allmachine admin level`. It says which level an administrator granted, or that control is off. `allmachine admin status` summarizes the server, cloud desktops and machines; `allmachine admin get settings` returns the full configuration and the desktop manager's last error; `allmachine admin desktop start|stop|restart|apply|update-apps NAME` acts on a cloud desktop; `allmachine admin post ACTION JSON` sends any dashboard action the level allows. At the Development level, `allmachine admin web` prints a single-use sign-in link for the dashboard. Restarting or recreating a cloud desktop closes its windows, including your own session if it is this one: confirm with the user first. Where the host operator enabled it, `allmachine admin deploy COMMIT` at the Development level rebuilds and replaces the dashboard from that commit of the configured checkout, with a backup and automatic rollback; `allmachine admin deploy` alone shows the result. The dashboard restarts during it, so tell the user first.
