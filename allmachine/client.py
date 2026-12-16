"""Local project launcher, separate from the optional background worker."""

import hashlib
import http.cookiejar
import importlib
import io
import json
import os
import platform
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import webbrowser
from collections import deque
from contextlib import contextmanager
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

from . import updates
from .common import label, private_ipv4, projects, web_url
from .updates import VERSION, DirectOnly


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
        top, text="Agent desktop", command=lambda: webbrowser.open(desktop)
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
            status.set("Browser access · Open the dashboard or agent desktop above.")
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
        try:
            json.dump(data, out, indent=2)
            out.flush()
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


class Portal:
    """Isolated in-memory dashboard login. Never forward a login across hosts."""

    def __init__(self, url, certificate=None):
        self.url = address(url)
        self.certificate = certificate
        self.cookies = http.cookiejar.CookieJar()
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
        body = None if data is None else json.dumps(data).encode()
        req = Request(
            self.url + "/api/" + endpoint,
            body,
            headers={
                "User-Agent": "Allmachine-Launcher/" + VERSION + " (Linux)",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": self.url,
            },
        )
        try:
            with self.opener.open(req, timeout=10) as response:
                return json.load(response)
        except HTTPError as exc:
            with exc:
                detail = exc.read(300).decode(errors="replace").strip()
            if exc.code == 401:
                raise PermissionError("Your sign-in expired. Sign in again.") from None
            if not detail or "<" in detail:
                detail = f"Server returned HTTP {exc.code}."
            raise ValueError(detail) from None

    def sign_in(self, name, password):
        self.call("login", dict(name=name, password=password))
        return self.call("client-info")

    def logout(self):
        try:
            self.call("logout", {})
        finally:
            self.cookies.clear()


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
                headers={"User-Agent": "Allmachine-Launcher/" + VERSION},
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
def tools_dir():
    return Path.home() / ".local/share/allmachine/transport"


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


def requirements():
    missing = []
    for tool in ("sshfs", "fusermount3", "findmnt", "xdg-open"):
        if not shutil.which(tool):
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
    if any(tool != "websockets" for tool in missing):
        raise ValueError(
            "Install missing system packages with this distribution’s software manager: "
            + ", ".join(missing)
        )
    return []


def setup_tools(missing, terminal=False, screen=False):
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
    if "websockets" in missing:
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
            ],
            check=True,
            timeout=240,
        )
        importlib.invalidate_caches()
    remaining = (
        (["websockets"] if not websocket_client() else []) if screen else requirements()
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
            target = urlsplit(address(origin))
            pem = portal.certificate if origin == portal.url else profile["certificate"]
            context = trusted_context(pem) if pem else ssl.create_default_context()
            ticket = portal.call("share-ticket", dict(origin=origin, share=identity))[
                "ticket"
            ]
            ws = connect(
                "wss://" + target.netloc + "/api/share",
                origin=origin,
                proxy=None,
                ssl=context,
                compression=None,
                open_timeout=8,
                close_timeout=2,
                ping_interval=15,
                ping_timeout=15,
                max_size=65536,
                user_agent_header="Allmachine-Launcher/" + VERSION + " (Linux)",
            )
            try:
                if (
                    not isinstance(ws.socket, ssl.SSLSocket)
                    or ws.socket.server_hostname != target.hostname
                    or ws.request.headers["Host"] != target.netloc
                    or ws.request.path != "/api/share"
                ):
                    raise ValueError("Unexpected folder tunnel destination.")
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


def mount_info(path):
    # Reading mountinfo doesn't trigger a lookup on a dead FUSE connection.
    with open("/proc/self/mountinfo") as mounts:
        for line in mounts:
            fields, _, fs = line.partition(" - ")
            if fields.split()[4].replace(r"\040", " ") == str(path):
                return tuple(fs.split()[:2])
    return None


class MountLinks:
    """Shortcuts for this launcher's verified mounts, managed on the UI thread."""

    def __init__(self, config_dir, home):
        self.folder = home / "allmachine-mounts"
        self.state = config_dir / "mount-links.json"

    @contextmanager
    def _directory(self):
        self.folder.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError(
                    "Use a personal, non-shared ~/allmachine-mounts directory."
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
        raise ValueError("No free shortcut name in ~/allmachine-mounts.")

    def remove(self, target=None):
        """Remove one disconnected mount's links, or prune stale links at startup."""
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

    def __init__(self, server, identity, user):
        digest = hashlib.sha256(
            json.dumps([server, user, identity]).encode()
        ).hexdigest()[:20]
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
        self.source = "allmachine-" + digest
        self.identity = identity
        self.closed = threading.Event()
        self.stopped = threading.Event()
        self.cleanup_lock = threading.Lock()
        self.error = ""
        self.proc = self.ws = None
        self.origin = None

    def place(self):
        return dict(
            kind="share",
            root=str(self.target),
            mount=str(self.target),
            source=self.source,
        )

    def alive(self):
        return (
            not self.closed.is_set()
            and self.proc
            and self.proc.poll() is None
            and mount_info(self.target) == ("fuse.sshfs", self.source)
        )

    def start(self, portal, profile, mode):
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
            if mount_info(self.target) == ("fuse.sshfs", self.source):
                subprocess.run(
                    ["fusermount3", "-u", "-z", str(self.target)],
                    timeout=6,
                    capture_output=True,
                )
        try:
            self.target.rmdir()
        except OSError:
            pass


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
    return Path.home() / ".local/share/allmachine/tools" / updates.COSMIC_HELPER


def screen_server():
    if cosmic_session():
        # The stock 1.16.2 helper cannot negotiate COSMIC’s RGBA stream.
        # Offer the compatible build even when the stock server exists.
        helper = cosmic_directory() / "w0vncserver"
        if helper.is_file() and not helper.is_symlink() and os.access(helper, os.X_OK):
            return str(helper)
        return None
    prefix = "w0" if wayland() else "x0"
    local = Path.home() / ".local/share/allmachine/tools" / (prefix + "vncserver")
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
    tools = Path.home() / ".local/share/allmachine/tools"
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
            "Install the launcher from your HTTPS dashboard to get the COSMIC helper."
        )
    manifest = json.loads(updates.read(origin, "launcher-version", 4096))
    helper = manifest.get("wayland_helper")
    if not isinstance(helper, dict) or helper.get("version") != updates.COSMIC_HELPER:
        raise ValueError(
            "Check for launcher updates. The server must offer the matching COSMIC helper."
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
    return (
        Path.home() / ".local/state/allmachine" / hashlib.sha256(identity).hexdigest()
    )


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
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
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
        return "PipeWire and TigerVNC could not agree on a video format. Check for launcher updates and run Install VNC tools."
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

    def serve(self, machine, cert, notify):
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
