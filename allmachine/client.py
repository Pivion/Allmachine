"""Local project launcher, separate from the optional background worker."""

import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import webbrowser
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from queue import SimpleQueue
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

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
    state.setdefault("approved", [])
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


def network_root(folder):
    folder = Path(folder)
    if not folder.is_absolute() or folder.is_symlink() or not folder.is_dir():
        raise ValueError("Select an existing folder.")
    with os.scandir(folder) as entries:
        next(entries, None)
    fs = json.loads(
        subprocess.check_output(
            ["findmnt", "-J", "-T", str(folder), "-o", "SOURCE,TARGET,FSTYPE"],
            timeout=6,
        )
    )["filesystems"][0]
    if fs["fstype"] not in ("nfs", "nfs4", "smb3", "cifs"):
        raise ValueError("No NAS filesystem is mounted here.")
    return dict(kind="nas", root=str(folder), source=fs["source"], mount=fs["target"])


def split_source(value):
    """Reject options, shell punctuation and paths outside a dedicated export."""
    if not isinstance(value, str):
        raise ValueError("Select a published NFS share.")
    host, separator, folder = value.partition(":/")
    if not separator or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host):
        raise ValueError(
            "Use a NAS hostname or private IPv4 address and an absolute NFS export."
        )
    if (
        not folder
        or len(folder) > 2048
        or any(
            not label(part) or any(c in part for c in (":", ",", "[", "]"))
            for part in folder.split("/")
        )
    ):
        raise ValueError("Choose a specific NFS export with a valid path.")
    return host, "/" + folder


def source_plan(item):
    source = item.get("source", "")
    sub = item.get("folder", "")
    # Linux bind mounts may include a filesystem-relative suffix.
    if "[" in source and source.endswith("]"):
        source, extra = source[:-1].split("[", 1)
        sub = "/".join(filter(None, [extra.lstrip("/"), sub]))
    split_source(source)
    if sub and not all(label(s) for s in sub.split("/")):
        raise ValueError("Invalid project subfolder.")
    return source, sub


def local_route(address):
    ip = shutil.which("ip")
    if not ip:
        raise ValueError("Install iproute2 to verify the private connection.")
    rows = json.loads(
        subprocess.check_output(
            [ip, "-j", "route", "get", address], timeout=4, stderr=subprocess.DEVNULL
        )
    )
    if not rows or not rows[0].get("dev"):
        raise ValueError("No route to the NAS. Connect to your VPN.")
    return rows[0]["dev"]


def private_source(source, lan, verified, interface=""):
    host, path = split_source(source)
    ips = {
        item[4][0]
        for item in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    }
    if not ips or not all(
        private_ipv4(ip) or IPv4Address(ip) in IPv4Network("100.64.0.0/10")
        for ip in ips
    ):
        raise ValueError(
            "Automatic NFS requires a private NAS address reachable over LAN or VPN."
        )
    ip = sorted(ips)[0]
    device = local_route(ip)
    trusted_vpn = bool(interface and device == interface)
    if not trusted_vpn and not (
        verified and lan and local_route(urlsplit(lan).hostname) == device
    ):
        raise ValueError(
            "Private route not verified. Connect to your home network or select your VPN interface in Preferences."
        )
    return ip + ":" + path


def mount_target(source):
    digest = hashlib.sha256(source.encode()).hexdigest()[:20]
    return Path("/run") / f"allmachine-{os.getuid()}-{digest}"


def mount_command(source):
    host, _ = split_source(source)
    if not private_ipv4(host) and IPv4Address(host) not in IPv4Network("100.64.0.0/10"):
        raise ValueError("Public NFS addresses are not supported.")
    return [
        "/usr/bin/pkexec",
        "/usr/bin/systemd-mount",
        "--collect",
        "--automount=yes",
        "--canonicalize=no",
        "--timeout-idle-sec=300s",
        "--type=nfs",
        "--options=vers=4,hard,nosuid,nodev",
        "--",
        source,
        str(mount_target(source)),
    ]


def mount_nfs(source, subfolder, authorize=False):
    """Create a transient systemd automount for one locally approved source."""
    if subfolder and not all(label(p) for p in subfolder.split("/")):
        raise ValueError("Invalid project folder.")
    command = mount_command(source)
    target = mount_target(source)
    if target.is_symlink():
        raise ValueError("Unexpected mount target.")
    mounted = subprocess.run(
        ["findmnt", "-rn", "--mountpoint", str(target), "-o", "FSTYPE"],
        capture_output=True,
        timeout=5,
        text=True,
    )
    if mounted.returncode != 0:
        if not authorize:
            raise ValueError(
                "Connect this share to enable automatic mounting for this boot."
            )
        if not any(
            Path(d, "mount.nfs").is_file() for d in ("/usr/sbin", "/sbin", "/usr/bin")
        ):
            raise ValueError("Install the NFS client (nfs-utils or nfs-common) first.")
        if not all(Path(p).is_file() for p in command[:2]):
            raise ValueError(
                "Install systemd-mount and polkit or choose an existing mount."
            )
        result = subprocess.run(command, capture_output=True, timeout=120, text=True)
        if result.returncode:
            raise ValueError(
                "Mount was not approved or failed. " + result.stderr.strip()[:250]
            )
    item = network_root(target)
    if item["source"] != source or item["mount"] != str(target):
        raise ValueError("Unexpected mount source. Check the NAS export and VPN route.")
    folder = target
    for part in subfolder.split("/") if subfolder else []:
        folder = folder / part
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("The configured project subfolder is unavailable.")
    item["root"] = str(folder)
    return item


def export_setting(item):
    source, folder = source_plan(item)
    return {"name": item["name"], "source": source, "folder": folder}


def approve_task(project, name, executable, args):
    import shlex

    if not label(project) or not label(name):
        raise ValueError("Choose a project and a valid task name.")
    file = Path(executable)
    if not file.is_absolute() or not file.is_file() or not os.access(file, os.X_OK):
        raise ValueError("Select an executable on this computer.")
    return [str(file), *shlex.split(args)]


def start_worker(cfg, stop, notify):
    from .worker import serve

    try:
        serve(cfg, stop=stop, notify=notify)
    except Exception as exc:
        notify(str(exc))
