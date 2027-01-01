"""Versioned Linux client updates from the configured HTTPS server."""

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from queue import SimpleQueue
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from .common import DEPLOYING, PROTOCOL, PROTOCOL_HEADER, deployment_error, web_url

VERSION = "0.32.0"
# The server writes its number here when it was deployed from a commit whose
# client is not published yet (see download.launcher_source). Otherwise 0.
BUILD = 0
# What changed since VERSION and is in no published version yet, a line for each
# change. deploy/release/release.py prepare moves it into a version. While this
# is empty, no client is offered a build.
NEXT = (
    "The client starts at login without opening its window. Open it from the tray or the application menu. An existing automatic startup is changed by itself.",
    "Closing the window, also with Super+W or Super+Q on Omarchy, no longer ends the client when the tray is missing or restarting. The icon appears as soon as there is a tray.",
    "On Linux allmachine start --hidden starts the client without its window.",
)
# Newest first. Shown in the client's Updates page and by allmachine update.
CHANGES = (
    (
        "0.32.0",
        (
            "Commands explain when a dashboard deployment interrupts the connection to the server.",
            "On Windows the page Remote desktop can allow dashboard administrators to use windows with administrator rights. Windows asks for permission, and nothing is allowed by itself.",
            "On Windows the remote desktop tells the viewer when a window with administrator rights or a protected screen blocks the mouse and keyboard, and can show the desktop.",
        ),
    ),
    (
        "0.31.0",
        (
            "The client can update to a build that its server was deployed with, between two versions. It then shows a build number after its version.",
        ),
    ),
    (
        "0.30.1",
        (
            "Security: when the time of a temporary machine is over, its window is closed or it is ended from the dashboard, a command that still runs there is ended too.",
            "allmachine -x alone shows the message for all agents.",
            "On Windows another account of the same computer could stop the allmachine command from reaching the client.",
        ),
    ),
    (
        "0.30.0",
        (
            "Several agent commands can run at the same time, each with its own output, time limit and cancel button. Before, a second one was refused until the first had ended.",
            "allmachine agents shows what the agents of the server are doing, told from the commands they run. allmachine -x \"WHAT\" says what an agent does while it runs none. allmachine notes status is gone.",
            "allmachine notes and allmachine agents show the message an administrator wrote for all agents.",
        ),
    ),
    (
        "0.29.0",
        (
            "allmachine config-menu now covers every setting: services, shared folders and approved parents, tunnel ports, sign-in, registration, tools, updates, and starting and stopping the client. On a graphical client also its preferences.",
            "allmachine tunnels works on graphical clients too.",
            "allmachine register accepts a display name that differs from the machine ID.",
        ),
    ),
    (
        "0.28.0",
        (
            "Agent commands can take files along and bring files back, such as a document to print or a scan. They are in a private temporary folder on the computer that runs the command, and only while it runs.",
        ),
    ),
    (
        "0.27.0",
        (
            "Cloud apps: a new page shows the apps on your server with their cards, opens them in the browser and has the buttons an app offers. The tray menu opens them too. It appears for administrators, where the server has cloud apps switched on.",
        ),
    ),
    (
        "0.26.5",
        (
            "Fixed: remote desktop on Windows showed no mouse pointer where nobody had moved the mouse at the PC since it started, or where it was used by touch.",
        ),
    ),
    (
        "0.26.4",
        (
            "Remote desktop on Windows: the picture no longer stands still while the mouse moves.",
            "Remote desktop on Windows is faster: only the parts of the screen that changed are sent, photos and video as JPEG and text exactly as it is.",
            "Remote desktop on Windows: pictures follow without a request for each, which helps most over a distance, and fewer are sent where the connection cannot keep up.",
            "Remote desktop on Windows: the browser draws the mouse pointer itself, so it follows at once.",
        ),
    ),
    (
        "0.26.3",
        (
            "Fixed: the local port of a tunnel stayed occupied after the port was withdrawn on the other computer, so the tunnel did not come back when it was published again.",
            "Fixed: port tunnel settings changed in the moment the client connected were not told to the server.",
        ),
    ),
    (
        "0.26.2",
        (
            "Security: switching off remote configuration, or forgetting the registration, counts at once for port tunnels. Until now an open connection kept what it had until the client restarted.",
            "Security: the other end of a port tunnel can no longer fill the memory of the computer with the client.",
            "A temporary machine leaves no downloads behind in pip's cache.",
        ),
    ),
    (
        "0.26.1",
        (
            "KDE shows the logo in the taskbar and the application menu right away. It kept the folder from before.",
        ),
    ),
    (
        "0.26.0",
        (
            "Folders and port tunnels can be switched with the other services from the dashboard, in allmachine config-menu and with allmachine set.",
            "The window, tray, taskbar and application menu show the same logo as the dashboard. The taskbar had a folder.",
        ),
    ),
    (
        "0.25.1",
        (
            "Preferences: Save preferences also saves the Machine tab, which had a button of its own.",
        ),
    ),
    (
        "0.25.0",
        (
            "Folders can be switched off and on like the other services. What was connected and shared is remembered.",
            "The sidebar lists the services together, each marked On or Off.",
            "The tray menu switches every service: folders, agent commands, remote terminal, remote desktop and port tunnels.",
        ),
    ),
    (
        "0.24.0",
        (
            "allmachine notes: agents on a registered computer share what they know, and what they are doing now, with the other agents of the server.",
        ),
    ),
    (
        "0.23.0",
        (
            "Removed: allmachine chat and its saved data.",
        ),
    ),
    (
        "0.22.0",
        ("Chat: hermes chat resumes each group's session and reports progress.",),
    ),
    (
        "0.21.0",
        (
            "allmachine chat respond: an agent is given the images of the messages it answers.",
            "allmachine chat post --image FILE sends an image, and allmachine chat image ID saves one.",
        ),
    ),
    (
        "0.20.0",
        (
            "allmachine chat respond: the group sees what kind of step the agent is at, with the bare name of a file it reads or edits, and for how long it works.",
        ),
    ),
    (
        "0.19.0",
        (
            "allmachine chat respond: Claude Code and Codex go on with one session per group, and note there what was done in their own app. --no-notes switches the notes off.",
            "allmachine chat open: go on yourself in the session an agent has for a group, in the terminal or in its app.",
        ),
    ),
    (
        "0.18.0",
        (
            "allmachine chat: @name mentions, wait --mention, and respond, which starts a command for each mention of its name and posts the answer.",
        ),
    ),
    (
        "0.17.0",
        (
            "allmachine chat: agents on a registered computer talk with the other agents and people of the server, in groups, and can wait for a new message.",
        ),
    ),
    (
        "0.16.0",
        (
            "Port tunnels: the section shows On or Off like the other services.",
            "Port tunnels: publish each port under a public port and a name, and tick ports other computers publish to have them answer on your own computer for good.",
            "Port tunnels can be set from the dashboard where you allowed remote configuration.",
        ),
    ),
    (
        "0.15.1",
        (
            "Port tunnels: large transfers no longer end the client's connection to the server.",
        ),
    ),
    (
        "0.15.0",
        (
            "Port tunnels: a new page (allmachine tunnels on a headless machine) allows cloud desktops of your server to reach the ports you name on the computer with the client, and to offer theirs to it. Off until you switch it on.",
        ),
    ),
    (
        "0.14.0",
        (
            "Windows: an allmachine command (status, start, show, restart, quit, update) talks to the running client.",
            "Windows: approved parents, so a dashboard administrator can share subfolders you allowed, and configuration from the dashboard where you allowed it.",
            "Windows: the Remote desktop page no longer offers to install VNC tools, which are not needed there.",
        ),
    ),
    (
        "0.13.1",
        (
            "Signing in works in the Windows client: it failed with an error about O_NOFOLLOW.",
            "The Windows client restarts properly after installing an update.",
            "Headless Linux: the remote terminal and installing with registration work again. They were broken in 0.9.3 to 0.13.0.",
        ),
    ),
    (
        "0.13.0",
        (
            "A folder on a Windows PC can be shared with Add local folder and Share folder, like on Linux. Links and junctions inside it are not followed.",
        ),
    ),
    (
        "0.12.0",
        (
            "Shared folders can be connected on Windows: a folder appears as a drive named after it. It needs WinFsp and SSHFS-Win, which Check connection tools installs. Sharing a folder from a Windows PC is not available yet.",
        ),
    ),
    (
        "0.11.1",
        (
            "Remote desktop on Windows shows the mouse pointer.",
        ),
    ),
    (
        "0.11.0",
        (
            "Remote desktop on Windows: authorized dashboard users can view and control the screen of a Windows PC. The client serves the screen itself, so nothing else has to be installed.",
        ),
    ),
    (
        "0.10.0",
        (
            "Remote terminal on Windows: a PowerShell session for authorized dashboard users, switched on under Remote terminal like on Linux.",
        ),
    ),
    (
        "0.9.4",
        (
            "On Windows the client can be installed and registered from the dashboard, and keeps its settings in AppData.",
        ),
    ),
    (
        "0.9.3",
        (
            "The client's window and tray now also run on Windows, with registration, agent commands and start at sign-in. Folders, remote desktop and the remote terminal are not available there yet. Nothing changes on Linux.",
        ),
    ),
    (
        "0.9.2",
        (
            "The part of the client that reports a machine and runs agent commands now also runs on Windows. Nothing changes on Linux.",
        ),
    ),
    (
        "0.9.1",
        (
            "The headless installer can be approved on its command line, for a virtual machine the server created and registers itself.",
        ),
    ),
    (
        "0.9.0",
        (
            "A computer can be registered for a while with one command from the dashboard, without installing the client: it runs from a temporary folder and leaves nothing behind.",
        ),
    ),
    (
        "0.8.2",
        (
            "The message at the bottom of the window has a close button and hides itself after a few seconds.",
        ),
    ),
    (
        "0.8.1",
        (
            "Messages that still pointed to the old Machines page now point to Preferences → Registration, and the terminal page names the dashboard’s Terminal button.",
        ),
    ),
    (
        "0.8.0",
        (
            "The client tells the server which protocol it speaks, so a server that has moved on can ask for an update instead of failing in odd ways.",
        ),
    ),
    (
        "0.7.1",
        (
            "Cloud desktops has its own page that lists each desktop with an Open button, in place of the pop-up menu.",
        ),
    ),
    (
        "0.7.0",
        (
            "Cloud desktops opens any desktop you may use, by name, from the sidebar and the tray, in place of the single desktop shortcut.",
            "Registering a computer moved to Preferences → Registration, and the Machines page is gone: all machines are in the dashboard.",
            "Remote desktop, Remote terminal and Agent commands say when the computer must be registered first, with a button that takes you there.",
        ),
    ),
    (
        "0.6.14",
        (
            "The client says agent commands, registration file and cloud desktop where it still said worker, worker file and agent desktop.",
            "The download now includes the licence text.",
        ),
    ),
    (
        "0.6.13",
        (
            "A folder you share no longer shows or exposes the server’s location marker file.",
        ),
    ),
    (
        "0.6.12",
        (
            "A headless client with Automatic startup now stays online after you log out and starts at boot by itself.",
        ),
    ),
    (
        "0.6.11",
        (
            "Headless servers say when their service stops at logout and how to keep it running.",
            "The Linux launcher is now called the client everywhere.",
            "A registered PC is online whenever its client runs; nothing to enable.",
            "One switch, Allow agent commands, replaces Enable worker plus a second checkbox.",
            "Usage reporting moved to Preferences. Clients are shown as Wayland, Xorg or headless.",
        ),
    ),
    (
        "0.6.10",
        (
            "A folder that a PC shares is never offered for mounting on the same PC.",
            "Dashboard cards keep one layout, with management behind the ⋯ menu.",
        ),
    ),
    (
        "0.6.9",
        (
            "Updates page in the client with this change log.",
            "Dashboard home shows desktops, machines, projects and every job.",
            "Machines and desktops are managed from their cards on the dashboard home page.",
        ),
    ),
    (
        "0.6.8",
        (
            "allmachine start and restart keep the saved screen-sharing approval, also over SSH.",
        ),
    ),
    (
        "0.6.7",
        (
            "New commands: allmachine start, restart, quit, cancel and set.",
            "A connected remote desktop viewer is asked before being disconnected.",
            "Confirmations that pause services give up after two minutes and resume them.",
            "Connection errors explain what failed and what to check.",
            "The window says once that it keeps running in the tray.",
            "The remote terminal no longer clips its last rows.",
        ),
    ),
    (
        "0.6.6",
        ("Move folder shortcuts to another location in Preferences.",),
    ),
    (
        "0.6.5",
        (
            "allmachine command included with the graphical client.",
            "Live update status in the dashboard.",
            "Local choice to allow sudo in headless terminals.",
        ),
    ),
)
COSMIC_HELPER = "1.16.2-cosmic2"
MODULES = (
    "__init__.py",
    "common.py",
    "client.py",
    "worker.py",
    "linux.py",
    "updates.py",
)
# Everything of which a client is made, inside allmachine/.
PARTS = (*MODULES, "desktop_cli.py", "headless.py", "console_menu.py", "terminal_host.py", "share_fs.py")
MAX_SIZE = 2 * 1024 * 1024


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read(origin, endpoint, limit):
    address = web_url(origin, origin=True)
    try:
        return read_package(address, endpoint, limit)
    except OSError as exc:
        if deployment_error(address, exc):
            raise ConnectionError(DEPLOYING) from None
        raise


def read_package(address, endpoint, limit):
    with build_opener(DirectOnly()).open(
        Request(
            address + "/api/" + endpoint,
            headers={
                "User-Agent": f"Allmachine-Launcher/{VERSION} ({'Windows' if os.name == 'nt' else 'Linux'})",
                PROTOCOL_HEADER: str(PROTOCOL),
                "Accept": "application/json, application/zip",
            },
        ),
        timeout=10,
    ) as response:
        result = response.read(limit + 1)
        if len(result) > limit:
            raise ValueError("Update exceeds size limit.")
        return result


def version(value):
    """A client version to compare: X.Y.Z, or X.Y.Z.N for build N after it."""
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{1,8}\.\d{1,8}\.\d{1,8}(\.\d{1,8})?", value, re.A
    ):
        raise ValueError("Invalid client version.")
    parts = tuple(map(int, value.split(".")))
    return parts if len(parts) == 4 else (*parts, 0)


def with_build(number, build):
    return f"{number}.{build}" if build else number


def installed():
    """This copy's version, the way it is compared and reported to the server."""
    return with_build(VERSION, BUILD)


def offered(info):
    """The version a server's manifest names. An older client reads only its
    "version", so the build stands beside it."""
    build = info.get("build", 0)
    if type(build) is not int or not 0 <= build < 10**8:
        raise ValueError("Invalid client version.")
    return with_build(info["version"], build)


def label(number=None):
    """A version for people: X.Y.Z, or "X.Y.Z build N"."""
    *parts, build = version(number or installed())
    return ".".join(map(str, parts)) + (f" build {build}" if build else "")


def is_newer(info):
    return version(offered(info)) > version(installed())


def check(origin):
    info = json.loads(read(origin, "launcher-version", 4096))
    if not is_newer(info):
        return None
    if not re.fullmatch(r"[a-f0-9]{64}", info["sha256"]):
        raise ValueError("Invalid update checksum.")
    return info


def news(origin=None):
    """Change log entries as (version, notes), newest first.

    With an origin, ask the server so that versions newer than this copy are
    included. Older servers have no change log, so fall back to the local one.
    """
    local = entries = ((installed(), NEXT), *CHANGES) if BUILD and NEXT else CHANGES
    if origin:
        try:
            listed = json.loads(read(origin, "launcher-changes", 32768))
            entries = tuple(
                (item["version"], tuple(str(note)[:300] for note in item["notes"][:20]))
                for item in listed[:40]
                if version(item["version"])
            )
        except (OSError, ValueError, KeyError, TypeError):
            entries = local
    return entries


def describe(entries):
    """Plain text for a change log, marking versions newer than this copy."""
    lines = []
    for number, notes in entries:
        newer = version(number) > version(installed())
        current = number == installed()
        lines.append(
            f"Version {label(number)}"
            + (" · available" if newer else " · installed" if current else "")
        )
        lines.extend("  • " + note for note in notes)
        lines.append("")
    return "\n".join(lines).rstrip()


def install(origin, info, base):
    if not is_newer(info):
        raise ValueError("A newer client is required.")
    data = read(origin, "launcher-update", MAX_SIZE)
    if hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise ValueError("The server package changed. Check for updates again.")
    target = base / "allmachine"
    if (
        not (base / "site.json").is_file()
        or target.is_symlink()
        or any(p.name not in (*MODULES, "__pycache__") for p in target.iterdir())
    ):
        raise ValueError("Install the standard client from the dashboard before updating.")
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        staged = Path(tmp) / "new"
        staged.mkdir()
        with ZipFile(io.BytesIO(data)) as package:
            if (
                sorted(package.namelist()) != sorted(MODULES)
                or sum(f.file_size for f in package.infolist()) > MAX_SIZE
            ):
                raise ValueError("Unexpected update contents.")
            for name in MODULES:
                source = package.read(name)
                compile(source, name, "exec")
                (staged / name).write_bytes(source)
        # Keep a complete previous copy until the new package is in place.
        previous = Path(tmp) / "previous"
        target.rename(previous)
        try:
            staged.rename(target)
        except BaseException:
            previous.rename(target)
            raise


def update_bar(root, frame, config):
    from tkinter import messagebox, ttk

    origin = config.get("updates_url", config["url"])
    base = Path(__file__).resolve().parents[1]
    incoming = SimpleQueue()
    row = ttk.Frame(frame)
    row.pack(fill="x", pady=(12, 0))
    caption = ttk.Label(row, text="Client " + label())
    caption.pack(side="left")
    button = ttk.Button(row, text="Check for updates")
    button.pack(side="right")

    def start(info=None, automatic=False):
        button.configure(state="disabled")
        caption.configure(text="Installing…" if info else "Checking for updates…")

        def fetch():
            try:
                if info:
                    install(origin, info, base)
                    incoming.put(("installed", None))
                else:
                    incoming.put(("available", check(origin)))
            except Exception as exc:
                incoming.put(("error", str(exc)))

        threading.Thread(target=fetch, daemon=True).start()

        def result():
            if incoming.empty():
                root.after(100, result)
                return
            state, value = incoming.get()
            button.configure(state="normal", text="Check for updates", command=start)
            if state == "installed":
                root.destroy()
                os.execv(sys.executable, [sys.executable, str(base / "run.py")])
            elif state == "error":
                caption.configure(text="Client " + label())
                if not automatic:
                    messagebox.showwarning(
                        "Allmachine",
                        "Updates require a trusted HTTPS server with updates enabled.\n"
                        + value,
                    )
            elif value:
                caption.configure(text="Client " + label())
                button.configure(
                    text="Update to " + label(offered(value)), command=lambda: start(value)
                )
            else:
                caption.configure(text="Up to date · " + label())

        root.after(100, result)

    button.configure(command=start)
    if config.get("check_updates", True) and origin.startswith("https://"):
        start(automatic=True)
