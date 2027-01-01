"""Local project client, separate from the optional background worker."""

import base64
import hashlib
import http.cookiejar
import importlib
import io
import json
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import deque
from contextlib import contextmanager, suppress
from pathlib import Path
from queue import SimpleQueue
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)
from zipfile import BadZipFile, ZipFile

from . import updates, worker
from .common import (
    DEPLOYING,
    PROTOCOL,
    PROTOCOL_HEADER,
    deployment_error,
    label,
    private_ipv4,
    projects,
    web_url,
)
from .updates import VERSION, DirectOnly, installed

# What differs between Linux and Windows. Kept above everything else: the
# headless package is this file with later sections cut out.
WINDOWS = os.name == "nt"
# The system this client runs on, as its texts name it.
SYSTEM = "Windows" if WINDOWS else "Linux"
# Starts the graphical client without opening its window, as at login.
HIDDEN = "--hidden"


def relaunch(base, hidden=False):
    """Start the client again from its files on disk and leave this copy.

    After an update the code in memory is the old one. Linux replaces the
    running program in place. Windows has no such thing: there a new one is
    started on its own and this one ends. hidden leaves the window closed.
    """
    command = [sys.executable, str(Path(base) / "run.py"), *([HIDDEN] if hidden else [])]
    if not WINDOWS:
        os.execv(sys.executable, command)
    subprocess.Popen(
        command,
        cwd=str(base),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    os._exit(0)


def config_dir():
    """Where this user's settings and registration are kept."""
    if WINDOWS:
        roaming = os.environ.get("APPDATA") or str(Path.home() / "AppData/Roaming")
        return Path(roaming) / "Allmachine"
    return Path.home() / ".config/allmachine"


def app_dir():
    """Where the installed client and what it downloads live."""
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData/Local")
        return Path(local) / "Allmachine"
    return Path.home() / ".local/share/allmachine"


def console():
    """The terminal a person is sitting at, for a question only they may answer."""
    names = ("CONOUT$", "CONIN$") if WINDOWS else ("/dev/tty", "/dev/tty")
    return open(names[0], "w", encoding="utf-8"), open(names[1], encoding="utf-8")


def launch(config):
    import tkinter as tk
    from tkinter import ttk

    portal = web_url(config["url"], origin=True, demo=True, lan=True)
    desktop = web_url(config["desktop"], demo=True, lan=True) + "/"
    editor = config.get("editor", [])
    if editor and (not isinstance(editor, list) or not Path(editor[0]).is_absolute()):
        raise ValueError("Set editor to an argument array with an absolute executable")
    root = tk.Tk()
    root.title("Allmachine")
    root.geometry("530x430")
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    top = ttk.Frame(frame)
    top.pack(fill="x")
    ttk.Label(top, text="Allmachine", font=("sans", 17, "bold")).pack(side="left")
    ttk.Button(
        top, text="Cloud desktop", command=lambda: webbrowser.open(desktop)
    ).pack(side="right")
    ttk.Button(top, text="Dashboard", command=lambda: webbrowser.open(portal)).pack(
        side="right"
    )
    status = tk.StringVar()
    ttk.Label(frame, textvariable=status, wraplength=420).pack(anchor="w", pady=10)
    listing = tk.Listbox(frame, selectmode="browse", exportselection=False)
    listing.pack(fill="both", expand=True)
    bar = ttk.Frame(frame)
    bar.pack(fill="x", pady=(12, 0))
    messages = SimpleQueue()

    def access(app=None):
        if config.get("kind") == "browser":
            status.set("Browser access · Open the dashboard or cloud desktop above.")
            return
        pick = listing.curselection()
        if app and not pick:
            return
        selected = listing.get(pick[0]) if pick else ""
        status.set("Checking project storage…")

        def check():
            try:
                paths = projects(config, demo=config.get("kind") == "local")
                if app:
                    subprocess.Popen([*app, str(paths[selected])])
                messages.put((list(paths), selected, None))
            except Exception as exc:
                messages.put(([], None, str(exc)))

        threading.Thread(target=check, daemon=True).start()

    def update():
        while not messages.empty():
            names, selected, error = messages.get()
            listing.delete(0, tk.END)
            if error:
                status.set("Storage unavailable · " + error)
            else:
                status.set(f"{config['root']}   ·   {len(names)} projects")
                for name in names:
                    listing.insert(tk.END, name)
                if names:
                    listing.selection_set(
                        names.index(selected) if selected in names else 0
                    )
        root.after(100, update)

    folder = ["/usr/bin/xdg-open"]
    ttk.Button(bar, text="Refresh", command=access).pack(side="left")
    if editor:
        ttk.Button(bar, text="Open editor", command=lambda: access(editor)).pack(
            side="right"
        )
    ttk.Button(bar, text="Open folder", command=lambda: access(folder)).pack(
        side="right"
    )
    listing.bind("<Double-1>", lambda event: access(editor or folder))
    access()
    update()
    prefs = []

    def change():
        prefs.append(True)
        root.destroy()

    if "kind" in config:
        from .updates import update_bar

        update_bar(root, frame, config)
        ttk.Button(bar, text="Preferences", command=change).pack(side="left")
    root.mainloop()
    return bool(prefs)


def private_json(path, data):
    """Write a user-private settings file without truncating the previous one."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(data, out, indent=2)
        out.flush()
    try:
        # After the file is closed: Windows does not replace an open file.
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def settings(path, site):
    state = json.loads(path.read_text()) if path.exists() else {}
    if "places" not in state:
        old = state.get("kind")
        state["places"] = []
        if old in ("nas", "local") and state.get("root"):
            state["places"].append(
                dict(
                    name="My projects",
                    **{
                        k: state[k]
                        for k in ("kind", "root", "mount", "source")
                        if k in state
                    },
                )
            )
    state.setdefault("server", site.get("updates_url", site["url"]))
    state.setdefault("route", "auto")
    state.setdefault("check_updates", True)
    state.setdefault("worker_metrics", True)
    state.setdefault("shares", [])
    return state


def changed_preferences(cfg, wanted):
    """The graphical client's preferences with the wanted ones in place, checked."""
    choices = dict(
        theme=("system", "light", "dark"),
        mode=("files", "browser", "worker"),
        route=("auto", "direct", "remote"),
    )
    new = dict(cfg)
    for key, value in wanted.items():
        if key in ("tray", "check_updates"):
            good = type(value) is bool
        elif key in choices:
            good = value in choices[key]
        else:
            good = key in ("server", "cert_path", "editor", "shortcut_folder") and isinstance(value, str)
        if not good:
            raise ValueError("Check the preference " + str(key)[:40] + ".")
        new[key] = value.strip() if isinstance(value, str) else value
    if "server" in wanted:
        new["server"] = address(wanted["server"])
    if not private_address(new["server"]):
        new["cert_path"] = ""
    elif new.get("cert_path") and new["cert_path"] != cfg.get("cert_path") and not Path(new["cert_path"]).is_file():
        raise ValueError("Choose the certificate's file on this PC.")
    if "editor" in wanted:
        editor = new["editor"]
        if editor and (
            not Path(editor).is_absolute()
            or not os.access(editor, os.X_OK)
            or not Path(editor).is_file()
        ):
            raise ValueError("Choose an executable on this PC.")
        new["editor"] = [editor] if editor else []
    if "shortcut_folder" in wanted:
        folder = Path(new["shortcut_folder"] or Path.home() / DEFAULT_LINK_FOLDER).expanduser()
        if not folder.is_absolute() or not label(folder.name):
            raise ValueError("Choose an absolute parent location and a single folder name.")
        new["shortcut_folder"] = str(folder)
    return new


def address(value):
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    parsed = urlsplit(web_url(value, origin=True))
    if (
        not parsed.hostname
        or not parsed.netloc.isascii()
        or any(c in value for c in " \t\r\n\\@?#")
    ):
        raise ValueError("Enter the HTTPS address of your Allmachine server.")
    port = parsed.port
    name = parsed.hostname
    if ":" in name:
        name = "[" + name + "]"
    return "https://" + name + (f":{port}" if port and port != 443 else "")


def private_address(value):
    try:
        return private_ipv4(urlsplit(address(value)).hostname)
    except ValueError:
        return False


SECRET_TOOL = Path("/usr/bin/secret-tool")


def login_keyring(action, server, name, password=None):
    """Use the desktop Secret Service. Only a successful sign-in can save a password."""
    if action not in ("store", "lookup", "clear"):
        raise ValueError("Invalid keyring action.")
    if WINDOWS:
        # No keyring tool here: nothing is stored, so nothing is found.
        return None
    args = [str(SECRET_TOOL), action]
    if action == "store":
        args.append("--label=Allmachine dashboard")
    args.extend(
        [
            "application",
            "allmachine",
            "server",
            address(server),
            "username",
            name.lower(),
        ]
    )
    try:
        result = subprocess.run(
            args,
            input=password.encode() if password is not None else b"",
            stdout=subprocess.PIPE if action == "lookup" else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        if action == "lookup":
            if not result.stdout:
                raise ValueError(
                    "No saved password found. Enter your password to sign in."
                )
            return result.stdout.decode()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise ValueError(
            "Could not access the Linux keyring. Unlock it or enter your password to sign in."
        ) from None


def trusted_context(pem):
    # The local certificate comes from an authenticated HTTPS response or an
    # explicitly selected file. It is never added to the system trust store.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=pem)
    return ctx


def login_path(config):
    return Path(config) / "sign-in.json"


def saved_login(config, server, user=None, machine=None):
    """Only read a regular, user-private file for the exact trusted origin."""
    path = login_path(config)
    try:
        if WINDOWS:
            # The settings folder is the person's own on Windows, by its place
            # in the profile. A link standing in for the file is not followed.
            if os.lstat(path).st_file_attributes & 0x400:
                raise ValueError("Check the saved client sign-in: it is a link.")
            fd = os.open(path, os.O_RDONLY | os.O_BINARY)
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or (not WINDOWS and (info.st_uid != os.getuid() or info.st_mode & 0o077))
            or info.st_size > 4096
        ):
            raise ValueError("Check permissions on the saved client sign-in.")
        record = json.load(f)
    if not isinstance(record, dict) or record.get("server") != address(server):
        return None
    if (
        not label(record.get("user"))
        or not isinstance(record.get("secret"), str)
        or len(record["secret"]) != 64
    ):
        raise ValueError("Invalid client sign-in. Forget it and sign in again.")
    if user and record["user"] != user.lower():
        return None
    if record.get("machine") and (machine or {}).get("machine") != record["machine"]:
        return None
    return record


def forget_saved(config, record):
    # A CLI command may have replaced the sign-in while the service was running.
    path = login_path(config)
    try:
        if (
            not path.is_symlink()
            and json.loads(path.read_text()).get("id") == record["id"]
        ):
            path.unlink(missing_ok=True)
    except FileNotFoundError:
        pass


def network_failure(url, exc):
    """Describe a failed connection in a sentence with a next step.

    The result is still an OSError, so callers that treat connection problems
    as temporary keep working.
    """
    host = urlsplit(url).hostname or url
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        text = f"The certificate for {host} could not be verified. Check the server address."
    elif isinstance(reason, ssl.SSLError):
        text = f"Could not make a secure connection to {host}. Check the server address."
    elif deployment_error(url, exc):
        text = DEPLOYING
    elif isinstance(reason, TimeoutError):
        text = f"{host} did not respond in time. Check your network connection."
    elif isinstance(reason, socket.gaierror):
        text = f"Cannot find {host}. Check the server address and your network connection."
    elif isinstance(reason, ConnectionRefusedError):
        text = f"{host} refused the connection. Check that Allmachine is running there."
    else:
        text = f"Cannot reach {host}. Check your network connection."
    return ConnectionError(text)


class Portal:
    """Isolated in-memory dashboard login. Never forward a login across hosts."""

    def __init__(self, url, certificate=None):
        self.url = address(url)
        self.certificate = certificate
        self.saved = None
        self.saved_dir = None
        self.cookies = http.cookiejar.CookieJar()
        self.renew_after = None
        handlers = [DirectOnly(), HTTPCookieProcessor(self.cookies)]
        if certificate:
            if not private_ipv4(urlsplit(self.url).hostname):
                raise ValueError(
                    "Local certificates are only for a private LAN address."
                )
            handlers.extend(
                [ProxyHandler({}), HTTPSHandler(context=trusted_context(certificate))]
            )
        self.opener = build_opener(*handlers)

    def call(self, endpoint, data=None):
        try:
            return self._request(endpoint, data)
        except PermissionError:
            if endpoint != "client-info" or not self.saved:
                raise
            self.resume(self.saved_dir, self.saved)
            return self._request("client-info")

    def _request(self, endpoint, data=None):
        # The client's normal status poll drives renewal. Do not retry
        # rejected credentials or sign in again with a stored password.
        if (
            endpoint == "client-info"
            and self.renew_after is not None
            and time.time() >= self.renew_after
        ):
            self.call("renew-launcher", {})
            self.renew_after = time.time() + 900
        body = None if data is None else json.dumps(data).encode()
        req = Request(
            self.url + "/api/" + endpoint,
            body,
            headers={
                "User-Agent": "Allmachine-Launcher/" + VERSION + " (Linux)",
                PROTOCOL_HEADER: str(PROTOCOL),
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": self.url,
            },
        )
        try:
            with self.opener.open(req, timeout=10) as response:
                result = json.load(response)
            if endpoint == "client-info":
                if not result.get("renew_launcher"):
                    self.renew_after = None
                elif self.renew_after is None:
                    self.renew_after = time.time() + 900
            return result
        except HTTPError as exc:
            with exc:
                detail = exc.read(300).decode(errors="replace").strip()
            if exc.code == 401:
                raise PermissionError("Your sign-in expired. Sign in again.") from None
            if deployment_error(self.url, exc):
                raise ConnectionError(DEPLOYING) from None
            if not detail or "<" in detail:
                detail = f"Server returned HTTP {exc.code}."
            raise ValueError(detail) from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            host = urlsplit(self.url).hostname or self.url
            raise ValueError(
                f"{host} sent an unexpected reply. Check the server address."
            ) from None
        except OSError as exc:
            from .worker import prime_certificates

            if not self.certificate and prime_certificates(self.url, exc):
                # A fresh Windows had not met this server's root certificate yet.
                return self._request(endpoint, data)
            raise network_failure(self.url, exc) from None

    def sign_in(self, name, password):
        self.call("login", dict(name=name, password=password, launcher=True))
        return self.call("client-info")

    def remember(self, config, profile, kind, machine=None):
        if not profile.get("persistent_days"):
            return False
        hostname = socket.gethostname()[:100]
        body = dict(kind=kind, device=hostname if label(hostname) else "Linux")
        if machine and machine.get("server") == self.url:
            body.update(machine=machine["machine"], key=machine["token"])
        old = saved_login(config, self.url, machine=machine)
        response = self.call("remember-launcher", body)
        record = dict(
            id=response["id"],
            secret=response["secret"],
            server=self.url,
            user=profile["me"]["name"],
            machine=body.get("machine"),
        )
        try:
            private_json(login_path(config), record)
        except OSError:
            # A failed disk write must not leave a reusable grant behind.
            try:
                self.call("forget-launcher", dict(secret=record["secret"]))
            except (OSError, ValueError):
                pass
            raise
        self.saved, self.saved_dir = record, config
        if old and old["id"] != record["id"]:
            try:
                self.call("forget-launcher", dict(secret=old["secret"]))
            except (OSError, ValueError):
                pass
        return True

    def resume(self, config, record):
        if record["server"] != self.url:
            raise ValueError("Saved server does not match.")
        self.renew_after = None
        try:
            self._request("resume-launcher", dict(secret=record["secret"]))
        except PermissionError:
            forget_saved(config, record)
            self.saved = None
            raise
        self.saved, self.saved_dir = record, config

    def restore(self, config, record):
        self.resume(config, record)
        profile = self._request("client-info")
        if profile["me"]["name"] != record["user"]:
            self.logout()
            raise PermissionError("The saved account changed. Sign in again.")
        return profile

    def forget_local(self):
        if self.saved:
            forget_saved(self.saved_dir, self.saved)

    def logout(self):
        try:
            if self.saved:
                self.forget_local()
                self.call("forget-launcher", dict(secret=self.saved["secret"]))
            else:
                self.call("logout", {})
        finally:
            self.saved = None
            self.cookies.clear()
            self.renew_after = None


def reachable(profile):
    """Only prefer a local endpoint upon matching its advertised TLS identity."""
    url = profile.get("lan")
    pem = profile.get("certificate")
    if not url or not pem:
        return False
    try:
        if address(url) != url or not private_ipv4(urlsplit(url).hostname):
            return False
        opener = build_opener(
            DirectOnly(), ProxyHandler({}), HTTPSHandler(context=trusted_context(pem))
        )
        with opener.open(
            Request(
                url + "/api/bootstrap",
                headers={
                    "User-Agent": "Allmachine-Launcher/" + VERSION,
                    PROTOCOL_HEADER: str(PROTOCOL),
                },
            ),
            timeout=2,
        ) as res:
            return json.load(res).get("setup") is False
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def route(profile, origin, mode, nearby):
    if mode == "direct" and not nearby:
        raise ValueError(
            "Direct connection unavailable. Check your LAN or VPN, or choose Automatic."
        )
    if mode != "remote" and nearby and profile.get("lan"):
        return profile["lan"]
    return origin


def start_worker(cfg, stop, notify):
    from .worker import serve

    try:
        serve(cfg, stop=stop, notify=notify)
    except Exception as exc:
        notify(str(exc))


# Folder transport is intentionally independent of the NAS protocol and address.
# Where a client keeps the tools it downloads and the choices it saves. A
# temporary machine points STATE at its own throwaway folder, so that nothing
# is left in the home folder when it ends.
STATE = None


def data_dir():
    return STATE / "data" if STATE else app_dir()


def state_dir():
    if STATE:
        return STATE / "state"
    return app_dir() / "state" if WINDOWS else Path.home() / ".local/state/allmachine"


def tools_dir():
    return data_dir() / "transport"


def websocket_client():
    import importlib.metadata

    folder = (
        tools_dir()
        / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    )
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    try:
        version = int(importlib.metadata.version("websockets").split(".")[0])
        if version not in (15, 16):
            return None
        from websockets.sync.client import connect

        return connect
    except (ImportError, ValueError):
        return None


# What winget answers when the newest version is installed already.
WINGET_PRESENT = 0x8A15002B


def sshfs_windows():
    """The sshfs program of SSHFS-Win, which needs the WinFsp driver beside it."""
    return Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "SSHFS-Win/bin/sshfs.exe"


def open_path(path, app=None):
    """Show a folder or file in the system's file manager, or in a chosen program."""
    if app:
        subprocess.Popen([*app, str(path)], **({} if WINDOWS else dict(start_new_session=True)))
    elif WINDOWS:
        os.startfile(str(path))
    else:
        subprocess.Popen(["/usr/bin/xdg-open", str(path)], start_new_session=True)


def requirements(*, headless=False):
    if WINDOWS:
        # One driver and one program, installed together, make a connected
        # folder appear as a drive.
        missing = [] if sshfs_windows().is_file() else ["winfsp"]
        if websocket_client() is None:
            missing.append("websockets")
        return missing
    missing = []
    for tool in ("sshfs", "fusermount3", "findmnt", "xdg-open"):
        if not shutil.which(tool) and not (headless and tool == "xdg-open"):
            missing.append(tool)
    if websocket_client() is None:
        missing.append("websockets")
    return missing


def packages(missing, exists=os.path.isfile):
    # No server-provided package names, options or commands.
    for manager, options, sshfs, fuse, python in [
        ("apt-get", ["install", "-y"], "sshfs", "fuse3", "python3-venv"),
        ("dnf", ["install", "-y"], "fuse-sshfs", "fuse3", "python3-pip"),
        ("pacman", ["-S", "--needed", "--noconfirm"], "sshfs", "fuse3", "python-pip"),
        ("zypper", ["--non-interactive", "install"], "sshfs", "fuse3", "python3-pip"),
        ("apk", ["add"], "sshfs", "fuse3", "py3-pip"),
    ]:
        program = "/usr/bin/" + manager if manager != "apk" else "/sbin/apk"
        if exists(program):
            if manager == "apt-get" and "wayland_vnc" in missing:
                raise ValueError(
                    "This system needs a compatible w0vncserver for Wayland. The X11 package cannot share this session."
                )
            mapping = {
                "sshfs": sshfs,
                "fusermount3": fuse,
                "findmnt": "util-linux",
                "xdg-open": "xdg-utils",
                "venv": python,
                "secret-tool": {
                    "apt-get": "libsecret-tools",
                    "dnf": "libsecret",
                    "pacman": "libsecret",
                    "zypper": "libsecret-tools",
                    "apk": "libsecret",
                }[manager],
            }
            mapping.update(
                wayland_vnc={
                    "dnf": "tigervnc-wayland-server",
                    "apt-get": None,
                    "pacman": "tigervnc",
                    "zypper": "tigervnc",
                    "apk": "tigervnc",
                }[manager],
                x11_vnc={
                    "dnf": "tigervnc-x11-server",
                    "apt-get": "tigervnc-scraping-server",
                    "pacman": "tigervnc",
                    "zypper": "tigervnc",
                    "apk": "tigervnc",
                }[manager],
            )
            names = [name for key, name in mapping.items() if key in missing]
            return [program, *options, *names] if names else []
    if any(tool not in ("websockets", "paramiko", "terminado") for tool in missing):
        raise ValueError(
            "Install missing system packages with this distribution’s software manager: "
            + ", ".join(missing)
        )
    return []


def setup_tools(missing, terminal=False, screen=False, headless=False):
    if WINDOWS:
        # The Windows client has an environment of its own: the packages go there.
        if "winfsp" in missing:
            # A file system driver: Windows asks for an administrator's approval.
            for package in ("WinFsp.WinFsp", "SSHFS-Win.SSHFS-Win"):
                done = subprocess.run(
                    [
                        "winget", "install", "--id", package, "-e", "--source", "winget",
                        "--accept-package-agreements", "--accept-source-agreements",
                    ],  # fmt: skip
                    timeout=900,
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
                # The second value is winget's "already installed".
                if done.returncode not in (0, WINGET_PRESENT, WINGET_PRESENT - (1 << 32)):
                    raise ValueError(
                        "WinFsp and SSHFS-Win were not installed. Approve the installation, or install both yourself and try again."
                    )
            if not sshfs_windows().is_file():
                raise ValueError("SSHFS-Win is still missing after the installation.")
        pins = dict(
            websockets="websockets==15.0.1",
            terminado="terminado==0.19.0",
            paramiko="paramiko==5.1.0",
        )
        wanted = [pin for name, pin in pins.items() if name in missing]
        if wanted:
            subprocess.run(
                [str(own_python()), "-m", "pip", "install", "--disable-pip-version-check", "--quiet", *wanted],
                check=True,
                timeout=300,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )  # fmt: skip
            importlib.invalidate_caches()
        if "terminado" in missing and not terminal_python():
            raise ValueError("The terminal tools are unavailable.")
        if "paramiko" in missing and not publisher_python():
            raise ValueError("Folder sharing tools are unavailable.")
        return

    def install(command):
        if not command:
            return
        if os.getuid() != 0:
            auth = (
                "/usr/bin/sudo"
                if terminal and os.path.isfile("/usr/bin/sudo")
                else "/usr/bin/pkexec"
            )
            if not os.path.isfile(auth):
                raise ValueError(
                    "Install these packages locally as administrator: "
                    + " ".join(command)
                )
            command = [auth, *command]
        if subprocess.run(command, cwd="/", timeout=600).returncode:
            raise ValueError(
                "Package setup was cancelled or failed. Check your Linux software manager."
            )

    install(packages(missing))
    if missing == ["secret-tool"]:
        if not SECRET_TOOL.is_file():
            raise ValueError(
                "Install secret-tool with your Linux software manager to remember passwords."
            )
        return
    if set(missing).intersection({"websockets", "paramiko", "terminado"}):
        try:
            import venv

            venv.create(tools_dir(), with_pip=True)
        except (ImportError, OSError, subprocess.CalledProcessError):
            install(packages(["venv"]))
            import venv

            venv.create(tools_dir(), with_pip=True)
        subprocess.run(
            [
                str(tools_dir() / "bin/python"),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "websockets==15.0.1",
                *(["paramiko==5.1.0"] if "paramiko" in missing else []),
                *(["terminado==0.19.0"] if "terminado" in missing else []),
            ],
            check=True,
            timeout=240,
        )
        importlib.invalidate_caches()
    if "terminado" in missing and not terminal_python():
        raise ValueError("The terminal tools are unavailable.")
    if "paramiko" in missing and not publisher_python():
        raise ValueError("Folder sharing tools are unavailable.")
    remaining = (
        (["websockets"] if not websocket_client() else [])
        if screen
        else requirements(headless=headless)
    )
    if remaining:
        raise ValueError("Still missing " + ", ".join(remaining))


def share_socket(portal, profile, identity, mode):
    """Use a fresh one-use grant per attempt. Never send the dashboard cookie over WSS."""
    connect = websocket_client()
    if not connect:
        raise ValueError("Run connection setup to install WebSockets.")
    nearby = mode != "remote" and reachable(profile)
    first = route(profile, portal.url, mode, nearby)
    targets = [first]
    if first != portal.url and mode == "auto":
        targets.append(portal.url)
    for origin in targets:
        try:
            pem = portal.certificate if origin == portal.url else profile["certificate"]
            ticket = portal.call("share-ticket", dict(origin=origin, share=identity))[
                "ticket"
            ]
            ws = folder_connection(origin, pem, "/api/share")
            try:
                ws.send(ticket)
                if ws.recv(timeout=12) != "ready":
                    raise ValueError("Server could not open this folder.")
                return ws, origin
            except BaseException:
                ws.close()
                raise
        except PermissionError:
            raise
        except Exception as exc:
            if origin == targets[-1]:
                raise ValueError(
                    "Cannot connect to the folder. Check server storage, permissions and WebSocket support."
                ) from exc


def helper_python(module):
    """Probe the isolated interpreter that will run the requested helper."""
    for python in (tools_dir() / "bin/python", own_python()):
        if (
            python.is_file()
            and subprocess.run(
                [str(python), "-I", "-c", "import " + module],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=12,
            ).returncode
            == 0
        ):
            return str(python)
    return None


def own_python():
    """The interpreter this client runs under, as one that can run a helper."""
    here = Path(sys.executable)
    if WINDOWS and here.name.lower() == "pythonw.exe":
        # The windowless one has no standard streams for a helper to use.
        plain = here.with_name("python.exe")
        return plain if plain.is_file() else here
    return here


def publisher_python():
    return helper_python("paramiko")


def publishing_tools():
    missing = []
    if not publisher_python():
        missing.append("paramiko")
    if not websocket_client():
        missing.append("websockets")
    return missing


def terminal_python():
    return helper_python("terminado")


def helper_path(name):
    helper = Path(__file__).with_name(name)
    if helper.is_file():
        return helper
    if helper.parents[1].is_file():
        return helper.parents[1]  # self-contained .pyz
    return helper.with_name("__init__.py")  # six-file desktop update


DEFAULT_LINK_FOLDER = "allmachine-mounts"


def network_folder(path):
    """Whether a folder lives on another computer or on a removable drive."""
    if WINDOWS:
        import ctypes

        # 3 is a fixed disk. Network, removable, CD and RAM drives are not shared.
        return ctypes.windll.kernel32.GetDriveTypeW(str(Path(path).anchor)) != 3
    return subprocess.check_output(
        ["findmnt", "-nr", "-T", str(path), "-o", "FSTYPE"], timeout=6, text=True
    ).strip() in ("nfs", "nfs4", "smb3", "cifs", "fuse.sshfs")


def local_folder_windows(root):
    """The same checks where folders and their dangers are named differently."""
    path = Path(root)
    home = Path.home()
    if (
        not path.is_absolute()
        or os.path.normcase(path.resolve(strict=True)) != os.path.normcase(path)
        or path.parent == path
        or os.path.normcase(path) == os.path.normcase(home)
        or not label(path.name)
        or len(path.name) > 72
        or len(path.name.encode()) > 160
    ):
        raise ValueError(
            "Select a specific local folder with a short name. A whole drive or the whole user folder cannot be shared."
        )
    system = [
        Path(os.environ[name])
        for name in ("SYSTEMROOT", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA")
        if os.environ.get(name)
    ]
    private = [config_dir(), app_dir(), home / ".ssh", home / "AppData"]
    if any(path.is_relative_to(base) for base in (*system, *private)):
        raise ValueError(
            "Choose a local data folder outside system, program and settings folders."
        )
    if any(item.is_relative_to(path) for item in private):
        raise ValueError(
            "Choose a subfolder that does not contain your settings or keys."
        )
    if network_folder(path):
        raise ValueError("Choose a folder on a local disk, not a network or removable drive.")
    info = os.lstat(path)
    # 0x400: a link or junction stands where the folder should be.
    if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & 0x400:
        raise ValueError("Choose a local directory.")
    return [info.st_dev, info.st_ino]


def local_folder(root):
    if WINDOWS:
        return local_folder_windows(root)
    path = Path(root)
    if (
        not path.is_absolute()
        or path.resolve(strict=True) != path
        or path.parent == path
        or path == Path.home()
        or not label(path.name)
        or len(path.name) > 72
        or len(path.name.encode()) > 160
    ):
        raise ValueError(
            "Select a specific local folder with a short name. The whole home folder cannot be shared."
        )
    prefs = config_dir() / "preferences.json"
    link_folders = [Path.home() / DEFAULT_LINK_FOLDER]
    if prefs.exists():
        custom = json.loads(prefs.read_text()).get("shortcut_folder")
        if custom:
            link_folders.append(Path(custom))
    if any(
        path.is_relative_to(base)
        for base in (
            Path.home() / ".config/allmachine",
            Path.home() / ".local/share/allmachine",
            Path.home() / ".ssh",
            Path.home() / ".gnupg",
            *link_folders,
            Path("/proc"),
            Path("/sys"),
            Path("/dev"),
        )
    ):
        raise ValueError(
            "Choose a local data folder outside system, key and mount directories."
        )
    if any(
        (Path.home() / private).is_relative_to(path)
        for private in (
            ".config/allmachine",
            ".local/share/allmachine",
            ".ssh",
            ".gnupg",
        )
    ):
        raise ValueError(
            "Choose a subfolder that does not contain your settings or keys."
        )
    if network_folder(path):
        raise ValueError("Choose a local folder, not a network mount.")
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("Choose a local directory.")
    return [info.st_dev, info.st_ino]


def folder_scope(machine, user):
    return dict(
        server=machine["server"],
        machine=machine["machine"],
        user=user,
        registration=hashlib.sha256(machine["token"].encode()).hexdigest(),
    )


def approved_roots(config, machine, user):
    path = config / "approved-parents.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text())
    return data["roots"] if data.get("scope") == folder_scope(machine, user) else {}


def change_parent(config, machine, user, *, path=None, desktop=False, remove=None):
    roots = approved_roots(config, machine, user)
    if remove:
        if remove not in roots:
            raise ValueError("Select an approved parent.")
        del roots[remove]
    else:
        directory = local_folder(path)
        if len(roots) >= 32 or any(
            r["path"] == str(path) or Path(r["path"]).name == path.name
            for r in roots.values()
        ):
            raise ValueError(
                "Choose a different parent name or remove the previous approval first."
            )
        roots[secrets.token_hex(16)] = dict(
            path=str(path), directory=directory, desktop=desktop
        )
    private_json(
        config / "approved-parents.json",
        dict(scope=folder_scope(machine, user), roots=roots),
    )


def own_share(item, machine):
    """Whether a listed folder is shared by this registered machine.

    Mounting it here would loop back through the server to the same files.
    """
    return bool(
        machine
        and item.get("kind") == "machine"
        and item.get("machine") == machine.get("machine")
    )


def folder_control(machine):
    return machine.get("managed", {}).get("grants", {}).get("remote_config") is True


def child_directory(parent, relative):
    """Walk below the locally approved inode without following links or submounts."""
    if (
        not isinstance(relative, str)
        or len(relative) > 512
        or not all(label(part) for part in relative.split("/"))
    ):
        raise ValueError("Choose an existing subfolder.")
    root = Path(parent["path"])
    if local_folder(root) != parent["directory"]:
        raise ValueError("Approved parent has changed.")
    if WINDOWS:
        # By name here: every folder on the way has to be a plain folder, and
        # the place Windows finally reaches has to be below the parent.
        path = root
        for part in relative.split("/"):
            if any(c in part for c in ':*?"<>|') or part != part.rstrip(" ."):
                raise ValueError("Choose an existing subfolder.")
            path = path / part
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & 0x400:
                raise ValueError("Links and junctions cannot be shared.")
        resolved = os.path.normcase(os.path.realpath(path))
        if not resolved.startswith(os.path.normcase(os.path.realpath(root)) + os.sep):
            raise ValueError("Folder replaced.")
        return path, local_folder(path)
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY

    def mount(fd):
        with open(f"/proc/self/fdinfo/{fd}") as info:
            for line in info:
                if line.startswith("mnt_id:"):
                    return line
        raise ValueError("Cannot verify mount.")

    fd = os.open(root, flags)
    try:
        info = os.fstat(fd)
        if [info.st_dev, info.st_ino] != parent["directory"]:
            raise ValueError("Parent replaced.")
        original = mount(fd)
        for part in relative.split("/"):
            nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
            if mount(fd) != original:
                raise ValueError("Nested mounts cannot be shared.")
        info = os.fstat(fd)
        directory = [info.st_dev, info.st_ino]
        if directory != local_folder(root / relative):
            raise ValueError("Folder replaced.")
        return root / relative, directory
    finally:
        os.close(fd)


def managed_publication(config, machine, user, roots, request):
    parent = roots[request["source"]]
    if (
        type(request["desktop"]) is not bool
        or request["desktop"]
        and parent.get("desktop") is not True
    ):
        raise ValueError("Desktop access not approved.")
    path, directory = child_directory(parent, request["path"])
    nonce = request["id"]
    if not isinstance(nonce, str) or not re.fullmatch("[0-9a-f]{32}", nonce):
        raise ValueError("Invalid folder request.")
    # Keep the first accepted inode across restarts. A replacement needs a new request.
    pin = config / "managed-folders" / (nonce + ".json")
    record = dict(
        parent=request["source"],
        root=str(path),
        directory=directory,
        desktop=request["desktop"],
    )
    if pin.exists():
        if json.loads(pin.read_text()) != record:
            raise ValueError("Folder changed.")
    else:
        private_json(pin, record)
    return dict(
        root=str(path),
        kind="local",
        name=path.name,
        parent=request["source"],
        publication=dict(
            machine=machine["machine"],
            server=machine["server"],
            user=user,
            desktop=request["desktop"],
            directory=directory,
            id=nonce,
        ),
    )


def folder_plan(config, machine, portal, profile, status):
    """Validate both sides of each request again on every client poll."""
    if (
        not folder_control(machine)
        or machine.get("server") != portal.url
        or not profile.get("can_publish")
    ):
        return {}, {}, {}
    user = profile["me"]["name"]
    roots = approved_roots(config, machine, user)
    offers = {
        x["share"]: x
        for x in profile["locations"]
        if x.get("share")
        and x.get("machine") != machine["machine"]
        and label(x["name"])
    }
    response = portal.call(
        "folder-sync",
        dict(
            machine=machine["machine"],
            key=machine["token"],
            status=status,
            roots=[
                dict(id=k, name=Path(v["path"]).name, desktop=v["desktop"])
                for k, v in roots.items()
            ],
            shares=[dict(id=k, name=v["name"]) for k, v in list(offers.items())[:128]],
        ),
    )
    mounts, publications, results = {}, {}, {}
    for r in response["requests"]:
        key = r["id"]
        results[key] = "Unavailable"
        if r["op"] == "mount":
            item = offers.get(r["source"])
            if item and item.get("available"):
                mounts[key] = item
        elif r["op"] == "publish" and (
            not r.get("desktop") or profile.get("desktop_mounts")
        ):
            try:
                publications[key] = managed_publication(config, machine, user, roots, r)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                results[key] = "Check folder"
    if publications and publishing_tools():
        for key in publications:
            results[key] = "Install tools"
        publications.clear()
    return mounts, publications, results


def folder_connection(origin, pem, endpoint):
    connect = websocket_client()
    if not connect:
        raise ValueError("Check folder tools to install WebSockets.")
    # Let the opening request finish before the reader starts consuming TLS
    # session tickets. Concurrent SSL reads and the first write can otherwise
    # stall a WebSocket handshake on fast loopback/LAN links.
    from websockets.sync.client import ClientConnection

    class FolderConnection(ClientConnection):
        def __init__(self, *args, **kwargs):
            self.request_sent = threading.Event()
            super().__init__(*args, **kwargs)

        def send_data(self):
            try:
                super().send_data()
            finally:
                self.request_sent.set()

        def recv_events(self):
            self.request_sent.wait(8)
            super().recv_events()

    target = urlsplit(address(origin))
    ws = connect(
        "wss://" + target.netloc + endpoint,
        create_connection=FolderConnection,
        origin=origin,
        additional_headers={PROTOCOL_HEADER: str(PROTOCOL)},
        proxy=None,
        ssl=trusted_context(pem) if pem else ssl.create_default_context(),
        compression=None,
        open_timeout=8,
        close_timeout=2,
        ping_interval=15,
        ping_timeout=15,
        max_size=65536,
        user_agent_header="Allmachine-Launcher/" + VERSION + " (Linux)",
    )
    if (
        not isinstance(ws.socket, ssl.SSLSocket)
        or ws.socket.server_hostname != target.hostname
        or ws.request.headers["Host"] != target.netloc
        or ws.request.path != endpoint
    ):
        ws.close()
        raise ValueError("Unexpected folder tunnel destination.")
    return ws


class FolderPublisher:
    """One local opt-in, one pinned directory, one outbound connection per reader."""

    def __init__(self, item, machine):
        self.item = item
        self.machine = machine
        self.stopped = threading.Event()
        self.processes = set()
        self.lock = threading.Lock()

    def stop(self):
        self.stopped.set()
        with self.lock:
            for proc in self.processes:
                if proc.poll() is None:
                    proc.terminate()

    def serve(self, portal, profile, mode, notify):
        item = self.item
        opt = item["publication"]
        if (
            self.machine["server"] != portal.url
            or self.machine["machine"] != opt["machine"]
            or opt["server"] != portal.url
            or opt["user"] != profile["me"]["name"]
            or not profile.get("can_publish")
        ):
            raise ValueError("Sign in with the account that shared this folder.")
        root = Path(item["root"])
        if local_folder(root) != opt["directory"]:
            raise ValueError(
                "The local folder changed. Stop sharing and select it again."
            )
        python = publisher_python()
        if not python or not websocket_client():
            raise ValueError("Open Folders to install sharing tools.")
        # Windows cannot hold a folder open as a number: there it is served by
        # path, and its identity is compared again on every look.
        fd = None if WINDOWS else os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            info = os.lstat(root) if WINDOWS else os.fstat(fd)
            if [info.st_dev, info.st_ino] != opt["directory"]:
                raise ValueError("The selected folder has changed.")
            fallback = False
            while not self.stopped.is_set():
                try:
                    origin = route(
                        profile,
                        portal.url,
                        mode,
                        not fallback and mode != "remote" and reachable(profile),
                    )
                    pem = (
                        portal.certificate
                        if origin == portal.url
                        else profile["certificate"]
                    )
                    ticket = portal.call(
                        "publish-folder",
                        dict(
                            origin=origin,
                            machine=opt["machine"],
                            key=self.machine["token"],
                            name=root.name,
                            id=opt["id"],
                            desktop=opt["desktop"],
                        ),
                    )["ticket"]
                    with folder_connection(origin, pem, "/api/share") as ws:
                        ws.send(ticket)
                        if ws.recv(timeout=10) != "ready":
                            raise ValueError("The server did not accept the folder.")
                        notify("Shared through Allmachine")
                        self.listen(ws, origin, pem, fd, python, notify)
                except (PermissionError, ValueError, FileNotFoundError):
                    raise
                except Exception:
                    if not self.stopped.is_set():
                        notify("Reconnecting folder…")
                        fallback = mode == "auto" and not fallback
                        self.stopped.wait(4)
        finally:
            self.stop()
            if fd is not None:
                os.close(fd)

    def listen(self, ws, origin, pem, fd, python, notify):
        deadline = 0
        previous = None
        ended = threading.Event()
        try:
            while not self.stopped.is_set():
                if time.monotonic() >= deadline:
                    if fd is None:
                        now = os.lstat(self.item["root"])
                        if [now.st_dev, now.st_ino] != self.item["publication"]["directory"]:
                            raise ValueError("The shared directory has moved.")
                    elif not os.path.samestat(
                        os.fstat(fd), os.stat(self.item["root"], follow_symlinks=False)
                    ):
                        raise ValueError("The shared directory has moved.")
                    with os.scandir(self.item["root"] if fd is None else fd) as entries:
                        names = sorted(
                            e.name
                            for e in entries
                            if label(e.name) and e.is_dir(follow_symlinks=False)
                        )
                    payload = json.dumps(names, ensure_ascii=False)
                    if len(names) > 1024 or len(payload.encode()) > 65536:
                        raise ValueError(
                            "Choose a folder with fewer project directories."
                        )
                    if payload != previous:
                        ws.send(payload)
                        previous = payload
                    deadline = time.monotonic() + 4
                try:
                    key = ws.recv(timeout=0.5)
                except TimeoutError:
                    continue
                if isinstance(key, str) and 32 <= len(key) <= 64:
                    with self.lock:
                        if len(self.processes) >= 8 or self.stopped.is_set():
                            continue
                        proc = self.open_service(python, fd, self.item["root"])
                        self.processes.add(proc)
                    threading.Thread(
                        target=self.stream,
                        args=(proc, origin, pem, key, ended, notify),
                        daemon=True,
                    ).start()
        finally:
            ended.set()
            with self.lock:
                for proc in self.processes:
                    if proc.poll() is None:
                        proc.terminate()

    @staticmethod
    def open_service(python, fd, root=None):
        helper = helper_path("share_fs.py")
        if fd is None:
            from .worker import command_environment

            return subprocess.Popen(
                [python, "-I", str(helper), str(root), "personal"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=os.environ.get("SYSTEMROOT", "C:\\"),
                env=command_environment(),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        return subprocess.Popen(
            [python, "-I", str(helper), str(fd), "personal"],
            pass_fds=(fd,),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            umask=0o077,
        )

    def stream(self, proc, origin, pem, key, ended, notify):
        try:
            if proc.stdout.readline() != b"ready\n":
                raise ValueError("Folder helper failed to start.")
            with folder_connection(origin, pem, "/api/folder-stream") as ws:
                if ended.is_set() or self.stopped.is_set():
                    return
                ws.send(key)

                def upload():
                    try:
                        while data := proc.stdout.read1(65536):
                            ws.send(data)
                    except Exception:
                        pass
                    finally:
                        ws.close()

                thread = threading.Thread(target=upload, daemon=True)
                thread.start()
                try:
                    while not ended.is_set() and not self.stopped.is_set():
                        try:
                            data = ws.recv(timeout=0.5)
                        except TimeoutError:
                            continue
                        if not data or not isinstance(data, bytes):
                            break
                        proc.stdin.write(data)
                        proc.stdin.flush()
                finally:
                    proc.terminate()
                    thread.join(3)
        except Exception:
            if (
                not self.stopped.is_set()
                and not ended.is_set()
                and proc.poll() not in (0, None)
            ):
                notify("A folder connection stopped. Check sharing tools.")
        finally:
            with self.lock:
                self.processes.discard(proc)
            if proc.poll() is None:
                proc.terminate()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def mount_info(path):
    if WINDOWS:
        return None
    # Reading mountinfo doesn't trigger a lookup on a dead FUSE connection.
    with open("/proc/self/mountinfo") as mounts:
        for line in mounts:
            fields, _, fs = line.partition(" - ")
            if fields.split()[4].replace(r"\040", " ") == str(path):
                return tuple(fs.split()[:2])
    return None


class MountLinks:
    """Shortcuts for this client's verified mounts, managed on the UI thread."""

    def __init__(self, config_dir, home, folder=None):
        default = home / DEFAULT_LINK_FOLDER
        self.folder = Path(folder) if folder else default
        # Keep legacy records at the default path. During a move both sets
        # of shortcuts must be independently verifiable until preferences commit.
        filename = "mount-links.json"
        if self.folder != default:
            key = hashlib.sha256(os.fsencode(self.folder)).hexdigest()
            filename = f"mount-links-{key}.json"
        self.state = config_dir / filename

    def prepare(self):
        if WINDOWS:
            # A connected folder is a drive with its own name: no shortcut is made.
            return
        with self._directory():
            if not os.access(self.folder, os.W_OK | os.X_OK):
                raise ValueError("Choose a writable shortcut folder.")

    @contextmanager
    def _directory(self):
        parent = self.folder.parent
        if not self.folder.is_absolute() or not label(self.folder.name):
            raise ValueError("Choose an absolute location and a single folder name.")
        if parent.resolve(strict=True) != parent:
            raise ValueError("Choose the actual shortcut location without symlinks.")
        self.folder.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError(
                    f"Use a personal, non-shared shortcut directory at {self.folder}."
                )
            yield fd
        finally:
            os.close(fd)

    def _records(self):
        try:
            records = json.loads(self.state.read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(records, dict) or any(
            not label(name)
            or not isinstance(record, list)
            or len(record) != 4
            or not isinstance(record[0], str)
            or not Path(record[0]).name.startswith("allmachine-")
            for name, record in records.items()
        ):
            raise ValueError("Invalid Allmachine shortcut records.")
        return records

    @staticmethod
    def _signature(fd, name):
        # Never follow the link, even when the network mount has stopped responding.
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                return [
                    os.readlink(name, dir_fd=fd),
                    info.st_dev,
                    info.st_ino,
                    info.st_ctime_ns,
                ]
        except FileNotFoundError:
            pass
        return None

    def add(self, name, place):
        if WINDOWS:
            return Path(place["root"])
        target = Path(place["mount"])
        if (
            not label(name)
            or not target.is_absolute()
            or not target.name.startswith("allmachine-")
            or target.name != place["source"]
            or mount_info(target) != ("fuse.sshfs", place["source"])
        ):
            raise ValueError("The folder name or mount could not be verified.")
        records = self._records()
        with self._directory() as fd:
            for entry, record in records.items():
                if record[0] == str(target) and self._signature(fd, entry) == record:
                    return self.folder / entry
            limit = os.fpathconf(fd, "PC_NAME_MAX")
            for number in range(1, 1001):
                suffix = "" if number == 1 else f" ({number})"
                stem = (
                    name[: 128 - len(suffix)]
                    .encode()[: limit - len(suffix)]
                    .decode(errors="ignore")
                )
                entry = stem.rstrip() + suffix
                try:
                    os.symlink(target, entry, dir_fd=fd)
                except FileExistsError:
                    continue
                record = self._signature(fd, entry)
                if not record or record[0] != str(target):
                    raise ValueError("Shortcut changed while connecting.")
                records[entry] = record
                try:
                    private_json(self.state, records)
                except OSError:
                    if self._signature(fd, entry) == record:
                        os.unlink(entry, dir_fd=fd)
                    raise
                return self.folder / entry
        raise ValueError(f"No free shortcut name in {self.folder}.")

    def remove(self, target=None):
        """Remove one disconnected mount's links, or prune stale links at startup."""
        if WINDOWS:
            return
        records = self._records()
        if not records:
            return
        with self._directory() as fd:
            for entry, record in list(records.items()):
                path = Path(record[0])
                if target is not None and path != Path(target):
                    continue
                if self._signature(fd, entry) == record:
                    if target is None and mount_info(path) == ("fuse.sshfs", path.name):
                        continue
                    os.unlink(entry, dir_fd=fd)
                del records[entry]
            private_json(self.state, records)


class Share:
    """One foreground SSHFS process and one authenticated socket per connected folder."""

    def __init__(self, server, identity, user, title=None):
        digest = hashlib.sha256(
            json.dumps([server, user, identity]).encode()
        ).hexdigest()[:20]
        self.source = "allmachine-" + digest
        self.identity = identity
        self.closed = threading.Event()
        self.stopped = threading.Event()
        self.cleanup_lock = threading.Lock()
        self.error = ""
        self.proc = self.ws = None
        self.origin = None
        # On Windows the folder is a drive, named after the folder for Explorer.
        self.title = re.sub(r"[^A-Za-z0-9 _.-]", "", title or "")[:32].strip() or "Allmachine"
        if WINDOWS:
            self.target = None
            return
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        if (
            not runtime.is_absolute()
            or not runtime.is_dir()
            or runtime.is_symlink()
            or runtime.stat().st_uid != os.getuid()
            or runtime.stat().st_mode & 0o077
        ):
            raise ValueError("A private Linux desktop runtime directory is required.")
        self.target = runtime / ("allmachine-" + digest)

    def place(self):
        return dict(
            kind="share",
            root=str(self.target),
            mount=str(self.target),
            source=self.source,
        )

    def alive(self):
        if WINDOWS:
            return bool(
                not self.closed.is_set()
                and self.proc
                and self.proc.poll() is None
                and self.target
                and self.target.exists()
            )
        return (
            not self.closed.is_set()
            and self.proc
            and self.proc.poll() is None
            and mount_info(self.target) == ("fuse.sshfs", self.source)
        )

    def start_windows(self, portal, profile, mode):
        """Connect the folder as a drive, through SSHFS-Win's sshfs."""
        import string

        program = sshfs_windows()
        if not program.is_file():
            raise ValueError("Install WinFsp and SSHFS-Win first: choose Check connection tools.")
        try:
            self.ws, self.origin = share_socket(portal, profile, self.identity, mode)
            if self.closed.is_set():
                raise ValueError("Connection cancelled.")
            # The last free letter, the way Windows itself hands out network drives.
            letter = next(
                (c for c in reversed(string.ascii_uppercase[3:]) if not Path(c + ":\\").exists()),
                None,
            )
            if not letter:
                raise ValueError("No drive letter is free for this folder.")
            self.target = Path(letter + ":\\")
            options = f"slave,dir_cache=no,sshfs_sync,uid=-1,gid=-1,umask=000,volname={self.title}"
            self.proc = subprocess.Popen(
                [str(program), "-f", "-o", options, ":/", letter + ":"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            threading.Thread(target=self.upload, daemon=True).start()
            threading.Thread(target=self.download, daemon=True).start()
            for _ in range(250):
                if self.alive():
                    return self.place()
                if self.closed.wait(0.08) or self.proc.poll() is not None:
                    break
            self.stop()
            self.cleanup()
            raise ValueError("Windows could not connect the shared folder. " + self.error)
        except BaseException:
            self.stop()
            self.cleanup()
            raise

    def start(self, portal, profile, mode):
        if WINDOWS:
            return self.start_windows(portal, profile, mode)
        if not os.access("/dev/fuse", os.R_OK | os.W_OK):
            raise ValueError(
                "Linux FUSE is unavailable. Enable /dev/fuse for this desktop session."
            )
        if mount_info(self.target) or self.target.is_symlink():
            raise ValueError(
                "This mount point is still in use. Close any open project files and retry."
            )
        self.target.mkdir(mode=0o700, exist_ok=True)
        if self.target.stat().st_uid != os.getuid() or any(self.target.iterdir()):
            raise ValueError("The folder mount point must be private and empty.")
        try:
            self.ws, self.origin = share_socket(portal, profile, self.identity, mode)
            if self.closed.is_set():
                raise ValueError("Connection cancelled.")
            options = (
                "passive,auto_unmount,dir_cache=no,sshfs_sync,nosuid,nodev,"
                f"uid={os.getuid()},gid={os.getgid()},fsname={self.source}"
            )
            self.proc = subprocess.Popen(
                ["sshfs", "-f", "-o", options, ":/", str(self.target)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            threading.Thread(target=self.upload, daemon=True).start()
            threading.Thread(target=self.download, daemon=True).start()
            for _ in range(150):
                if self.alive():
                    return self.place()
                if self.closed.wait(0.08) or self.proc.poll() is not None:
                    break
            self.stop()
            self.cleanup()
            raise ValueError("Linux could not mount the shared folder. " + self.error)
        except BaseException:
            self.stop()
            self.cleanup()
            raise

    def upload(self):
        try:
            while not self.closed.is_set() and (data := self.proc.stdout.read(65536)):
                self.ws.send(data)
        except Exception:
            pass
        finally:
            self.stop()
            self.ws.close()

    def download(self):
        try:
            for data in self.ws:
                if self.closed.is_set() or not isinstance(data, bytes):
                    break
                while data:
                    written = self.proc.stdin.write(data)
                    if not written:
                        return
                    data = data[written:]
        except Exception:
            pass
        finally:
            self.stop()
            self.cleanup()

    def stop(self):
        self.closed.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def cleanup(self):
        with self.cleanup_lock:
            if not self.stopped.is_set():
                try:
                    self._release()
                finally:
                    self.stopped.set()

    def _release(self):
        if self.ws:
            self.ws.close()
        if self.proc:
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.error = self.proc.stderr.read(240).decode(errors="replace").strip()
            for pipe in (self.proc.stderr, self.proc.stdin, self.proc.stdout):
                pipe.close()
            if not WINDOWS and mount_info(self.target) == ("fuse.sshfs", self.source):
                subprocess.run(
                    ["fusermount3", "-u", "-z", str(self.target)],
                    timeout=6,
                    capture_output=True,
                )
        if WINDOWS:
            # The drive goes with the process that served it.
            return
        try:
            self.target.rmdir()
        except OSError:
            pass


def provision(path, kind, target, prepare=None, approved=False):
    """Review a single-use, admin-issued profile on this machine before enrollment.

    approved means whoever started this already agreed on the command line,
    as when a server registers a virtual machine it has just created.
    """
    from .common import device_settings, later_services

    if not WINDOWS and os.geteuid() == 0:
        raise ValueError("Install and run Allmachine as an unprivileged user.")
    if target.exists() or target.is_symlink():
        raise ValueError(
            "This client already has a registration. Remove it locally before enrolling again."
        )
    data = json.loads(Path(path).read_text())
    server = address(data.pop("server"))
    code = data.pop("code")
    if data["kind"] != kind or not label(data["id"]) or not label(data["name"]):
        raise ValueError("Invalid machine profile.")
    use = device_settings(data["settings"], kind, install=True)
    later = later_services(data.get("services", {}), kind)
    enabled = [
        name
        for name in (
            "worker",
            "metrics",
            "commands",
            "terminal",
            "desktop",
            "autostart",
            "remote_config",
            "remote_updates",
        )
        if use[name]
    ]
    enabled += [name for name, on in (("folders", later.get("folders")), ("port tunnels", later.get("tunnels"))) if on]
    print(f"Register {data['name']} ({data['id']}) with {server}", flush=True)
    print("Enabled: " + (", ".join(enabled) or "registration only"), flush=True)
    print(
        "Command timeout: "
        + (str(use["timeout"]) + " seconds" if use["timeout"] else "no limit"),
        flush=True,
    )
    if use["commands"] or use["terminal"] or use["desktop"]:
        print(
            f"Remote access allows control of this {SYSTEM} account, including files outside projects.",
            flush=True,
        )
    if use["remote_updates"]:
        print(
            "The dashboard can install new client versions from this server.",
            flush=True,
        )
    if use["remote_config"]:
        print(
            "Dashboard administrators can change settings later, including automatic startup, monitoring, unrestricted agent commands, remote terminal"
            + (" and desktop control" if kind == "client" else "")
            + f", even if currently off. This grants access to this {SYSTEM} account. Folder controls can connect shared folders and publish subfolders of locally approved parents.",
            flush=True,
        )
    if approved:
        print("Approved on the command line.", flush=True)
    elif later.get("tunnels") or any(
        use[k]
        for k in (
            "terminal",
            "desktop",
            "commands",
            "remote_config",
            "remote_updates",
            "autostart",
        )
    ):
        try:
            out, answer = console()
            with out as tty, answer as reply:
                tty.write(
                    "Approve these settings on this machine? Type yes to continue: "
                )
                tty.flush()
                if reply.readline().strip().lower() != "yes":
                    raise ValueError("Installation canceled. No machine registered.")
        except OSError as exc:
            raise ValueError(
                "Run from an interactive terminal to approve these permissions."
            ) from exc
    # On Windows the terminal and desktop are not built yet: nothing to prepare.
    if (
        not WINDOWS
        and (use["terminal"] or use["remote_config"])
        and (missing := terminal_requirements())
    ):
        setup_tools(missing, terminal=True, screen=True)
    if prepare and (use["desktop"] or use["remote_config"]):
        prepare(server, required=use["desktop"])
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    result = Portal(server).call("device-enroll", dict(code=code, setup=data))
    if result["id"] != data["id"] or result["url"] != server:
        raise ValueError("Unexpected registration response.")
    from .common import DEVICE_SWITCHES

    active = {key: use[key] for key in (*DEVICE_SWITCHES, "timeout")}
    machine = dict(
        server=server,
        machine=data["id"],
        name=data["name"],
        token=result["key"],
        managed=dict(kind=kind, grants=use, settings=active, applied=0, checked=0),
    )
    private_json(target, machine)
    if later.get("tunnels"):
        # On, with nothing published yet: which ports is decided afterwards.
        save_tunnel_settings(target.parent, dict(tunnel_settings(target.parent), enabled=True))
    if "folders" in later:
        preferences = target.parent / "preferences.json"
        saved = json.loads(preferences.read_text()) if preferences.is_file() else {}
        private_json(preferences, dict(saved, folders=later["folders"]))
    return machine


def device_poll(machine, *, feedback=None, folders=None):
    """Report this client's settings and fetch what the dashboard asks for.

    folders says whether folders are on, where the client has that switch. The
    answer has folders only where the dashboard changed the settings.
    """
    from .common import device_settings

    state = machine["managed"]
    grants = state["grants"]
    reply = Portal(machine["server"], machine.get("certificate")).call(
        "device-poll",
        dict(
            machine=machine["machine"],
            key=machine["token"],
            version=installed(),
            applied=state["applied"],
            checked=state["checked"],
            kind=state["kind"],
            settings=state["settings"],
            folders=folders,
            remote_config=bool(grants["remote_config"]),
            remote_updates=bool(grants["remote_updates"]),
            update_request=feedback[0] if feedback else None,
            update_status=feedback[1] if feedback else None,
        ),
    )
    new = dict(state)
    if grants["remote_config"] and reply["revision"] > state["applied"]:
        settings = device_settings(reply["desired"], state["kind"], grants=grants)
        new.update(settings=settings, applied=reply["revision"])
        if type(folders) is bool and type(reply.get("folders")) is bool:
            new["folders"] = reply["folders"]
    if grants["remote_updates"] and reply["update"] > state["checked"]:
        new["checked"] = reply["update"]
        if reply.get("restart_folders") is True:
            new["restart_folders"] = True
    return new


def desktop_options(machine):
    managed = machine.get("managed", {})
    current = managed.get("settings", {})
    values = dict(
        worker=True,
        commands=False,
        terminal=False,
        desktop=False,
        metrics=True,
        timeout=1800,
        autostart=False,
    )
    values.update(current)
    for k in ("terminal", "worker", "desktop"):
        if machine.get(k + "_user"):
            values[k] = True
    for grant in ("remote_config", "remote_updates"):
        values[grant] = managed.get("grants", {}).get(grant, False)
    return values


def desktop_configuration(machine, values):
    from .common import DEVICE_SWITCHES, device_settings

    values = device_settings(values, "client", install=True)
    old = machine.get("managed", {})
    state = dict(
        kind="client",
        settings={k: values[k] for k in (*DEVICE_SWITCHES, "timeout")},
        grants={k: values[k] for k in ("remote_config", "remote_updates")},
        report_once=True,
        applied=old.get("applied", 0),
        checked=old.get("checked", 0),
    )
    updated = dict(machine, managed=state)
    for k in ("worker_user", "desktop_user", "terminal_user"):
        updated.pop(k, None)
    return updated


def prepare_graphical_tools(server, required):
    if not screen_requirements():
        return
    if not required:
        print("Desktop activation may need permission to install VNC tools on this PC.")
        return
    setup_screen(server)


def launcher_running(config, base):
    """Whether the graphical client's lock still names its live process.

    The lock file stays behind when the client crashes or is killed.
    """
    try:
        pid = int((config / "launcher.lock").read_text().split()[0])
        if WINDOWS:
            listed = subprocess.run(
                [worker.system_program("tasklist.exe"), "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).stdout.lower()
            return f'"{pid}"' in listed and "python" in listed
        folder = Path("/proc") / str(pid)
        return folder.stat().st_uid == os.getuid() and os.fsencode(
            str(base / "run.py")
        ) in (folder / "cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError, IndexError):
        return False


def setup_gui(path):
    home = Path.home()
    base = app_dir()
    config = config_dir()
    if launcher_running(config, base):
        raise ValueError(
            "Quit Allmachine from its tray icon before enrolling this computer."
            if WINDOWS
            else "Quit the current client with allmachine quit before enrolling this computer."
        )
    machine = provision(
        path,
        "client",
        config / "machine.json",
        prepare=None if WINDOWS else prepare_graphical_tools,
    )
    settings = machine["managed"]["settings"]
    prefs = config / "preferences.json"
    values = json.loads(prefs.read_text()) if prefs.is_file() else {}
    values.update(
        server=machine["server"],
        mode="worker",
        agent_work=settings["commands"],
        timeout=settings["timeout"],
        worker_metrics=settings["metrics"],
        auto_worker=False,
        cert_path="",
    )
    private_json(prefs, values)
    gui_autostart(settings["autostart"])
    if WINDOWS:
        py = base / "venv/Scripts/pythonw.exe"
        detached = dict(
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        py = base / "venv/bin/python"
        detached = dict(start_new_session=True)
    subprocess.Popen(
        [str(py) if py.is_file() else sys.executable, str(base / "run.py")],
        cwd=home,
        **detached,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print("Allmachine started. Sign in for shared folders and the dashboard.")


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def windows_start_command(base=None, python=None):
    """What starts the client at sign-in on Windows: no console and no window."""
    base = Path(base or Path(__file__).resolve().parents[1])
    own = base / "venv/Scripts/pythonw.exe"
    python = Path(python or (own if own.is_file() else sys.executable))
    windowed = python.with_name("pythonw.exe")
    return f'"{windowed if windowed.is_file() else python}" "{base / "run.py"}" {HIDDEN}'


def gui_autostart(enabled):
    if WINDOWS:
        # The per-user list of programs Windows starts at sign-in.
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, "Allmachine", 0, winreg.REG_SZ, windows_start_command())
            else:
                try:
                    winreg.DeleteValue(key, "Allmachine")
                except FileNotFoundError:
                    pass
        return
    home = Path.home()
    auto = home / ".config/autostart/allmachine.desktop"
    if enabled:
        auto.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(home / ".local/share/applications/allmachine.desktop", auto)
        hide_autostart()
    else:
        auto.unlink(missing_ok=True)


def hide_autostart():
    """Have the start at login open no window, also where an older client set it up.

    Only the command the client wrote itself is changed.
    """
    if WINDOWS:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
        ) as key:
            try:
                command = winreg.QueryValueEx(key, "Allmachine")[0]
            except FileNotFoundError:
                return
            if isinstance(command, str) and command.endswith('run.py"'):
                winreg.SetValueEx(key, "Allmachine", 0, winreg.REG_SZ, f"{command} {HIDDEN}")
        return
    auto = Path.home() / ".config/autostart/allmachine.desktop"
    if auto.is_symlink() or not auto.is_file():
        return
    before = auto.read_text()
    after = re.sub(r'^(Exec=.*run\.py")$', rf"\1 {HIDDEN}", before, flags=re.M)
    if after != before:
        new = auto.with_name(auto.name + ".new")
        new.write_text(after)
        new.chmod(auto.stat().st_mode & 0o777)
        new.replace(auto)


def terminal_requirements():
    missing = [] if websocket_client() else ["websockets"]
    if not terminal_python():
        missing.append("terminado")
    return missing


def machine_ask(machine, action, what):
    """Asks the server as this computer: its key says where a note or an agent is."""

    def ask(body):
        # Asked only now, so that --help works on any computer.
        if not machine or not machine.get("token"):
            raise ValueError(f"Register this computer first: the {what} belong to its server.")
        try:
            return worker.machine_post(
                machine["server"], action, machine["token"],
                dict(body, machine=machine["machine"]), machine.get("certificate"),
            )  # fmt: skip
        except ValueError as exc:
            if str(exc) == "Unexpected site":
                raise ValueError(f"This server is older and has no {what}. Update it first.") from None
            raise

    return ask


def notes_command(argv, machine):
    """allmachine notes on a registered computer."""
    return worker.notes_cli(argv, machine_ask(machine, "notes-machine", "notes"))


# The commands on a registered computer that are for the agents working there.
AGENT_COMMANDS = ("notes", "agents", "-x", "--explain")


def agent_command(argv, machine):
    """allmachine notes, agents and -x, each after the message for all agents."""
    ask, why = machine_ask(machine, "agents-machine", "agents"), ""

    def err(line):
        print(line, file=sys.stderr, flush=True)

    if argv[0] in ("-x", "--explain"):
        if len(argv) < 2:
            raise ValueError('Say what you are doing: allmachine -x "WHAT"')
        why, argv = argv[1], argv[2:]
        if not argv:
            return worker.agent_doing(why, ask, err)
    if argv[0] not in ("notes", "agents"):
        raise ValueError("On a registered computer, -x stands alone or before notes.")
    if machine and machine.get("token"):
        worker.agent_hello(ask, err, "notes" if argv[0] == "notes" else "", why)
    if argv[0] == "notes":
        return notes_command(argv[1:], machine)
    return worker.agents_cli(argv[1:], ask)


def forget_chat(folder):
    """Delete what the removed `allmachine chat` kept here: how far each name had
    read, the records of its agents' sessions, and the images it saved."""
    folder = Path(folder)
    shutil.rmtree(folder / "chat-images", ignore_errors=True)
    for pattern in ("chat-*.json", "sessions-*.json", "sessions-*.json.new"):
        for path in folder.glob(pattern):
            with suppress(OSError):
                path.unlink()


def tunnel_settings(config):
    """This computer's port tunnel settings: what it publishes and what it takes."""
    try:
        return worker.tunnel_config(json.loads((config / "tunnels.json").read_text()))
    except (OSError, ValueError, TypeError):
        return dict(enabled=False, publish=[], use=[])


def save_tunnel_settings(config, settings):
    settings = worker.tunnel_config(settings)
    private_json(config / "tunnels.json", settings)
    return settings


class TunnelShare:
    """This computer's end of port tunnels.

    The connection is the computer's own, outbound like every other. Through
    it the server may reach the published ports, on 127.0.0.1 only, and may
    ask for a port here to listen for a tunnel from elsewhere. The settings
    are this computer's: the dashboard can change them only where remote
    configuration was allowed here, which is checked here.
    """

    def __init__(self, settings, config, on_settings=None, on_status=None):
        self.settings = settings
        self.config = config
        self.on_settings = on_settings or (lambda settings: None)
        self.on_status = on_status or (lambda catalog, uses: None)
        self.stop_event = threading.Event()
        self.catalog, self.uses = [], []
        self.send = None
        self.remote = False
        self.registration = None
        self.reconnect = False

    def stop(self):
        self.stop_event.set()

    def follow(self, machine):
        """What the owner allows now, not when this session started. False once
        the registration is gone or another one: then the session has to end."""
        remote = folder_control(machine)
        if remote is not self.remote:
            self.remote = remote
            with suppress(Exception):
                self.announce()
        registration = tuple(machine.get(name) for name in ("server", "machine", "token"))
        if self.registration is None:
            self.registration = registration
        return registration == self.registration

    def permits(self, proto, port):
        if not self.settings["enabled"]:
            return False
        if proto == "listen":
            return True
        for item in self.settings["publish"]:
            if item["public"] == port and item["proto"] == proto:
                return item["port"]  # the local port behind the public one
        return False

    def announce(self):
        if self.send:
            self.send(
                worker.tunnel_frame(
                    worker.TUNNEL_CONTROL, 0, dict(settings=self.settings, remote=self.remote)
                )
            )

    def update(self, settings):
        """New local settings, without dropping tunnels that stay as they are."""
        switched = settings["enabled"] != self.settings["enabled"]
        self.settings = settings
        if switched:
            self.reconnect = True  # everything through this computer ends
        else:
            with suppress(Exception):
                self.announce()

    def message(self, message):
        if "configure" in message:
            if not self.remote:
                reply = dict(refused="Remote configuration is not allowed on this computer.")
            else:
                try:
                    switched = message["configure"].get("enabled") is not self.settings["enabled"]
                    self.settings = save_tunnel_settings(self.config, message["configure"])
                    self.reconnect = self.reconnect or switched
                    self.on_settings(self.settings)
                    reply = dict(settings=self.settings, remote=True)
                except (ValueError, OSError, AttributeError) as exc:
                    reply = dict(refused=str(exc)[:200])
            self.send(worker.tunnel_frame(worker.TUNNEL_CONTROL, 0, reply))
        if isinstance(message.get("catalog"), list) and isinstance(message.get("uses"), list):
            self.catalog, self.uses = message["catalog"], message["uses"]
            self.on_status(self.catalog, self.uses)

    def summary(self):
        if not self.settings["enabled"]:
            return "Off · Waiting for configuration from the dashboard"
        taken = sum(1 for use in self.uses if use.get("state") == "open")
        return (
            f"On · {len(self.settings['publish'])} published · "
            f"{taken} of {len(self.settings['use'])} used ports open"
        )

    def serve(self, machine, cert, notify):
        if not websocket_client():
            raise ValueError("Port tunnels need the websockets package.")
        if self.registration is None:
            self.follow(machine)
        delay = 5
        while not self.stop_event.is_set():
            end = None
            try:
                with folder_connection(machine["server"], cert, "/api/tunnel-host") as ws:
                    said = dict(settings=self.settings, remote=self.remote)
                    ws.send(
                        json.dumps(dict(machine=machine["machine"], key=machine["token"], **said))
                    )
                    if ws.recv(timeout=8) != "ready":
                        raise ConnectionError("Port tunnels are switched off on the server.")
                    delay, self.reconnect = 5, False
                    lock = threading.Lock()

                    def send(frame, ws=ws, lock=lock):
                        with lock:
                            ws.send(frame)

                    self.send = send
                    if said != dict(settings=self.settings, remote=self.remote):
                        self.announce()  # Changed while the connection was made.
                    end = worker.TunnelEnd(send, self.permits)
                    notify(self.summary())
                    while not (self.stop_event.is_set() or end.ended or self.reconnect):
                        try:
                            frame = ws.recv(timeout=0.5)
                        except TimeoutError:
                            continue
                        if isinstance(frame, bytes):
                            message = end.feed(frame)
                            if isinstance(message, dict):
                                self.message(message)
                                notify(self.summary())
            except Exception as exc:
                if not self.stop_event.is_set():
                    refused = isinstance(exc, ConnectionError)
                    delay = 30 if refused else 5
                    notify("Reconnecting · " + (str(exc) if refused else "Check the connection to the server"))
            finally:
                self.send = None
                self.catalog, self.uses = [], []
                if end:
                    end.close()
            if not self.reconnect:
                self.stop_event.wait(delay)


class TerminalShare:
    """One explicitly enabled, registered dashboard terminal per Linux account."""

    def __init__(self):
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def serve(self, machine, cert, notify):
        python = terminal_python()
        if not python or not websocket_client():
            raise ValueError("Install the terminal tools first.")
        if not WINDOWS and os.geteuid() == 0:
            raise ValueError("Use a non-root account for remote terminal access.")
        while not self.stop_event.is_set():
            try:
                with folder_connection(
                    machine["server"], cert, "/api/terminal-host"
                ) as ws:
                    ws.send(
                        json.dumps(
                            dict(machine=machine["machine"], key=machine["token"])
                        )
                    )
                    if ws.recv(timeout=8) != "ready":
                        raise ValueError("Terminal registration refused.")
                    notify("Ready · Waiting for a dashboard connection")
                    while not self.stop_event.is_set():
                        try:
                            frame = ws.recv(timeout=0.5)
                        except TimeoutError:
                            continue
                        if frame == "start" and not self.stop_event.is_set():
                            notify("Terminal in use · Disable to disconnect")
                            self.session(ws, python)
                        break
            except (ValueError, PermissionError):
                raise
            except Exception:
                if not self.stop_event.is_set():
                    notify(
                        "Reconnecting · Check the dashboard and terminal permissions"
                    )
            self.stop_event.wait(2)

    def session(self, ws, python):
        if WINDOWS:
            return self.windows_session(ws, python)
        from websockets.sync.client import unix_connect

        parent, child = socket.socketpair()
        with parent, child:
            process = subprocess.Popen(
                [
                    python,
                    "-I",
                    str(helper_path("terminal_host.py")),
                    str(child.fileno()),
                    "terminal",
                ],
                cwd=Path.home(),
                pass_fds=(child.fileno(),),
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k
                    in (
                        "PATH",
                        "LANG",
                        "HOME",
                        "USER",
                        "SHELL",
                        "LOGNAME",
                        "XDG_RUNTIME_DIR",
                    )
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                umask=0o077,
            )
            child.close()
            try:
                with unix_connect(
                    uri="ws://localhost/terminal",
                    sock=parent,
                    origin="http://localhost",
                    compression=None,
                    open_timeout=6,
                    close_timeout=1,
                ) as local:
                    self.relay(ws, local)
            finally:
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def windows_session(self, ws, python):
        """The same session where a socket cannot be inherited by number.

        The helper is started first, then given its end of a connected pair
        through Windows' own way of sharing a socket with one process.
        """
        from websockets.sync.client import connect

        from .worker import command_environment, system_program

        parent, child = socket.socketpair()
        with parent, child:
            process = subprocess.Popen(
                [python, "-I", str(helper_path("terminal_host.py")), "share", "terminal"],
                cwd=Path.home(),
                env=command_environment(),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                process.stdin.write(child.share(process.pid))
                process.stdin.close()
                child.close()
                with connect(
                    "ws://localhost/terminal",
                    sock=parent,
                    origin="http://localhost",
                    compression=None,
                    open_timeout=15,
                    close_timeout=1,
                    proxy=None,
                ) as local:
                    self.relay(ws, local)
            finally:
                # The shell and what it started end with the session. Windows
                # does not close them when the helper goes, so the whole tree
                # is ended while the helper still names it.
                subprocess.run(
                    [system_program("taskkill.exe"), "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def relay(self, ws, local):
        ended = threading.Event()

        def display():
            try:
                for output in local:
                    if self.stop_event.is_set() or ended.is_set():
                        break
                    ws.send(output.encode("utf-8"))
            except Exception:
                pass
            finally:
                ended.set()

        reader = threading.Thread(target=display, daemon=True)
        reader.start()
        try:
            while not ended.is_set() and not self.stop_event.is_set():
                try:
                    frame = ws.recv(timeout=0.4)
                except TimeoutError:
                    continue
                if not isinstance(frame, bytes):
                    break
                msg = json.loads(frame)
                if not isinstance(msg, list) or not (
                    (len(msg) == 2 and msg[0] == "stdin" and isinstance(msg[1], str))
                    or (
                        len(msg) == 3
                        and msg[0] == "set_size"
                        and all(type(n) is int and 1 <= n <= 1000 for n in msg[1:])
                    )
                ):
                    break
                local.send(frame.decode("utf-8"))
        finally:
            ended.set()
            local.close()
            reader.join(2)


# Desktop sharing only. The headless package ends above this line.
def wayland():
    return os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(
        os.environ.get("WAYLAND_DISPLAY")
    )


def cosmic_session():
    if not wayland():
        return False
    desktop = (
        os.environ.get("XDG_CURRENT_DESKTOP")
        or os.environ.get("XDG_SESSION_DESKTOP")
        or os.environ.get("DESKTOP_SESSION")
    )
    if desktop:
        return "cosmic" in desktop.lower()
    return bool(os.environ.get("COSMIC_SESSION_SOCK") or shutil.which("cosmic-comp"))


def cosmic_directory():
    return data_dir() / "tools" / updates.COSMIC_HELPER


def screen_server():
    if cosmic_session():
        # The stock 1.16.2 helper cannot negotiate COSMIC’s RGBA stream.
        # Offer the compatible build even when the stock server exists.
        helper = cosmic_directory() / "w0vncserver"
        if helper.is_file() and not helper.is_symlink() and os.access(helper, os.X_OK):
            return str(helper)
        return None
    prefix = "w0" if wayland() else "x0"
    local = data_dir() / "tools" / (prefix + "vncserver")
    return (
        # Debian and Ubuntu wrap the X11 server in a script that rejects raw RFB options.
        shutil.which(prefix.upper() + "tigervnc")
        or shutil.which(prefix + "vncserver")
        or shutil.which(prefix + "tigervncserver")
        or (str(local) if local.is_file() and os.access(local, os.X_OK) else None)
    )


# Ubuntu's tigervnc-scraping-server contains only X11 tools. TigerVNC's own
# Ubuntu builds include the Wayland server. Pin each full .deb before unpacking.
VNC_RELEASE = "1.16.2"
VNC_UBUNTU = {
    (
        "22.04",
        "amd64",
    ): "eafae4d6d8dfc3fd3d2a3e892bf9d3c707fc6a392a15c1876e03a03fcdb12881",
    (
        "24.04",
        "amd64",
    ): "55048dedc7707b9a242740711569b3ab96178f968437d29d4f86bbad7cce6162",
    (
        "24.04",
        "arm64",
    ): "d20c746bb7e0b2cca7c24229e9a6de2050674a550ea767ee6669f75f47e0a068",
}


def ubuntu_vnc_package():
    try:
        system = platform.freedesktop_os_release()
    except OSError:
        return None
    if (
        system.get("ID") not in ("pop", "ubuntu")
        and "ubuntu" not in system.get("ID_LIKE", "").split()
    ):
        return None
    release = system.get("VERSION_ID", "").split(".")[0]
    if system.get("UBUNTU_CODENAME") == "jammy" or release == "22":
        base = "22.04"
    elif system.get("UBUNTU_CODENAME") in ("noble", "resolute") or (
        release.isdecimal() and int(release) >= 24
    ):
        base = "24.04"
    else:
        return None
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    checksum = VNC_UBUNTU.get((base, arch))
    if not checksum:
        return None
    return (
        f"https://downloads.sourceforge.net/project/tigervnc/stable/{VNC_RELEASE}/"
        f"ubuntu-{base}LTS/{arch}/tigervncserver_{VNC_RELEASE}-1ubuntu1_{arch}.deb",
        checksum,
    )


class VNCDownloadRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("TigerVNC download requires HTTPS.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def personal_tools():
    tools = data_dir() / "tools"
    tools.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        tools.is_symlink()
        or tools.stat().st_uid != os.getuid()
        or tools.stat().st_mode & 0o022
    ):
        raise ValueError("Allmachine's tools folder must be a personal directory.")
    return tools


def check_vnc(binary):
    if binary.is_symlink() or not binary.is_file():
        raise ValueError("The TigerVNC package is missing w0vncserver.")
    binary.chmod(0o700)
    check = subprocess.run(
        [str(binary), "--version"],
        capture_output=True,
        timeout=8,
        text=True,
        errors="replace",
    )
    output = (check.stdout + check.stderr).strip()
    if check.returncode or f"TigerVNC server version {VNC_RELEASE}" not in output:
        raise ValueError("TigerVNC cannot run on this computer. " + output[:200])


def install_cosmic_vnc(origin):
    if not origin or not origin.startswith("https://"):
        raise ValueError(
            "Install the client from your HTTPS dashboard to get the COSMIC helper."
        )
    manifest = json.loads(updates.read(origin, "launcher-version", 4096))
    helper = manifest.get("wayland_helper")
    if not isinstance(helper, dict) or helper.get("version") != updates.COSMIC_HELPER:
        raise ValueError(
            "Check for client updates. The server must offer the matching COSMIC helper."
        )
    if helper.get("architecture") != platform.machine():
        raise ValueError(f"This server has no COSMIC helper for {platform.machine()}.")
    data = updates.read(origin, "wayland-helper", 8 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != helper.get("sha256"):
        raise ValueError("TigerVNC checksum mismatch. Nothing was installed.")
    tools = personal_tools()
    with tempfile.TemporaryDirectory(dir=tools) as temp:
        stage = Path(temp) / "cosmic"
        stage.mkdir(mode=0o700)
        binary = stage / "w0vncserver"
        try:
            with ZipFile(io.BytesIO(data)) as package:
                info = package.getinfo("w0vncserver")
                if not 0 < info.file_size <= 4 * 1024 * 1024:
                    raise ValueError("Unexpected TigerVNC helper size.")
                binary.write_bytes(package.read(info))
        except (BadZipFile, KeyError) as exc:
            raise ValueError("Invalid TigerVNC helper package.") from exc
        check_vnc(binary)
        # Keep the license, corresponding source and build instructions together.
        (stage / "wayland-helper.zip").write_bytes(data)
        target = cosmic_directory()
        if target.exists() or target.is_symlink():
            raise ValueError(f"Existing tools folder left unchanged. Check {target}.")
        stage.rename(target)


def install_ubuntu_vnc():
    package = ubuntu_vnc_package()
    if not package or not os.path.isfile("/usr/bin/dpkg-deb"):
        raise ValueError("No compatible TigerVNC Wayland package for this system.")
    url, checksum = package
    try:
        with build_opener(VNCDownloadRedirect()).open(url, timeout=30) as response:
            data = response.read(4 * 1024 * 1024 + 1)
    except OSError as exc:
        raise ValueError(
            f"TigerVNC download failed. Check access to SourceForge and retry. {exc}"
        ) from exc
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError("TigerVNC checksum mismatch. Nothing was installed.")

    tools = personal_tools()
    with tempfile.TemporaryDirectory(dir=tools) as temp:
        # Unpack privately. Never run package maintainer scripts or change system VNC.
        deb = Path(temp) / "server.deb"
        deb.write_bytes(data)
        root = Path(temp) / "unpacked"
        subprocess.run(
            ["/usr/bin/dpkg-deb", "--extract", str(deb), str(root)],
            capture_output=True,
            check=True,
            timeout=30,
        )
        binary = root / "usr/bin/w0vncserver"
        check_vnc(binary)
        # Do not overwrite an existing user file, even if it appeared during setup.
        os.link(binary, tools / "w0vncserver")


def screen_requirements():
    if WINDOWS:
        # The client serves the screen itself; only the connection is needed.
        return [] if websocket_client() else ["websockets"]
    missing = []
    if not screen_server():
        if cosmic_session():
            missing.append("cosmic_vnc")
        elif wayland():
            missing.append(
                "ubuntu_wayland_vnc" if ubuntu_vnc_package() else "wayland_vnc"
            )
        else:
            missing.append("x11_vnc")
    if not websocket_client():
        missing.append("websockets")
    return missing


def setup_screen(origin=None):
    missing = screen_requirements()
    if "cosmic_vnc" in missing:
        install_cosmic_vnc(origin)
        missing.remove("cosmic_vnc")
    if "ubuntu_wayland_vnc" in missing:
        install_ubuntu_vnc()
        missing.remove("ubuntu_wayland_vnc")
    if missing:
        setup_tools(missing, screen=True)
    if not screen_server():
        raise ValueError(
            "This distribution needs TigerVNC with "
            + ("w0vncserver for Wayland." if wayland() else "x0vncserver for X11.")
        )


def display_state(machine):
    # Keep TigerVNC's saved choice local and scoped to one registered computer.
    identity = json.dumps([machine["server"], machine["machine"]]).encode()
    return state_dir() / hashlib.sha256(identity).hexdigest()


def display_choice(machine, *, create=False):
    state = display_state(machine)
    # Pre-create tigervnc so the helper never falls back to the user's ~/.vnc.
    for directory in (state, state / "tigervnc"):
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("The display settings directory must not be a symlink.")
        if directory.exists():
            info = directory.stat()
            if not WINDOWS and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("The display settings directory must be private.")
    return state / "tigervnc" / "restoretoken"


def screen_environment(machine):
    choice = display_choice(machine, create=True)
    if choice.is_symlink() or (choice.exists() and not choice.is_file()):
        raise ValueError(
            "Unexpected saved display entry. Use Forget display to reset it."
        )
    return dict(os.environ, XDG_STATE_HOME=str(display_state(machine)))


def screen_command(binary, path, *, remember=False):
    return [
        binary,
        "-rfbport",
        "-1",
        "-rfbunixpath",
        str(path),
        "-rfbunixmode",
        "0600",
        "-SecurityTypes",
        "None",
        *(["-RememberDisplayChoice=Always"] if remember else []),
        *(
            ["-SendCutText=0", "-AcceptCutText=0"]
            if Path(binary).name.lower().startswith("x0")
            else []
        ),
    ]


def screen_failure(lines, code):
    # Helper logs can contain local paths or portal data. Show only known causes.
    log = b"".join(lines).lower()
    if any(
        text in log
        for text in (
            b"no more output formats",
            b"no more input formats",
            b"unsupported pixel format",
            b"invalid chunk size",
        )
    ):
        return "PipeWire and TigerVNC could not agree on a video format. Check for client updates and run Install VNC tools."
    if b"only one stream" in log:
        return "TigerVNC needs a single screen. Share again and choose one display."
    if b"denied" in log or b"cancelled" in log or b"canceled" in log:
        return "Desktop access was declined. Share again and approve the Linux prompt."
    if b"pipewire" in log:
        return "TigerVNC lost the PipeWire video stream. Check screen capture permissions and share again."
    if wayland():
        return f"TigerVNC stopped (exit {code}). Check the RemoteDesktop and ScreenCast portals and approve sharing for one screen."
    return f"TigerVNC stopped (exit {code}). Check the display and screen-sharing permission."


class ScreenShare:
    """Visible, local opt-in for one existing desktop. No inbound network listener."""

    def __init__(self):
        self.stop_event = threading.Event()
        self.process = None

    def stop(self):
        self.stop_event.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def pipe(self, ws, path, notify):
        import socket

        with socket.socket(socket.AF_UNIX) as desktop:
            desktop.connect(str(path))
            notify("Viewer connected · Disable remote desktop to disconnect")

            def upload():
                try:
                    while not self.stop_event.is_set():
                        data = desktop.recv(65536)
                        if not data:
                            break
                        ws.send(data)
                except Exception:
                    pass
                finally:
                    ws.close()

            thread = threading.Thread(target=upload, daemon=True)
            thread.start()
            try:
                while not self.stop_event.is_set():
                    try:
                        data = ws.recv(timeout=0.5)
                    except TimeoutError:
                        continue
                    if not isinstance(data, bytes):
                        break
                    desktop.sendall(data)
            finally:
                try:
                    desktop.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                thread.join(3)

    def serve_windows(self, machine, cert, notify):
        """Share this Windows desktop: the client answers the viewer itself."""
        while not self.stop_event.is_set():
            screen = notice = None
            try:
                with folder_connection(machine["server"], cert, "/api/screen") as ws:
                    ws.send(json.dumps(dict(machine=machine["machine"], key=machine["token"], notices=True)))
                    if ws.recv(timeout=8) != "ready":
                        raise ValueError("Desktop registration was refused.")
                    notify("Ready · Waiting for a dashboard viewer")
                    started = False
                    while not self.stop_event.is_set():
                        try:
                            started = ws.recv(timeout=1) == "start"
                            break
                        except TimeoutError:
                            continue
                    if started and not self.stop_event.is_set():
                        notify("Viewer connected · Disable remote desktop to disconnect")
                        screen = WindowsScreen()
                        notice = InputNotice(screen, ws.send)

                        def receive(wait, ws=ws, notice=notice):
                            try:
                                data = ws.recv(timeout=wait)
                            except TimeoutError:
                                return None
                            if isinstance(data, bytes):
                                return data
                            notice.hear(data)
                            return None

                        session = RfbSession(screen, receive, ws.send, self.stop_event.is_set)
                        notice.stir = session.stir
                        session.run()
            except (ValueError, PermissionError) as exc:
                if "refused" in str(exc) or isinstance(exc, PermissionError):
                    raise
                notify(str(exc))
            except Exception:
                if not self.stop_event.is_set():
                    notify("Reconnecting desktop · Check server access and registration")
            finally:
                if notice:
                    notice.close()
                if screen:
                    # A key or button the viewer still held must not stay down.
                    screen.release()
            self.stop_event.wait(2)

    def serve(self, machine, cert, notify):
        if WINDOWS:
            return self.serve_windows(machine, cert, notify)
        url = address(machine["server"])
        target = urlsplit(url)
        context = trusted_context(cert) if cert else ssl.create_default_context()
        connect = websocket_client()
        binary = screen_server()
        if not connect or not binary:
            raise ValueError("Install the desktop sharing components first.")
        with tempfile.TemporaryDirectory(prefix="allmachine-screen-") as temp:
            path = Path(temp) / "display"
            remember = Path(binary) == cosmic_directory() / "w0vncserver"
            self.process = subprocess.Popen(
                screen_command(binary, path, remember=remember),
                env=screen_environment(machine) if remember else None,
                umask=0o077,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            tail = deque(maxlen=24)

            def drain():
                with self.process.stderr as output:
                    while line := output.readline(2048):
                        tail.append(line)

            reader = threading.Thread(target=drain, daemon=True)
            reader.start()

            def check_helper():
                code = self.process.poll()
                if code is not None and not self.stop_event.is_set():
                    reader.join(timeout=1)
                    raise ValueError(screen_failure(tail.copy(), code))

            try:
                notify(
                    "Waiting for desktop access · Approve any Linux screen-sharing prompt"
                )
                for _ in range(600):
                    if self.stop_event.wait(0.2):
                        return
                    if self.process.poll() is not None or path.is_socket():
                        break
                check_helper()
                if not path.is_socket():
                    raise ValueError(
                        "TigerVNC did not start within two minutes. Check the desktop and approve any screen-sharing prompt."
                    )
                while not self.stop_event.is_set():
                    check_helper()
                    try:
                        with connect(
                            "wss://" + target.netloc + "/api/screen",
                            origin=url,
                            additional_headers={PROTOCOL_HEADER: str(PROTOCOL)},
                            ssl=context,
                            proxy=None,
                            compression=None,
                            max_size=1024 * 1024,
                            open_timeout=8,
                            close_timeout=2,
                            user_agent_header="Allmachine-Launcher/"
                            + VERSION
                            + " (Linux)",
                        ) as ws:
                            if (
                                not isinstance(ws.socket, ssl.SSLSocket)
                                or ws.socket.server_hostname != target.hostname
                                or ws.request.headers["Host"] != target.netloc
                                or ws.request.path != "/api/screen"
                            ):
                                raise ValueError("Unexpected desktop destination.")
                            ws.send(
                                json.dumps(
                                    dict(
                                        machine=machine["machine"], key=machine["token"]
                                    )
                                )
                            )
                            if ws.recv(timeout=8) != "ready":
                                raise ValueError("Desktop registration was refused.")
                            notify("Ready · Waiting for a dashboard viewer")
                            while (
                                not self.stop_event.is_set()
                                and self.process.poll() is None
                            ):
                                try:
                                    if ws.recv(timeout=1) == "start":
                                        self.pipe(ws, path, notify)
                                    break
                                except TimeoutError:
                                    continue
                    except ValueError:
                        raise
                    except Exception:
                        check_helper()
                        if not self.stop_event.is_set():
                            notify(
                                "Reconnecting desktop · Check server access and registration"
                            )
                    self.stop_event.wait(2)
            finally:
                self.stop()
                try:
                    self.process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
                reader.join(timeout=1)


# Remote desktop on Windows. There is no screen server to start here: the
# client speaks the viewer's protocol (RFB, as noVNC does) itself, straight
# over the connection the dashboard opened. Nothing listens anywhere.
RFB_KEYS = {
    0xFF08: 0x08, 0xFF09: 0x09, 0xFF0D: 0x0D, 0xFF8D: 0x0D, 0xFF1B: 0x1B, 0xFF63: 0x2D,
    0xFFFF: 0x2E, 0xFF50: 0x24, 0xFF57: 0x23, 0xFF55: 0x21, 0xFF56: 0x22, 0xFF51: 0x25,
    0xFF52: 0x26, 0xFF53: 0x27, 0xFF54: 0x28, 0xFFE1: 0xA0, 0xFFE2: 0xA1, 0xFFE3: 0xA2,
    0xFFE4: 0xA3, 0xFFE9: 0xA4, 0xFFEA: 0xA5, 0xFE03: 0xA5, 0xFFE7: 0x5B, 0xFFE8: 0x5C,
    0xFFEB: 0x5B, 0xFFEC: 0x5C, 0xFFE5: 0x14, 0xFF67: 0x5D, 0xFF61: 0x2C, 0xFF13: 0x13,
    0xFF14: 0x91, 0xFF7F: 0x90,
    **{0xFFBE + i: 0x70 + i for i in range(12)},
    **{0xFFB0 + i: 0x60 + i for i in range(10)},
}  # fmt: skip
# Keys Windows tells apart from their number pad twins by an extra flag.
RFB_EXTENDED = {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0xA3, 0xA5, 0x5B, 0x5C, 0x5D}
RFB_MODIFIERS = {0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C}
RFB_CHUNK = 256 * 1024
RFB_TILE = 64
RFB_TALLEST = 256  # rows of one rectangle, so that several can be packed side by side
RFB_FAST, RFB_SLOW = 1 / 30, 0.1  # seconds between two looks at a busy and a quiet screen
RFB_TIGHT, RFB_POINTER, RFB_RESIZE = 7, 0x574D5664, -223
RFB_FENCE, RFB_CONTINUOUS = -312, -313


def rfb_changes(old, new, width, height):
    """The tiles that differ, as (x, y, width, height). Everything when old is None."""
    row, found = width * 4, []
    for y in range(0, height, RFB_TILE):
        end = min(y + RFB_TILE, height)
        if old is not None and old[y * row : end * row] == new[y * row : end * row]:
            continue
        for x in range(0, width, RFB_TILE):
            wide = min(RFB_TILE, width - x)
            if old is None or any(
                old[at : at + wide * 4] != new[at : at + wide * 4]
                for at in range(y * row + x * 4, end * row, row)
            ):
                found.append((x, y, wide, end - y))
    return found


def rfb_photo(picture, width, tile):
    """Whether a tile is more like a photo than like text: hardly a colour comes twice."""
    x, y, wide, high = tile
    row, seen = width * 4, set()
    lines = range(y, y + high, 8)
    for line in lines:
        at = line * row + x * 4
        seen.update(memoryview(picture)[at : at + wide * 4].cast("I"))
    return len(seen) > 0.4 * wide * len(lines)


def rfb_join(tiles):
    """Neighbouring tiles of one kind as larger rectangles: [(x, y, width, height, kind)]."""
    runs = []
    for x, y, wide, high, kind in tiles:
        if runs and runs[-1][1] == y and runs[-1][0] + runs[-1][2] == x and runs[-1][4] == kind:
            runs[-1][2] += wide
        else:
            runs.append([x, y, wide, high, kind])
    joined, above = [], {}
    for run in runs:
        x, y, wide, high, kind = run
        top = above.get((x, wide, kind))
        # The format allows 2048 pixels of width; screens can be wider.
        if top and top[1] + top[3] == y and top[3] + high <= RFB_TALLEST:
            top[3] += high
        else:
            above[x, wide, kind] = run
            joined.append(run)
    return [
        (x + left, y, min(2048, wide - left), high, kind)
        for x, y, wide, high, kind in joined
        for left in range(0, wide, 2048)
    ]


def rfb_jpeg(pixels, width, height, quality):
    """A JPEG of blue, green, red, unused pixels, or None where Qt cannot make one."""
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
    except ImportError:
        return None
    data = QByteArray()
    out = QBuffer(data)
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    image = QImage(pixels, width, height, width * 4, QImage.Format.Format_RGB32)
    return bytes(data) if image.save(out, "JPG", quality) else None


def rfb_box(x, y, width, height, kind):
    return b"".join(n.to_bytes(2, "big") for n in (x, y, width, height)) + (
        kind & 0xFFFFFFFF
    ).to_bytes(4, "big")


class RfbSession:
    """One viewer's session: sends what changed on the screen, takes keys and pointer.

    Two threads, so that neither waits for the other: run() reads what the
    viewer sends, and paint() looks at the screen and sends pictures. Only
    paint() sends once the greeting is over.

    screen gives the picture and takes the input, so the protocol can be
    tested without a Windows desktop: size() -> (width, height), grab(own) ->
    the pixels as blue, green, red, unused bytes from the top row down, where
    own says that the viewer draws the pointer itself, cursor() -> (width,
    height, x, y, RGBA bytes) when the pointer's shape changed and otherwise
    None, pointer(mask, x, y), key(down, keysym) and done().
    """

    def __init__(self, screen, receive, send, stopped):
        self.screen, self.receive, self.send, self.stopped = screen, receive, send, stopped
        self.pending = b""
        self.swap = False  # The viewer wants red first; Windows gives blue first.
        self.encodings = frozenset()
        self.wanted = None  # None, "changes" or "all"
        self.shown = None
        self.size = None
        self.change = threading.Condition()
        self.ended = False
        self.failed = None
        self.announce = self.continuous = False
        self.active = 0  # when something last happened
        # Pictures on their way: the viewer confirms each once it has drawn it.
        self.flying, self.number = deque(), 0
        self.window, self.quickest = 2, None
        self.pool = None

    # What the viewer sends

    def take(self, count):
        """The next count bytes from the viewer."""
        while len(self.pending) < count:
            if self.failed:
                raise self.failed
            if self.stopped():
                raise ConnectionError("stopped")
            self.pending += self.receive(0.5) or b""
        data, self.pending = self.pending[:count], self.pending[count:]
        return data

    def write(self, data):
        for start in range(0, len(data), RFB_CHUNK):
            self.send(data[start : start + RFB_CHUNK])

    def greet(self):
        self.write(b"RFB 003.008\n")
        if not self.take(12).startswith(b"RFB 003."):
            raise ValueError("Unexpected viewer.")
        # No password here: the dashboard already decided who may connect.
        self.write(b"\x01\x01")
        if self.take(1) != b"\x01":
            raise ValueError("Unexpected viewer.")
        self.write(b"\x00\x00\x00\x00")
        self.take(1)
        self.size = self.screen.size()
        name = b"Windows desktop"
        self.write(
            self.size[0].to_bytes(2, "big")
            + self.size[1].to_bytes(2, "big")
            # 32 bits a pixel, 24 used, little-endian, true colour, blue lowest.
            + bytes([32, 24, 0, 1, 0, 255, 0, 255, 0, 255, 16, 8, 0, 0, 0, 0])
            + len(name).to_bytes(4, "big")
            + name
        )

    def handle(self, kind):
        if kind == 0:
            fmt = self.take(19)[3:]
            if fmt[0] != 32 or not fmt[3] or fmt[2]:
                raise ValueError("The viewer asked for a picture format this PC cannot send.")
            shifts = tuple(fmt[10:13])
            if shifts not in ((16, 8, 0), (0, 8, 16)):
                raise ValueError("The viewer asked for a picture format this PC cannot send.")
            self.swap = shifts == (0, 8, 16)
        elif kind == 2:
            count = int.from_bytes(self.take(3)[1:], "big")
            wanted = [int.from_bytes(self.take(4), "big", signed=True) for _ in range(count)]
            with self.change:
                self.encodings = frozenset(wanted)
                # Offered only with both: without confirmations nothing would
                # say that the connection cannot keep up.
                self.announce = {RFB_FENCE, RFB_CONTINUOUS} <= self.encodings
                self.change.notify()
        elif kind == 3:
            incremental = self.take(9)[0]
            with self.change:
                if self.wanted != "all":
                    # Everything, when asked for it or when nothing was shown yet.
                    self.wanted = "changes" if incremental and self.shown is not None else "all"
                self.change.notify()
        elif kind == 4:
            data = self.take(7)
            self.screen.key(bool(data[0]), int.from_bytes(data[3:], "big"))
            self.stir()
        elif kind == 5:
            data = self.take(5)
            self.screen.pointer(
                data[0], int.from_bytes(data[1:3], "big"), int.from_bytes(data[3:5], "big")
            )
            self.stir()
        elif kind == 6:
            length = int.from_bytes(self.take(7)[3:], "big", signed=True)
            # Below zero it is the length of a message about other kinds of text.
            if abs(length) > 1024 * 1024:
                raise ValueError("Unexpected viewer.")
            self.take(abs(length))  # Text copied in the viewer is not taken over.
        elif kind == 150:
            on = self.take(9)[0]
            with self.change:
                self.continuous = bool(on) and RFB_FENCE in self.encodings
                self.change.notify()
        elif kind == 248:
            data = self.take(8)
            payload = self.take(data[7])
            if len(payload) == 4 and not data[3] & 0x80:
                self.arrived(int.from_bytes(payload, "big"))
        else:
            raise ValueError("Unexpected viewer.")

    def stir(self):
        """Something was typed or clicked: look at the screen soon."""
        with self.change:
            self.active = time.monotonic()
            self.change.notify()

    def arrived(self, number):
        """The viewer has drawn a picture. How long it took says what the connection can carry."""
        with self.change:
            while self.flying and self.flying[0][0] <= number:
                took = time.monotonic() - self.flying.popleft()[1]
                # Let go of slowly, since a connection can change for good.
                self.quickest = took if self.quickest is None else min(took, self.quickest * 1.02)
                late = took > 2 * self.quickest + 0.05
                self.window = max(1, self.window - 1) if late else min(8, self.window + 0.25)
            self.change.notify()

    # What it is sent

    def pack(self, picture, width, rect, quality):
        """One rectangle in the viewer's format."""
        import zlib

        x, y, wide, high, photo = rect
        row = width * 4
        if wide == width:
            raw = picture[y * row : (y + high) * row]
        else:
            raw = b"".join(
                picture[at : at + wide * 4] for at in range(y * row + x * 4, (y + high) * row, row)
            )
        if RFB_TIGHT not in self.encodings:
            if self.swap:
                raw = bytearray(raw)
                raw[0::4], raw[2::4] = raw[2::4], raw[0::4]
            return rfb_box(x, y, wide, high, 0) + bytes(raw)
        control, packed = 0x90, rfb_jpeg(raw, wide, high, quality) if photo else None
        if packed is None:
            colours = bytearray(wide * high * 3)
            colours[0::3], colours[1::3], colours[2::3] = raw[2::4], raw[1::4], raw[0::4]
            if len(colours) < 12:
                return rfb_box(x, y, wide, high, RFB_TIGHT) + b"\x00" + bytes(colours)
            # Each on its own, with the viewer's unpacker started afresh, so
            # that several can be packed at the same time.
            packer = zlib.compressobj(1)
            control, packed = 0x01, packer.compress(bytes(colours)) + packer.flush(zlib.Z_SYNC_FLUSH)
            if not photo and len(packed) > len(colours) // 3:
                # It looked like text and is not.
                smaller = rfb_jpeg(raw, wide, high, quality)
                if smaller and len(smaller) < len(packed):
                    control, packed = 0x90, smaller
        size, length = len(packed), b""
        while True:
            # Seven bits at a time, and all eight in a third byte.
            more = size > 127 and len(length) < 2
            length += bytes([size & 127 | 128 if more else size])
            if not more:
                break
            size >>= 7
        return rfb_box(x, y, wide, high, RFB_TIGHT) + bytes([control]) + length + packed

    def update(self, everything, quality):
        """Send what changed since the last picture. Returns whether anything did."""
        own = RFB_POINTER in self.encodings
        shape = self.screen.cursor() if own else None
        size = self.screen.size()
        picture = self.screen.grab(own)
        width, height = size
        if not picture or len(picture) != width * height * 4:
            return False
        rects = []
        if size != self.size:
            if RFB_RESIZE not in self.encodings:
                raise ValueError("The screen size changed. Connect again.")
            self.size, everything = size, True
            rects.append(rfb_box(0, 0, width, height, RFB_RESIZE))
        if shape:
            wide, high, x, y, pixels = shape
            rects.append(rfb_box(x, y, wide, high, RFB_POINTER) + b"\x01\x00" + pixels)
        tight = RFB_TIGHT in self.encodings
        tiles = [
            (*tile, tight and rfb_photo(picture, width, tile))
            for tile in rfb_changes(None if everything else self.shown, picture, width, height)
        ]
        rects.extend(
            self.pool.map(lambda rect: self.pack(picture, width, rect, quality), rfb_join(tiles))
        )
        self.shown = picture
        if not rects:
            return False
        data = b"\x00\x00" + len(rects).to_bytes(2, "big") + b"".join(rects)
        if RFB_FENCE in self.encodings:
            self.number = (self.number + 1) % 2**32
            with self.change:
                self.flying.append((self.number, time.monotonic()))
            # Asks for an answer, which comes when all before it was drawn.
            data += b"\xf8\x00\x00\x00" + (0x80000001).to_bytes(4, "big") + b"\x04"
            data += self.number.to_bytes(4, "big")
        self.write(data)
        return True

    def paint(self):
        from concurrent.futures import ThreadPoolExecutor

        looked = 0
        try:
            with ThreadPoolExecutor(3) as self.pool:
                while True:
                    with self.change:
                        while not self.ended:
                            if self.announce:
                                break
                            now = time.monotonic()
                            pause = RFB_FAST if now - self.active < 1 else RFB_SLOW
                            asked = self.wanted or self.continuous
                            if not asked or len(self.flying) >= self.window:
                                self.change.wait(1)
                            elif looked + pause > now:
                                self.change.wait(looked + pause - now)
                            else:
                                break
                        if self.ended:
                            return
                        if self.announce:
                            self.announce = False
                            self.write(b"\x96")
                            continue
                        # Taken now: the next request can come before this
                        # picture is out, and must not be lost.
                        asked, self.wanted = self.wanted, None
                        # A connection that is behind gets smaller pictures.
                        quality = 80 if self.window >= 2 else 50
                    looked = time.monotonic()
                    sent = self.update(asked == "all", quality)
                    with self.change:
                        if sent:
                            self.active = time.monotonic()
                        elif asked == "all" or not self.wanted:
                            self.wanted = asked
        except Exception as exc:
            self.failed = exc
        finally:
            self.screen.done()

    def run(self):
        self.greet()
        painter = threading.Thread(target=self.paint, daemon=True)
        painter.start()
        try:
            while True:
                self.handle(self.take(1)[0])
        except ConnectionError:
            if not self.stopped():
                raise
        finally:
            with self.change:
                self.ended = True
                self.change.notify()
            painter.join(5)


def pointer_pixels(black, white, width):
    """A pointer as red, green, blue and opacity, from how it looks on black and on white."""
    count, clear = len(black) // 4, []
    pixels = bytearray(count * 4)
    for i in range(count):
        at = i * 4
        through = [white[at + n] - black[at + n] for n in range(3)]
        if min(through) < -8:
            # It turns what is below into its opposite, which no browser can draw.
            clear.append(i)
            pixels[at + 3] = 255
            continue
        opaque = 255 - min(255, max(0, max(through)))
        if opaque:
            for n in range(3):
                pixels[at + n] = min(255, black[at + 2 - n] * 255 // opaque)
            pixels[at + 3] = opaque
    # Such a pointer is black here, with a white edge to be seen on black too.
    for i in clear:
        for x in (-1, 0, 1):
            for y in (-1, 0, 1):
                near = i + x + y * width
                if 0 <= i % width + x < width and 0 <= near < count and not pixels[near * 4 + 3]:
                    pixels[near * 4 : near * 4 + 4] = b"\xff\xff\xff\xff"
    return bytes(pixels)


ADMIN_INPUT = "Allmachine Admin Input"  # its folder and its task, see deploy/windows/admin


def admin_input_ready():
    """Whether the helper for windows with administrator rights is set up here."""
    return WINDOWS and (Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / ADMIN_INPUT / "helper.exe").is_file()


def admin_input_setup(machine, certificate=None, remove=False):
    """Start the setup of that helper, or its removal. Windows asks for administrator rights.

    Returns the key the setup shows, to be compared with the dashboard's. What
    is started is not trusted for coming from here: see setup.c."""
    import ctypes

    portal = Portal(machine["server"], machine.get("certificate") or certificate)
    given = portal.call("admin-input-setup", dict(machine=machine["machine"], key=machine["token"]))
    if not re.fullmatch("[0-9a-f]{128}", str(given.get("key"))):
        raise ValueError("The server's answer makes no sense.")
    folder = Path(tempfile.mkdtemp(prefix="allmachine-setup-"))
    try:
        setup = folder / "Allmachine-Administrator-Windows.exe"
        setup.write_bytes(base64.b64decode(given["setup"], validate=True))
        words = ["/remove"] if remove else ["/install", address(machine["server"]), machine["machine"], given["key"]]
        code = run_as_administrator(ctypes, setup, subprocess.list2cmdline(words))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if code == 5:
        raise ValueError("Nothing was changed.")
    if code:
        raise ValueError("The setup did not finish. Nothing was allowed.")
    return given["fingerprint"]


def run_as_administrator(ctypes, program, words):
    """Ask Windows to start a program with administrator rights, and wait for its end."""
    from ctypes import wintypes

    class Start(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("window", wintypes.HWND), ("verb", wintypes.LPCWSTR),
            ("file", wintypes.LPCWSTR), ("words", wintypes.LPCWSTR), ("folder", wintypes.LPCWSTR), ("show", ctypes.c_int),
            ("instance", wintypes.HINSTANCE), ("list", ctypes.c_void_p), ("kind", wintypes.LPCWSTR), ("key", wintypes.HKEY),
            ("hotkey", wintypes.DWORD), ("icon", wintypes.HANDLE), ("process", wintypes.HANDLE),
        ]  # fmt: skip

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    start = Start(mask=0x40 | 0x100, verb="runas", file=str(program), words=words, show=1)
    start.size = ctypes.sizeof(Start)
    if not shell.ShellExecuteExW(ctypes.byref(start)):
        if ctypes.get_last_error() == 1223:
            raise ValueError("Windows was not given permission. Nothing was changed.")
        raise ValueError("Windows could not start the setup.")
    try:
        code = wintypes.DWORD()
        kernel.WaitForSingleObject(start.process, 0xFFFFFFFF)
        kernel.GetExitCodeProcess(start.process, ctypes.byref(code))
        return code.value
    finally:
        kernel.CloseHandle(start.process)


class AdminInput:
    """Carries the dashboard's signed events to the helper, and its answers back.

    Nothing here is trusted by either end, see allmachine/admin_input.py. It
    only decides which events go to the helper: those that Windows would drop
    from this client. The others are done here, as without the helper."""

    def __init__(self, screen, tell, connect=None):
        self.screen, self.tell, self.connect = screen, tell, connect or self.start
        self.pipe, self.over = None, False
        self.buttons, self.keys = 0, set()  # what the helper holds down
        self.thread = None

    @staticmethod
    def start():
        """Have Windows start the helper, and open its pipe."""
        import ctypes
        from multiprocessing.connection import Client

        number = ctypes.c_ulong()
        ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(number))
        tasks = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32" / "schtasks.exe"
        subprocess.run(
            [str(tasks), "/run", "/tn", ADMIN_INPUT], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=0x08000000, timeout=15, check=True,
        )  # fmt: skip
        end = time.monotonic() + 8
        while True:
            try:
                return Client(rf"\\.\pipe\allmachine-admin-input-{number.value}", family="AF_PIPE")
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)

    def begin(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        why = 8
        try:
            self.pipe = self.connect()
            while not self.over:
                said = self.pipe.recv_bytes(64)
                if said[:2] == b"H\x01" and len(said) == 18:
                    why = 6
                    self.tell("admin-session:" + said[2:].hex())
                elif said[:1] == b"T" and len(said) == 5:
                    self.tell(f"admin-tick:{int.from_bytes(said[1:], 'big')}")
                elif said[:1] == b"E" and len(said) == 2 and 1 <= said[1] <= 7:
                    why = said[1]
                    break
                else:
                    break
        except (OSError, EOFError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            self.close()
            self.buttons, self.keys = 0, set()
            with suppress(Exception):  # The viewer may be gone.
                self.tell(f"admin-end:{why}")

    def close(self):
        pipe, self.pipe = self.pipe, None
        if pipe:
            with suppress(OSError):
                pipe.close()

    def event(self, text):
        """One signed event: to the helper, or done here."""
        data = base64.b64decode(text, validate=True)
        if len(data) != 124 or data[:4] != b"AMI1":
            raise ValueError("Unexpected input.")
        kind, mask = data[4], data[5]
        x, y = int.from_bytes(data[6:8], "big"), int.from_bytes(data[8:10], "big")
        keysym = int.from_bytes(data[10:14], "big")
        pipe = self.pipe
        held = self.buttons if kind == 2 else keysym in self.keys and not mask
        if kind in (2, 3) and not (pipe and (held or self.screen.blocked() == "window")):
            if kind == 2:
                self.screen.pointer(mask, x, y)
            else:
                self.screen.key(bool(mask), keysym)
            return
        if not pipe:
            return
        try:
            pipe.send_bytes(data)
        except (OSError, ValueError):
            return  # run() sees the end as well, and says so.
        if kind == 2:
            # Known here too, or the next one done here would press or let go again.
            self.buttons = self.screen.buttons = mask
        elif kind == 3:
            (self.keys.add if mask else self.keys.discard)(keysym)
            if not mask:
                self.screen.held.discard(RFB_KEYS.get(keysym))


class InputNotice:
    """Tells the viewer when Windows takes no input from this client, and why.

    Texts beside the pictures on the same connection. The dashboard says
    "notices" when it understands them, since an older one would hang up.
    """

    def __init__(self, screen, send, pause=0.5, stir=lambda: None):
        self.screen, self.send, self.pause = screen, send, pause
        self.ended = threading.Event()
        self.thread = None
        self.stir = stir  # tells the session that something was typed or clicked
        self.admin = AdminInput(screen, send)

    def hear(self, said):
        if said.startswith("admin-event:"):
            self.admin.event(said[12:])
            return self.stir()
        if said == "admin-start":
            return self.admin.begin()
        if said == "notices" and not self.thread:
            self.thread = threading.Thread(target=self.watch, daemon=True)
            self.thread.start()
        elif said == "show-desktop":
            self.screen.show_desktop()

    def watch(self):
        told = "input-free"
        with suppress(Exception):  # The connection is gone, and its session ends.
            while not self.ended.is_set():
                now = "input-" + (self.screen.blocked() or "free")
                if now == "input-window" and admin_input_ready():
                    now += "-admin"
                if now != told:
                    self.send(now)
                    told = now
                self.ended.wait(self.pause)

    def close(self):
        self.ended.set()
        self.admin.over = True
        self.admin.close()  # The helper lets go of everything and ends.
        if self.thread:
            self.thread.join(3)


class WindowsScreen:
    """The signed-in person's Windows desktop: its picture, and input into it."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.c, self.w = ctypes, wintypes
        self.user, self.gdi = ctypes.windll.user32, ctypes.windll.gdi32
        self.user.GetDC.restype = wintypes.HDC
        self.gdi.CreateCompatibleDC.restype = wintypes.HDC
        self.gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
        self.gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        self.gdi.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        self.gdi.SelectObject.restype = wintypes.HGDIOBJ
        self.gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        self.gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        self.gdi.DeleteDC.argtypes = [wintypes.HDC]
        self.gdi.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]  # fmt: skip
        self.gdi.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]  # fmt: skip
        self.gdi.PatBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]  # fmt: skip
        self.user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        try:
            # Real pixels, not ones scaled for a high-resolution display.
            self.user.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass
        self.gdi.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
        self.buttons = 0
        self.held = set()
        # Where the viewer last put the pointer. Anywhere else it was moved here.
        self.at, self.moving = None, threading.Lock()
        self.shape = 0  # the pointer whose shape was last told, None when hidden
        self.asleep = False  # Windows hides it until a mouse moves, as after a touch
        self.canvas = None  # what the screen is copied into, kept between pictures
        self.own = None  # this client's rights, see blocked()

    def size(self):
        return self.user.GetSystemMetrics(0), self.user.GetSystemMetrics(1)

    def done(self):
        """Give back what grab() keeps. For the thread that called it."""
        if self.canvas:
            _, memory, bitmap, _ = self.canvas
            self.canvas = None
            self.gdi.DeleteDC(memory)
            self.gdi.DeleteObject(bitmap)

    def grab(self, own=False):
        """The screen's pixels. With own, the viewer draws the pointer where it put it."""
        c = self.c
        width, height = self.size()
        screen = self.user.GetDC(None)
        try:
            if not self.canvas or self.canvas[0] != (width, height):
                self.done()
                memory = self.gdi.CreateCompatibleDC(screen)
                bitmap = self.gdi.CreateCompatibleBitmap(screen, width, height)
                self.gdi.SelectObject(memory, bitmap)
                self.canvas = (width, height), memory, bitmap, c.create_string_buffer(width * height * 4)
            _, memory, bitmap, pixels = self.canvas
            # 0x00CC0020 copies; 0x40000000 includes layered windows.
            if not self.gdi.BitBlt(memory, 0, 0, width, height, screen, 0, 0, 0x40CC0020):
                self.done()
                return b""
            with self.moving:
                elsewhere = self.position() != self.at
            if elsewhere or not own:
                self.draw_pointer(memory)
            header = c.create_string_buffer(40)
            # Size, width, minus height for top-down rows, one plane, 32 bits.
            import struct

            struct.pack_into("<IiiHHI", header, 0, 40, width, -height, 1, 32, 0)
            if not self.gdi.GetDIBits(memory, bitmap, 0, height, pixels, header, 0):
                return b""
            return pixels.raw
        finally:
            self.user.ReleaseDC(None, screen)

    def pointer_shape(self):
        """The pointer showing now: its handle, its hot spot and its place. None when hidden."""
        c, w = self.c, self.w

        class Info(c.Structure):
            _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("cursor", w.HANDLE), ("at", w.POINT)]  # fmt: skip

        class Icon(c.Structure):
            _fields_ = [("icon", w.BOOL), ("x", w.DWORD), ("y", w.DWORD), ("mask", w.HBITMAP), ("color", w.HBITMAP)]  # fmt: skip

        info = Info()
        info.size = c.sizeof(Info)
        # Flag 1: the pointer is showing. Programs hide it while typing or in video.
        known = self.user.GetCursorInfo(c.byref(info))
        self.asleep = bool(known and info.flags & 2)
        if not known or not info.flags & 1 or not info.cursor:
            return None
        shape = Icon()
        spot, size = (0, 0), (32, 32)
        self.user.GetIconInfo.argtypes = [w.HANDLE, c.c_void_p]
        if self.user.GetIconInfo(info.cursor, c.byref(shape)):
            # Where in its picture the pointer points, and two bitmaps to give back.
            spot = (shape.x, shape.y)
            about = (c.c_long * 8)()
            if self.gdi.GetObjectW(shape.color or shape.mask, c.sizeof(about), about):
                # Without colours, the two masks stand one above the other.
                size = (about[1], about[2] if shape.color else about[2] // 2)
            for bitmap in (shape.mask, shape.color):
                if bitmap:
                    self.gdi.DeleteObject(bitmap)
        return info.cursor, spot, size, (info.at.x, info.at.y)

    def draw_icon(self, target, x, y, icon):
        c, w = self.c, self.w
        self.user.DrawIconEx.argtypes = [
            w.HDC, c.c_int, c.c_int, w.HANDLE, c.c_int, c.c_int, w.UINT, w.HANDLE, w.UINT,
        ]  # fmt: skip
        self.user.DrawIconEx(target, x, y, icon, 0, 0, 0, None, 0x0003)

    def draw_pointer(self, target):
        """Paint the mouse pointer where it is: a screen copy does not include it."""
        found = self.pointer_shape()
        if found:
            icon, spot, _, at = found
            self.draw_icon(target, at[0] - spot[0], at[1] - spot[1], icon)

    def cursor(self):
        """The pointer's shape for a viewer that draws it, when it changed since the last time."""
        found = self.pointer_shape()
        icon = found and found[0]
        if icon == self.shape:
            return None
        self.shape = icon
        if not found:
            return 0, 0, 0, 0, b""
        _, spot, (width, height), _ = found
        if not (0 < width <= 256 and 0 < height <= 256):
            return 0, 0, 0, 0, b""
        # Drawn on black and on white: the difference is how much shines through.
        return width, height, *spot, pointer_pixels(
            self.icon_on(0x00000042, icon, width, height), self.icon_on(0x00FF0062, icon, width, height), width
        )

    def icon_on(self, ground, icon, width, height):
        import struct

        screen = self.user.GetDC(None)
        memory = self.gdi.CreateCompatibleDC(screen)
        bitmap = self.gdi.CreateCompatibleBitmap(screen, width, height)
        try:
            self.gdi.SelectObject(memory, bitmap)
            self.gdi.PatBlt(memory, 0, 0, width, height, ground)
            self.draw_icon(memory, 0, 0, icon)
            header = self.c.create_string_buffer(40)
            struct.pack_into("<IiiHHI", header, 0, 40, width, -height, 1, 32, 0)
            pixels = self.c.create_string_buffer(width * height * 4)
            self.gdi.GetDIBits(memory, bitmap, 0, height, pixels, header, 0)
            return pixels.raw
        finally:
            self.gdi.DeleteDC(memory)
            self.gdi.DeleteObject(bitmap)
            self.user.ReleaseDC(None, screen)

    def inputs(self, *events):
        """Hand keyboard events to Windows as if they were typed."""
        c, w = self.c, self.w

        class Key(c.Structure):
            _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", c.c_void_p)]  # fmt: skip

        class Union(c.Union):
            _fields_ = [("key", Key), ("pad", c.c_byte * 32)]

        class Input(c.Structure):
            _fields_ = [("kind", w.DWORD), ("data", Union)]

        batch = (Input * len(events))()
        for item, (vk, scan, flags) in zip(batch, events, strict=True):
            item.kind = 1
            item.data.key = Key(vk, scan, flags, 0, None)
        self.user.SendInput(len(events), batch, c.sizeof(Input))

    def key(self, down, keysym):
        release = 0 if down else 0x0002
        vk = RFB_KEYS.get(keysym)
        if vk is None:
            code = keysym - 0x01000000 if keysym >= 0x01000000 else keysym
            if not 0x20 <= code <= 0x10FFFF or 0x7F <= code < 0xA0:
                return
            if self.held & RFB_MODIFIERS and code < 0x80:
                # With Ctrl, Alt or the Windows key held it is a shortcut: the
                # key itself is meant, not the character it would type.
                vk = self.user.VkKeyScanW(code) & 0xFF
                if vk == 0xFF:
                    return
            else:
                text = chr(code).encode("utf-16-le")
                units = [int.from_bytes(text[i : i + 2], "little") for i in range(0, len(text), 2)]
                self.inputs(*((0, unit, 0x0004 | release) for unit in units))
                return
        if down:
            self.held.add(vk)
        else:
            self.held.discard(vk)
        self.inputs((vk, 0, release | (0x0001 if vk in RFB_EXTENDED else 0)))

    def pointer(self, mask, x, y):
        with self.moving:
            if self.asleep:
                # Being placed does not wake it, a movement does.
                self.user.mouse_event(0x0001, 1, 1, 0, 0)
                self.asleep = False
            self.user.SetCursorPos(x, y)
            self.at = (x, y)
        for bit, press, lift in ((1, 0x0002, 0x0004), (2, 0x0020, 0x0040), (4, 0x0008, 0x0010)):
            if (mask ^ self.buttons) & bit:
                self.user.mouse_event(press if mask & bit else lift, 0, 0, 0, 0)
        # Wheel steps arrive as two more buttons, pressed and let go.
        for bit, turn in ((8, 120), (16, -120)):
            if mask & bit and not self.buttons & bit:
                self.user.mouse_event(0x0800, 0, 0, turn, 0)
        self.buttons = mask

    def rights(self, process):
        """How much a process may do: 0x2000 is ordinary, 0x3000 an administrator's.

        None when it has ended. One that may not even be asked counts as more."""
        c, w = self.c, self.w
        kernel = c.WinDLL("kernel32", use_last_error=True)
        security = c.WinDLL("advapi32", use_last_error=True)
        kernel.OpenProcess.restype = w.HANDLE
        kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        kernel.CloseHandle.argtypes = [w.HANDLE]
        security.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)]
        security.GetTokenInformation.argtypes = [
            w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD),
        ]  # fmt: skip
        security.GetSidSubAuthorityCount.restype = c.POINTER(c.c_ubyte)
        security.GetSidSubAuthorityCount.argtypes = [c.c_void_p]
        security.GetSidSubAuthority.restype = c.POINTER(w.DWORD)
        security.GetSidSubAuthority.argtypes = [c.c_void_p, w.DWORD]
        opened, token = kernel.OpenProcess(0x1000, False, process), w.HANDLE()  # only to ask about it
        if not opened:
            return 0xFFFF if c.get_last_error() == 5 else None
        try:
            if not security.OpenProcessToken(opened, 0x0008, c.byref(token)):
                return 0xFFFF if c.get_last_error() == 5 else None
            try:
                said, size = c.create_string_buffer(128), w.DWORD()
                if not security.GetTokenInformation(token, 25, said, len(said), c.byref(size)):
                    return None
                sid = c.cast(said, c.POINTER(c.c_void_p))[0]
                last = security.GetSidSubAuthorityCount(sid)[0] - 1
                return security.GetSidSubAuthority(sid, last)[0]
            finally:
                kernel.CloseHandle(token)
        finally:
            kernel.CloseHandle(opened)

    def blocked(self):
        """Why Windows takes no input from here: "window" while one with more rights
        is in front, also for the pointer elsewhere, "prompt" on a protected
        screen such as the question for such rights, or "" when it does."""
        self.user.OpenInputDesktop.restype = self.w.HANDLE
        self.user.CloseDesktop.argtypes = [self.w.HANDLE]
        desktop = self.user.OpenInputDesktop(0, False, 0x0100)
        if not desktop:
            return "prompt"
        self.user.CloseDesktop(desktop)
        self.user.GetForegroundWindow.restype = self.w.HWND
        self.user.GetWindowThreadProcessId.argtypes = [self.w.HWND, self.c.c_void_p]
        window, process = self.user.GetForegroundWindow(), self.w.DWORD()
        if not window or not self.user.GetWindowThreadProcessId(window, self.c.byref(process)):
            return ""
        if self.own is None:
            self.own = self.rights(os.getpid()) or 0x2000
        return "window" if (self.rights(process.value) or 0) > self.own else ""

    def show_desktop(self):
        """Have Windows minimize all windows. Its shell may, where this client may not."""
        self.user.FindWindowW.restype = self.w.HWND
        self.user.PostMessageW.argtypes = [self.w.HWND, self.w.UINT, self.w.WPARAM, self.w.LPARAM]
        shell = self.user.FindWindowW("Shell_TrayWnd", None)
        if shell:
            self.user.PostMessageW(shell, 0x0111, 419, 0)  # its command "Show the desktop"

    def release(self):
        """Let go of whatever the viewer still held when it left."""
        for vk in list(self.held):
            self.inputs((vk, 0, 0x0002 | (0x0001 if vk in RFB_EXTENDED else 0)))
        self.held.clear()
        self.pointer(0, *self.position())

    def position(self):
        point = self.w.POINT()
        self.user.GetCursorPos(self.c.byref(point))
        return point.x, point.y
