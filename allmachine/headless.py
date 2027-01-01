"""Headless Linux client. The private key and local consent never go in argv."""

import argparse
import contextlib
import ctypes
import getpass
import hashlib
import importlib.resources
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import client, updates, worker
from .common import DEVICE_SWITCHES, device_settings, label, load

try:
    import fcntl
except ImportError:
    fcntl = None  # Windows, where only temporary() is used of this file.

WINDOWS = client.WINDOWS
HOME = Path.home()
CONFIG = HOME / ".config/allmachine/cli"
KEY = CONFIG / "machine.json"
BIN = HOME / ".local/bin/allmachine"
UNIT = HOME / ".config/systemd/user/allmachine-cli.service"
OLD_SERVICE = """[Unit]
Description=Allmachine Linux launcher
After=network-online.target

[Service]
Type=simple
ExecStart=%h/.local/bin/allmachine run
Restart=on-failure
RestartSec=10
KillMode=mixed
TimeoutStopSec=infinity
NoNewPrivileges=yes
UMask=0077

[Install]
WantedBy=default.target
"""
# SSHFS needs the distribution's setuid fusermount3. Retain the service
# restriction for command and terminal threads and their descendants.
SERVICE = OLD_SERVICE.replace("NoNewPrivileges=yes\n", "")


def restricted(func, *args):
    if WINDOWS:
        # An ordinary account there gets more only through a prompt on the screen.
        return func(*args)
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS, per Linux thread
        raise OSError(ctypes.get_errno(), "Unable to restrict the service thread.")
    return func(*args)


DEFAULTS = dict(
    worker=True,
    metrics=True,
    commands=False,
    terminal=False,
    desktop=False,
    timeout=1800,
    autostart=False,
    remote_config=False,
    remote_updates=False,
)


def origin():
    site = importlib.resources.files("allmachine") / "site.json"
    if site.is_file():
        return client.address(json.loads(site.read_text())["url"])
    raise ValueError("Provide --server https://your-dashboard.")


def key():
    if not KEY.exists():
        raise ValueError(
            "Register first with allmachine register or allmachine import FILE."
        )
    if (
        KEY.is_symlink()
        or KEY.stat().st_uid != os.getuid()
        or KEY.stat().st_mode & 0o077
    ):
        raise ValueError("Check ownership and private permissions on " + str(KEY))
    return json.loads(KEY.read_text())


def register(url, name, identifier, secret, cert=None):
    if (
        not label(name)
        or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", identifier)
        or not isinstance(secret, str)
        or len(secret) < 32
    ):
        raise ValueError("Invalid machine registration.")
    if cert:
        client.Portal(url, cert)
    state = dict(
        kind="cli",
        settings={k: DEFAULTS[k] for k in (*DEVICE_SWITCHES, "timeout")},
        grants=dict(DEFAULTS),
        applied=0,
        checked=0,
    )
    client.private_json(
        KEY,
        dict(
            server=client.address(url),
            machine=identifier,
            name=name,
            token=secret,
            certificate=cert,
            managed=state,
        ),
    )
    print(
        "Registered",
        identifier,
        "· Monitoring only. Use allmachine config-menu to set permissions.",
    )


def login(url, cert, user):
    print("Signing in to", url)
    if not sys.stdin.isatty():
        raise ValueError(
            "Sign in from an interactive terminal. For provisioning use an install command or a private registration file."
        )
    user = user or input("Dashboard username: ").strip()
    portal = client.Portal(url, cert)
    profile = portal.sign_in(user, getpass.getpass("Dashboard password: "))
    return portal, profile


def systemctl(*args, check=True):
    return subprocess.run(["systemctl", "--user", *args], check=check, cwd=HOME)


def setup_unit():
    if not BIN.is_file():
        raise ValueError("Use the installer first.")
    if UNIT.is_symlink() or (
        UNIT.exists() and UNIT.read_text() not in (SERVICE, OLD_SERVICE)
    ):
        raise ValueError("Existing service file differs. Review " + str(UNIT))
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(SERVICE)
    systemctl("daemon-reload")


LINGER_HINT = (
    "This service stops when you log out of this machine and starts again at your "
    "next login. Turn on Automatic startup to keep it running with nobody logged in "
    "(allmachine set autostart on). If it is already on, this machine's login policy "
    "refused the change and an administrator must run: sudo loginctl enable-linger "
)


def stays_after_logout():
    """Whether systemd keeps this account's services running with nobody logged in.

    Without lingering, the user manager and this service stop when the last
    session ends, so the machine goes offline until someone logs in again.
    Returns None when it cannot be determined.
    """
    try:
        answer = subprocess.run(
            ["loginctl", "show-user", str(os.getuid()), "--property=Linger", "--value"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return {"yes": True, "no": False}.get(answer)


def keep_after_logout():
    """Ask systemd to keep this account's services running with nobody logged in.

    Automatic startup means the machine should be online whenever it is powered,
    not only while its account has a session. The login service lets an account
    change this for itself by default; where policy refuses, nothing changes.
    Returns the resulting state as stays_after_logout() does.
    """
    state = stays_after_logout()
    if state is not False:
        return state
    try:
        subprocess.run(
            ["loginctl", "--no-ask-password", "enable-linger", getpass.getuser()],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
    except (OSError, KeyError, subprocess.SubprocessError):
        return False
    return stays_after_logout()


def linger_note():
    if stays_after_logout() is False:
        print(LINGER_HINT + getpass.getuser(), file=sys.stderr)


def autostart(enabled):
    if enabled and not UNIT.exists():
        setup_unit()
    if UNIT.exists():
        if UNIT.is_symlink() or UNIT.read_text() not in (SERVICE, OLD_SERVICE):
            raise ValueError(
                "The user service was changed locally. Review it before changing automatic startup."
            )
        systemctl("enable" if enabled else "disable", UNIT.name)
        if enabled:
            keep_after_logout()


def replace_binary(payload):
    BIN.parent.mkdir(parents=True, exist_ok=True)
    if BIN.is_symlink():
        raise ValueError(
            f"{BIN} is a link to another installation. Choose a different Linux account or remove the link first."
        )
    if BIN.exists():
        try:
            with ZipFile(BIN) as archive:
                archive.getinfo("allmachine/headless.py")
        except Exception as exc:
            raise ValueError(f"{BIN} already belongs to another program.") from exc
    with tempfile.NamedTemporaryFile(dir=BIN.parent, delete=False) as out:
        path = Path(out.name)
        out.write(payload)
    try:
        path.chmod(0o700)
        path.replace(BIN)
    finally:
        path.unlink(missing_ok=True)


def install(profile, approved=False):
    if profile and KEY.exists():
        raise ValueError(
            "Already registered. Use config-menu or forget the registration first."
        )
    replace_binary(Path(sys.argv[0]).resolve().read_bytes())
    print("Installed", BIN, flush=True)
    if str(BIN.parent) not in os.get_exec_path():
        print(
            "Use ~/.local/bin/allmachine until ~/.local/bin is on your PATH.",
            flush=True,
        )
    if not profile:
        print(
            "Run",
            BIN,
            "register or import a private registration with",
            BIN,
            "import FILE",
        )
        return
    machine = client.provision(profile, "cli", KEY, approved=approved)
    print("Registered", machine["machine"], flush=True)
    try:
        setup_unit()
        autostart(machine["managed"]["settings"]["autostart"])
        systemctl("start", UNIT.name)
        print(
            "Started the user service. Use allmachine config-menu or allmachine status."
        )
        linger_note()
    except (FileNotFoundError, subprocess.CalledProcessError):
        print(
            "A systemd user session is unavailable. Starting in the foreground. Boot startup needs a service manager.",
            flush=True,
        )
        return subprocess.call([str(BIN), "run"], cwd=HOME)


def print_news(origin):
    """What an available update changes, for versions newer than this copy."""
    newer = [
        entry
        for entry in updates.news(origin)
        if updates.version(entry[0]) > updates.version(updates.installed())
    ]
    if newer:
        print(updates.describe(newer))


def upgrade(machine, check=False):
    from .common import web_url

    url = web_url(machine["server"], origin=True)
    manifest = json.loads(updates.read(url, "cli-version", 4096))
    if not updates.is_newer(manifest):
        print("Up to date", updates.label())
        return False
    print("Available", updates.label(updates.offered(manifest)))
    print_news(url)
    if check:
        return False
    payload = updates.read(url, "cli-update", updates.MAX_SIZE)
    if hashlib.sha256(payload).hexdigest() != manifest["sha256"]:
        raise ValueError("The update checksum changed.")
    import io

    with ZipFile(io.BytesIO(payload)) as archive:
        if (
            archive.testzip()
            or json.loads(archive.read("allmachine/site.json"))["url"] != url
        ):
            raise ValueError("Unexpected update contents.")
        archive.getinfo("allmachine/headless.py")
    replace_binary(payload)
    print("Updated", BIN)
    return True


def options(machine):
    state = machine["managed"]
    return dict(state["grants"], **state["settings"])


def set_terminal_sudo(machine, enabled):
    """Local only. Never include this flag in grants, remote settings or enrollment."""
    if (
        enabled
        and UNIT.is_file()
        and not UNIT.is_symlink()
        and UNIT.read_text() == OLD_SERVICE
    ):
        setup_unit()
        print(
            "Migrated the original service. Restart it when idle with allmachine service restart."
        )
    machine["terminal_sudo"] = enabled
    client.private_json(KEY, machine)
    print(
        "Remote terminal uses the Linux account’s normal privilege policy."
        if enabled
        else "Remote terminal privilege elevation disabled."
    )


def setting_change(name, text):
    """One setting from the command line, as the menu would return it."""
    if name == "timeout":
        if not text.isdigit():
            raise ValueError("Give the command time limit in seconds, or 0 for no limit.")
        return {name: int(text)}
    choice = text.lower()
    if choice not in ("on", "off", "yes", "no", "true", "false"):
        raise ValueError("Use on or off.")
    return {name: choice in ("on", "yes", "true")}


def current(machine):
    """Every setting that can be switched on this machine, as it is now."""
    values = dict(
        options(machine),
        terminal_sudo=machine.get("terminal_sudo") is True,
        tunnels=client.tunnel_settings(CONFIG)["enabled"],
    )
    values.pop("desktop", None)
    return values


def configure(machine, changes):
    before = current(machine)
    values = dict(before, **changes)
    if values == before:
        print("No changes.")
        return
    terminal_sudo, tunnels = values.pop("terminal_sudo", False), values.pop("tunnels")
    values = device_settings(dict(values, desktop=False), "cli", install=True)
    requests = [
        k
        for k in (
            "terminal",
            "commands",
            "remote_config",
            "remote_updates",
            "autostart",
        )
        if values[k] and not before[k]
    ]
    if terminal_sudo and not before["terminal_sudo"]:
        requests.append("terminal_sudo")
        print(
            "Terminal users can use sudo and other privileged programs under your Linux account’s existing policy, including any passwordless rules."
        )
    if requests:
        print("Enabling", ", ".join(requests))
        if "remote_config" in requests:
            print(
                "Dashboard admins can later turn on all services, including remote terminal and agent commands."
            )
        if "remote_updates" in requests:
            print("Admins can install new client versions from this server.")
        if "terminal" in requests or "commands" in requests:
            print(
                "Remote users will be able to run arbitrary commands as your Linux account."
            )
        if input("Type yes to approve: ").strip().lower() != "yes":
            return
    if values["terminal"] or values["remote_config"]:
        install_tools(terminal=True)
    if values["autostart"] != before["autostart"]:
        autostart(values["autostart"])
    state = machine["managed"]
    state.update(
        report_once=True,
        grants=values,
        settings={k: values[k] for k in (*DEVICE_SWITCHES, "timeout")},
    )
    if terminal_sudo != before["terminal_sudo"]:
        set_terminal_sudo(machine, terminal_sudo)
    else:
        client.private_json(KEY, machine)
    if tunnels != before["tunnels"]:
        client.save_tunnel_settings(CONFIG, dict(client.tunnel_settings(CONFIG), enabled=tunnels))
    print("Saved. A running client will pick up the changes.")


def install_tools(*, terminal=False, mount=False, publish=False):
    missing = client.requirements(headless=True) if mount else []
    if terminal:
        missing.extend(client.terminal_requirements())
    if publish:
        missing.extend(client.publishing_tools())
    if missing:
        client.setup_tools(
            sorted(set(missing)), terminal=True, screen=not mount, headless=True
        )


def credentials(machine):
    return client.saved_login(CONFIG, machine["server"], machine=machine)


def signout(machine):
    record = credentials(machine)
    if record:
        client.forget_saved(CONFIG, record)
        try:
            client.Portal(machine["server"], machine.get("certificate")).call(
                "forget-launcher", dict(secret=record["secret"])
            )
        except (ValueError, OSError):
            print(
                "Signed out locally. Revoke the saved sign-in in My account when the server is available."
            )
            return
    print("Signed out. Folder connections will close on the next poll.")


def preferences(machine, user):
    path = CONFIG / "folders.json"
    if not machine.get("token"):
        return dict(mounts={}, publications={})
    scope = client.folder_scope(machine, user)
    if path.exists():
        data = json.loads(path.read_text())
        if data.get("scope") == scope:
            return data
    return dict(scope=scope, mounts={}, publications={})


def remember_mounts(prefs, profile, names, machine):
    for name in names:
        matches = [
            x
            for x in profile["locations"]
            if x.get("share")
            and x["name"] == name
            and (not x.get("machine") or x["machine"] != machine.get("machine"))
        ]
        if len(matches) != 1:
            raise ValueError("Choose one available folder by its exact name: " + name)
        prefs["mounts"][matches[0]["share"]] = name


def publication(machine, profile, path, desktop, lasting):
    """A local folder to share, once the person here agreed. None if they did not."""
    if desktop and not profile.get("desktop_mounts"):
        raise ValueError("Desktop mounts are disabled.")
    if not profile.get("can_publish"):
        raise ValueError("Folder sharing is disabled.")
    directory = client.local_folder(path)
    print("Folder users can edit or delete files in", path)
    if desktop:
        print("Everyone on the shared desktop can edit these files too.")
    if lasting:
        print("Sharing will resume after restarts until you unpublish or sign out.")
    if input("Type yes to share this folder: ").strip().lower() != "yes":
        return None
    opt = dict(
        machine=machine["machine"],
        server=machine["server"],
        user=profile["me"]["name"],
        desktop=desktop,
        directory=directory,
        id=secrets.token_hex(16),
    )
    return dict(root=str(path), publication=opt)


def folder_command(machine, args):
    action = args.action
    if action == "logout":
        return signout(machine)
    record = credentials(machine)
    if action in ("login", "folders"):
        if (
            action == "folders"
            and record
            and (not args.user or record["user"] == args.user.lower())
        ):
            portal = client.Portal(machine["server"], machine.get("certificate"))
            profile = portal.restore(CONFIG, record)
        else:
            portal, profile = login(
                machine["server"], machine.get("certificate"), args.user
            )
        try:
            if action == "login":
                if args.mount:
                    install_tools(mount=True)
                elif client.folder_control(machine) and client.requirements(
                    headless=True
                ):
                    print(
                        "For dashboard mounts, run allmachine tools --mount on this server."
                    )
                prefs = preferences(machine, profile["me"]["name"])
                remember_mounts(prefs, profile, args.mount, machine)
                if not portal.remember(CONFIG, profile, "cli", machine):
                    raise ValueError(
                        "Persistent client sign-in is disabled in the dashboard."
                    )
                client.private_json(CONFIG / "folders.json", prefs)
                print(
                    "Saved the sign-in for",
                    profile["me"]["name"],
                    "· No password stored. A running client will reconnect automatically.",
                )
                if (
                    UNIT.is_file()
                    and not UNIT.is_symlink()
                    and UNIT.read_text() == OLD_SERVICE
                ):
                    setup_unit()
                    print(
                        "Updated the user service for SSHFS. Run allmachine service restart when idle to enable mounts."
                    )
            for loc in profile["locations"]:
                if loc.get("share") and not client.own_share(loc, machine):
                    print(
                        loc["name"],
                        "·",
                        loc["kind"],
                        "·",
                        "online" if loc["available"] else "offline",
                    )
        finally:
            if not portal.saved:
                portal.logout()
        return
    if not record:
        raise ValueError("Run allmachine login first.")
    user = record["user"]
    if action in ("unmount", "unpublish"):
        prefs = preferences(machine, user)
        if action == "unmount":
            prefs["mounts"] = {
                k: v for k, v in prefs["mounts"].items() if v != args.name
            }
        else:
            prefs["publications"].pop(
                str(Path(args.path).expanduser().absolute()), None
            )
        client.private_json(CONFIG / "folders.json", prefs)
        print("Saved. The client will apply this change on the next poll.")
        return
    if action == "approve-root":
        path = args.path.expanduser().absolute()
        client.local_folder(path)
        print(
            "Dashboard admins can share existing subfolders under",
            path,
            "when Remote configuration is on. Folder users can edit and delete files.",
        )
        if args.desktop:
            print("Admins may also grant everyone on the shared desktop edit access.")
        if input("Type yes to approve: ").strip().lower() != "yes":
            return
        install_tools(publish=True)
        client.change_parent(CONFIG, machine, user, path=path, desktop=args.desktop)
    if action == "remove-root":
        client.change_parent(CONFIG, machine, user, remove=args.id)
    for key, item in client.approved_roots(CONFIG, machine, user).items():
        print(key, item["path"], "· Shared desktop allowed" if item["desktop"] else "")
    if not client.folder_control(machine):
        print(
            "Remote configuration is off. Enable it in allmachine config-menu to use these approvals."
        )


class Folders:
    def __init__(self, machine, args):
        self.machine = machine
        self.args = args
        self.tunnels = {}
        self.publishers = {}
        self.status = {}
        self.portal = None
        self.links = client.MountLinks(CONFIG, HOME)
        self.once = None

    def start(self):
        args = self.args
        self.links.remove()
        if not (args.mount or args.publish or args.publish_desktop):
            return
        install_tools(
            mount=bool(args.mount), publish=bool(args.publish or args.publish_desktop)
        )
        record = credentials(self.machine)
        if (
            record
            and not args.once
            and (not args.user or record["user"] == args.user.lower())
        ):
            self.restore(record)
        else:
            self.portal, self.profile = login(
                self.machine["server"], self.machine.get("certificate"), args.user
            )
        self.user = self.profile["me"]["name"]
        prefs = (
            preferences(self.machine, self.user)
            if not args.once
            else dict(mounts={}, publications={})
        )
        remember_mounts(prefs, self.profile, args.mount, self.machine)
        if not self.portal.saved and self.machine.get("token") and not args.once:
            self.portal.remember(CONFIG, self.profile, "cli", self.machine)
        for value in args.publish + args.publish_desktop:
            path = Path(value).expanduser().absolute()
            item = publication(
                self.machine, self.profile, path, value in args.publish_desktop, bool(self.portal.saved)
            )
            if item:
                prefs["publications"][str(path)] = item
        if self.portal.saved:
            client.private_json(CONFIG / "folders.json", prefs)
        else:
            self.once = prefs
        self.refresh()

    def restore(self, record):
        portal = client.Portal(self.machine["server"], self.machine.get("certificate"))
        self.profile = portal.restore(CONFIG, record)
        self.user = self.profile["me"]["name"]
        self.portal = portal

    def publish(self, item):
        pub = client.FolderPublisher(item, self.machine)
        self.publishers[item["root"]] = pub
        portal, profile = self.portal, self.profile
        pub.message = ""

        def notify(message):
            pub.message = str(message)
            print(message, flush=True)

        def share():
            try:
                pub.serve(portal, profile, self.args.route, notify)
            except Exception as exc:
                notify(exc)
            finally:
                pub.stopped.set()

        threading.Thread(target=share, daemon=True).start()

    def refresh(self):
        if self.args.once and self.once is None:
            return
        if self.once is None:
            record = credentials(self.machine)
            if self.portal and self.portal.saved != record:
                self.close()
            if not record:
                return
            if not self.portal:
                self.restore(record)
        if not self.portal:
            return
        self.profile = self.portal.call("client-info")
        prefs = self.once or preferences(self.machine, self.user)
        mounts, pubs, status = {}, {}, {}
        if not self.args.once:
            try:
                mounts, pubs, status = client.folder_plan(
                    CONFIG, self.machine, self.portal, self.profile, self.status
                )
            except PermissionError:
                raise
            except (OSError, ValueError) as exc:
                print("Folder management:", exc, flush=True)
        self.status = status
        available = {
            x.get("share")
            for x in self.profile["locations"]
            if x.get("available") and not client.own_share(x, self.machine)
        }
        locations = {k: v for k, v in prefs["mounts"].items() if k in available}
        publishing = (
            dict(prefs["publications"]) if self.profile.get("can_publish") else {}
        )
        for key, item in mounts.items():
            if item["share"] in locations:
                status[key] = "Already local"
            elif client.requirements(headless=True):
                status[key] = "Install tools"
            else:
                locations[item["share"]] = item["name"]
        for key, item in pubs.items():
            if item["root"] in publishing:
                status[key] = "Already local"
            else:
                publishing[item["root"]] = item
        for path, pub in list(self.publishers.items()):
            if pub.item != publishing.get(path) or pub.stopped.is_set():
                self.publishers.pop(path).stop()
        for identity, tunnel in list(self.tunnels.items()):
            if identity not in locations or not tunnel.alive():
                self.tunnels.pop(identity)
                self.links.remove(str(tunnel.target))
                tunnel.stop()
                tunnel.cleanup()
        for path, item in publishing.items():
            if path not in self.publishers:
                self.publish(item)
        for identity, name in locations.items():
            if identity in self.tunnels:
                continue
            try:
                tunnel = client.Share(self.portal.url, identity, self.user)
                place = tunnel.start(self.portal, self.profile, self.args.route)
                self.tunnels[identity] = tunnel
                print("Mounted", self.links.add(name, place), flush=True)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                print("Could not connect", name, exc, flush=True)
        for key, item in mounts.items():
            if item["share"] in self.tunnels and status[key] == "Unavailable":
                status[key] = "Connected"
        for key, item in pubs.items():
            pub = self.publishers.get(item["root"])
            if pub and pub.item == item:
                status[key] = (
                    "Shared"
                    if pub.message == "Shared through Allmachine"
                    else "Starting"
                )

    def close(self):
        for pub in self.publishers.values():
            pub.stop()
        self.publishers.clear()
        for t in self.tunnels.values():
            t.stop()
            t.cleanup()
        self.tunnels.clear()
        if self.portal:
            self.links.remove()
            if not self.portal.saved:
                with contextlib.suppress(Exception):
                    self.portal.logout()
        self.portal = None
        self.status = {}
        self.once = None

    def available(self):
        return list(self.tunnels)

    def mount(self, identity):
        if identity not in self.tunnels:
            raise ValueError("No matching connected folder.")
        return self.tunnels[identity].place()


class Runtime:
    def __init__(self, machine, args):
        self.machine = machine
        self.args = args
        self.folders = Folders(machine, args)
        self.stop = threading.Event()
        self.worker_thread = None
        self.term_thread = None
        self.work_options = None
        self.scratch = None
        self.give_up = None
        self.terminal_status = "Off"
        self.worker_status = "Off"
        self.tunnels_status = "Off"
        self.reexec = False
        self.terminal_sudo = False
        self.update_feedback = None

    def stop_worker(self):
        if self.worker_thread:
            self.worker_stop.set()
            self.worker_thread.join()
            self.worker_thread = None
            self.worker_status = "Off"

    def stop_terminal(self):
        if self.term_thread:
            self.term.stop()
            self.term_thread.join()
            self.term_thread = None
            self.terminal_status = "Off"

    def notify(self, service, message):
        attr = service + "_status"
        if getattr(self, attr) != message:
            setattr(self, attr, message)
            print(service.capitalize(), message, flush=True)

    def apply(self):
        # Presence is always on while the service runs; only commands are optional.
        settings = dict(options(self.machine), worker=True)
        work = (
            settings["worker"],
            settings["commands"],
            settings["metrics"],
            settings["timeout"],
        )
        allow_sudo = self.machine.get("terminal_sudo") is True
        if self.term_thread and self.terminal_sudo != allow_sudo:
            self.stop_terminal()
        if not settings["terminal"]:
            self.stop_terminal()
        elif not self.term_thread or not self.term_thread.is_alive():
            if client.terminal_requirements():
                raise ValueError(
                    "Install terminal dependencies with allmachine tools --terminal."
                )
            self.term = client.TerminalShare()

            def terminal():
                try:
                    self.term.serve(
                        self.machine,
                        self.machine.get("certificate"),
                        lambda msg: self.notify("terminal", msg),
                    )
                except Exception as exc:
                    self.notify("terminal", str(exc))

            self.terminal_sudo = allow_sudo
            self.term_thread = threading.Thread(
                target=terminal if allow_sudo else restricted,
                args=() if allow_sudo else (terminal,),
                daemon=True,
            )
            self.term_thread.start()
        if work == self.work_options and (
            not settings["worker"]
            or self.worker_thread
            and self.worker_thread.is_alive()
        ):
            return
        self.stop_worker()
        self.work_options = work
        if not settings["worker"] or self.stop.is_set():
            return
        cfg = dict(
            machine=self.machine["machine"],
            token=self.machine["token"],
            url=self.machine["server"],
            certificate=self.machine.get("certificate"),
            agent_work=settings["commands"],
            metrics=settings["metrics"],
            timeout=settings["timeout"],
            available_shares=self.folders.available,
            mount_share=self.folders.mount,
            scratch=self.scratch,
            give_up=self.give_up,
        )
        self.worker_stop = threading.Event()
        self.worker_thread = threading.Thread(
            target=restricted,
            args=(
                client.start_worker,
                cfg,
                self.worker_stop,
                lambda msg: self.notify("worker", msg),
            ),
        )
        self.worker_thread.start()

    def poll(self):
        saved = key()
        if saved["token"] != self.machine["token"]:
            self.stop.set()
            return
        self.machine = saved
        old = self.machine["managed"]
        grants = old["grants"]
        if not (
            grants["remote_config"]
            or grants["remote_updates"]
            or old.get("report_once")
        ):
            return
        new = client.device_poll(self.machine, feedback=self.update_feedback)
        restart_folders = new.pop("restart_folders", False)
        if key() != saved:
            return
        if new["settings"]["autostart"] != old["settings"]["autostart"]:
            autostart(new["settings"]["autostart"])
        new.pop("report_once", None)
        if new["checked"] != old["checked"]:
            request = new["checked"]
            reason = None
            if new["applied"] != old["applied"]:
                reason = "settings"
            elif self.terminal_status.startswith("Terminal in use"):
                reason = "terminal"
            elif self.worker_status.startswith("Running"):
                reason = "job"
            elif self.folders.once is not None:
                reason = "temporary"
            elif (
                self.folders.tunnels or self.folders.publishers
            ) and not restart_folders:
                reason = "folders"
            try:
                # A no-op needs no restart, even if a terminal is open.
                if reason and upgrade(self.machine, check=True):
                    self.update_feedback = (request, reason)
                    new["checked"] = old["checked"]
                else:
                    self.update_feedback = None
                    self.reexec = not reason and upgrade(self.machine)
                    if self.reexec:
                        self.stop.set()
            except (
                OSError,
                ValueError,
                KeyError,
                subprocess.SubprocessError,
                BadZipFile,
            ) as exc:
                self.update_feedback = (request, "failed")
                raise ValueError("Client update failed. " + str(exc)) from exc
        else:
            self.update_feedback = None
        if new != old:
            self.machine["managed"] = new
            client.private_json(KEY, self.machine)

    def run(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: self.stop.set())
        self.folders.start()
        self.apply()
        self.apply_tunnels()
        next_poll = 0
        while not self.stop.wait(1):
            if time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 12
                try:
                    self.poll()
                except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                    print("Device management:", exc, flush=True)
                try:
                    self.folders.machine = self.machine
                    self.folders.refresh()
                except PermissionError:
                    print("Session expired. Closing shared folders.", flush=True)
                    self.folders.close()
                except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                    print("Folder sync:", exc, flush=True)
            else:
                self.machine = key()
            self.apply()
            self.apply_tunnels()
            client.private_json(
                CONFIG / "state.json",
                dict(
                    version=updates.installed(),
                    worker=self.worker_status,
                    terminal=self.terminal_status,
                    time=int(time.time()),
                ),
            )
        print("Stopping. Waiting for any active command to finish.", flush=True)

    def apply_tunnels(self):
        """Port tunnels follow the local settings, picked up while running."""
        wanted = client.tunnel_settings(CONFIG)
        share = getattr(self, "port_share", None)
        needed = wanted["enabled"] or client.folder_control(self.machine)
        if share and (
            not needed or share.stop_event.is_set() or not share.follow(self.machine)
        ):
            share.stop()
            share = self.port_share = None
            (CONFIG / "tunnel-state.json").unlink(missing_ok=True)
        if share:
            if share.settings != wanted:
                share.update(wanted)
            return
        if not needed:
            return
        machine = dict(self.machine)

        def status(catalog, uses):
            client.private_json(CONFIG / "tunnel-state.json", dict(catalog=catalog, uses=uses))

        share = self.port_share = client.TunnelShare(wanted, CONFIG, None, status)
        share.follow(machine)

        def serve():
            try:
                share.serve(
                    machine,
                    machine.get("certificate"),
                    lambda msg: self.notify("tunnels", msg),
                )
            except Exception as exc:
                self.notify("tunnels", str(exc))
            share.stop()

        threading.Thread(target=serve, daemon=True).start()

    def close(self):
        if getattr(self, "port_share", None):
            self.port_share.stop()
        self.stop_terminal()
        self.stop_worker()
        self.folders.close()
        (CONFIG / "state.json").unlink(missing_ok=True)


class NoFolders:
    """A temporary machine connects and shares no folders."""

    once = None
    tunnels = {}
    publishers = {}

    def available(self):
        return []

    def mount(self, identity):
        raise ValueError("No matching connected folder.")


def duration(seconds):
    seconds = max(0, int(seconds))
    hours, minutes = seconds // 3600, seconds % 3600 // 60
    if hours >= 48:
        return f"{hours // 24} days"
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    return f"{max(1, minutes)} min"


GRACE = 8  # seconds a command has to end when the time of a temporary machine is over
LAST = 20  # seconds more for an end in order


def adopt():
    """Have programs that lose their parent become children of this one, on Linux."""
    if sys.platform == "linux":
        try:
            ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
        except (OSError, AttributeError):
            pass


def collect():
    """Let go of adopted programs that have ended, or they would pile up.

    One that this client started itself is left alone, since somebody waits
    for its result: a command, or a helper in the client's own group.
    """
    for path in Path("/proc").glob("[0-9]*/stat") if sys.platform == "linux" else ():
        try:
            state, parent, group = path.read_text().rpartition(")")[2].split()[:3]
            pid = int(path.parent.name)
            if state == "Z" and int(parent) == os.getpid() and int(group) != os.getpgrp() and pid not in worker.STARTED:
                os.waitpid(pid, os.WNOHANG)
        except (OSError, ValueError):
            continue


def descendants():
    """Programs started by this one and by those, still running. Windows ends them itself."""
    parents = {}
    for path in Path("/proc").glob("[0-9]*/stat") if sys.platform == "linux" else ():
        try:
            state, parent = path.read_text().rpartition(")")[2].split()[:2]
        except (OSError, ValueError):
            continue
        if state != "Z":
            parents[int(path.parent.name)] = int(parent)
    found, look = [], [os.getpid()]
    while look:
        one = look.pop()
        for pid, parent in parents.items():
            if parent == one and pid not in found:
                found.append(pid)
                look.append(pid)
    return found


class TemporaryRuntime(Runtime):
    """A machine that is registered only while this process runs.

    Nothing is installed and nothing is saved in the home folder: the key
    stays in memory and tools go to the folder the command was started in.
    """

    def __init__(self, machine, expires):
        self.machine = machine
        self.expires = expires
        # Files that come with a command stay in the folder that is thrown away.
        self.scratch = str(Path.cwd())
        # Set when its time is over: a running command does not outlast it.
        self.give_up = threading.Event()
        self.over = threading.Event()  # everything has ended in order
        self.leaving = False
        self.folders = NoFolders()
        self.stop = threading.Event()
        self.worker_thread = None
        self.term_thread = None
        self.screen_thread = None
        self.screen = None
        self.work_options = None
        self.terminal_status = "Off"
        self.worker_status = "Off"
        self.desktop_status = "Off"
        self.terminal_sudo = False
        self.ended = "Ended here."

    def apply(self):
        super().apply()
        wanted = options(self.machine)["desktop"] and not self.stop.is_set()
        if not wanted or (self.screen_thread and self.screen_thread.is_alive()):
            return
        screen = self.screen = client.ScreenShare()

        def share():
            try:
                screen.serve(
                    self.machine, None, lambda msg: self.notify("desktop", msg)
                )
            except Exception as exc:
                self.notify("desktop", str(exc))
                # A desktop that cannot be shared stays off for this run.
                self.machine["managed"]["settings"]["desktop"] = False

        self.screen_thread = threading.Thread(target=share, daemon=True)
        self.screen_thread.start()

    def look(self):
        """poll, of which nothing is expected: what the server says can be anything."""
        try:
            self.poll()
        except Exception as exc:
            print("Server:", exc or type(exc).__name__, flush=True)

    def poll(self):
        if time.time() >= self.expires:
            self.ended = "The time set for this session is over."
            self.give_up.set()
            self.stop.set()
            return
        try:
            reply = client.Portal(self.machine["server"]).call(
                "device-temporary",
                dict(machine=self.machine["machine"], key=self.machine["token"]),
            )
            self.expires = min(self.expires, int(reply["expires"]))
        except PermissionError:
            self.ended = "The session was ended from the dashboard."
            self.give_up.set()
            self.stop.set()

    def run(self):
        def leave(*_):
            if self.stop.is_set():
                # Asked twice: do not wait for a running command, but end it.
                if self.give_up.is_set() and self.leaving:
                    return
                self.leaving = True
                self.give_up.set()
                try:
                    if self.worker_thread:
                        self.worker_stop.set()
                        self.worker_thread.join(8)
                    self.end_rest()
                    self.goodbye()
                finally:
                    os._exit(130)
            self.stop.set()

        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), leave)
        adopt()
        self.apply()
        next_poll = time.monotonic() + 12
        while not self.stop.wait(1):
            if time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 12
                collect()
                self.look()
            if not self.stop.is_set():
                self.apply()

    def close(self):
        self.stop.set()
        if self.screen:
            self.screen.stop()
        if self.screen_thread:
            self.screen_thread.join(8)
        self.stop_terminal()
        threading.Thread(target=self.ask_on, daemon=True).start()
        self.stop_worker()
        self.end_rest()
        self.goodbye()
        if not any(thread.name == worker.JOB and thread.is_alive() for thread in threading.enumerate()):
            self.over.set()

    def ask_on(self):
        """While the last command runs, the session can still be ended from the dashboard."""
        while not self.give_up.wait(12):
            self.look()

    def guard(self):
        """Hold the end of the time, whatever else goes wrong.

        It asks nobody and waits for no step of the rest: a server that answers
        badly or never, or a step of the ending that fails, must not leave a
        command running on this computer.
        """
        while not self.give_up.wait(0.5):
            if self.over.is_set():
                return
            if time.time() >= self.expires:
                self.ended = "The time set for this session is over."
                self.give_up.set()
        self.stop.set()
        # Commands are asked to end and then forced to. What left a command's
        # group and still holds its output would be waited for without this.
        for seconds in (GRACE, LAST):
            if self.over.wait(seconds):
                return
            self.end_rest()
        # Something is out of reach, such as a program that detached itself on
        # Windows. There it ends with this process.
        os._exit(0)

    @staticmethod
    def end_rest():
        """End every program that was started here and is still there."""
        for _ in range(20):
            left = descendants()
            for pid in left:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            if not left:
                return
            time.sleep(0.1)

    def goodbye(self):
        try:
            # Tell the server now, so the machine does not linger as offline.
            client.Portal(self.machine["server"]).call(
                "device-temporary",
                dict(
                    op="end",
                    machine=self.machine["machine"],
                    key=self.machine["token"],
                ),
            )
        except Exception:  # Whatever the server answers, this was the last word.
            pass


def temporary_tools(use, server):
    """Get what the chosen services need into the session's own folder.

    Nothing here asks for administrator rights or changes the system. A
    service whose tools cannot be had this way is left out, with the reason.
    """
    left_out = {}
    if WINDOWS:
        # The command brought a Python that has everything, into the same folder.
        if use["terminal"] and client.terminal_requirements():
            left_out["terminal"] = "Its packages could not be fetched."
        if use["desktop"] and client.screen_requirements():
            left_out["desktop"] = "Its packages could not be fetched."
        return left_out
    need = set()
    if use["terminal"]:
        need.update(client.terminal_requirements())
    if use["desktop"] and not client.websocket_client():
        need.add("websockets")
    if need:
        print("Fetching " + " and ".join(sorted(need)) + " into this session’s folder.", flush=True)
        try:
            import venv

            venv.create(client.tools_dir(), with_pip=True)
            subprocess.run(
                [
                    str(client.tools_dir() / "bin/python"),
                    "-m",
                    "pip",
                    "install",
                    "--quiet",
                    "--no-cache-dir",
                    "--disable-pip-version-check",
                    "websockets==15.0.1",
                    *(["terminado==0.19.0"] if "terminado" in need else []),
                ],
                check=True,
                timeout=240,
            )
            importlib.invalidate_caches()
        except (ImportError, OSError, subprocess.SubprocessError):
            pass
    if use["terminal"] and client.terminal_requirements():
        left_out["terminal"] = (
            "Python’s venv and pip are needed to fetch it without installing anything."
        )
    if use["desktop"]:
        try:
            missing = client.screen_requirements()
            if "cosmic_vnc" in missing:
                client.install_cosmic_vnc(server)
            elif "ubuntu_wayland_vnc" in missing:
                client.install_ubuntu_vnc()
            missing = client.screen_requirements()
            if missing:
                raise ValueError(
                    "This computer has no TigerVNC screen server ("
                    + ("w0vncserver for Wayland" if client.wayland() else "x0vncserver for X11")
                    + ") and one cannot be fetched for it without installing."
                    if set(missing) - {"websockets"}
                    else "Python’s venv and pip are needed to fetch it without installing anything."
                )
        except (OSError, ValueError, KeyError, subprocess.SubprocessError, BadZipFile) as exc:
            left_out["desktop"] = str(exc)
    return left_out


@contextlib.contextmanager
def windows_session(goodbye):
    """What a temporary session needs of Windows, for as long as it runs.

    Closing the window ends this process within seconds and without a signal,
    so goodbye is called from there. All that was started here ends with it.
    And a click into the window must not hold it up, as it otherwise does.
    """
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]  # fmt: skip
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    job = kernel.CreateJobObjectW(None, None)
    # Extended limits, 144 bytes, with the flags at 16: end all when the last
    # handle closes. This process holds the only one and never closes it.
    limits = ctypes.create_string_buffer(144)
    limits[16:20] = (0x2000).to_bytes(4, "little")
    if not (
        job
        and kernel.SetInformationJobObject(job, 9, limits, len(limits))
        and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
    ):
        raise OSError(ctypes.get_last_error(), "This session cannot be set up to end cleanly.")

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    def closing(event):
        # The window was closed, or the person signs out or shuts down.
        if event in (2, 5, 6):
            goodbye()
            os._exit(130)
        return False

    window, mode = kernel.GetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF)), wintypes.DWORD()
    known = kernel.GetConsoleMode(window, ctypes.byref(mode))
    if known:
        # 0x40 marks text on a click and stops all output meanwhile.
        kernel.SetConsoleMode(window, mode.value & ~0x40 | 0x80)
    kernel.SetConsoleCtrlHandler(closing, True)
    try:
        yield
    finally:
        kernel.SetConsoleCtrlHandler(closing, False)
        if known:
            kernel.SetConsoleMode(window, mode.value)


def administrator():
    """Whether this process can change the whole system."""
    if WINDOWS:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.getuid() == 0


def temporary(profile):
    """Register this computer for a while, from a folder that is removed after."""
    if administrator():
        raise ValueError(
            "Run this in a PowerShell window without administrator rights."
            if WINDOWS
            else "Run this as the Linux user whose account is to be used, not as root."
        )
    if not profile:
        raise ValueError("Copy a temporary machine command from the dashboard.")
    data = json.loads(Path(profile).read_text())
    Path(profile).unlink()
    server = client.address(data.pop("server"))
    code = data.pop("code")
    if (
        data.get("kind") != "temporary"
        or not label(data.get("id"))
        or not label(data.get("name"))
        or type(data.get("hours")) is not int
    ):
        raise ValueError("Invalid temporary machine command.")
    use = device_settings(data["settings"], "temporary", install=True)
    client.STATE = Path.cwd() / "session"
    client.STATE.mkdir(mode=0o700)
    names = dict(
        commands=f"agent commands (any command as your {client.SYSTEM} user)",
        terminal=f"a remote terminal (a shell as your {client.SYSTEM} user)",
        desktop="remote desktop (seeing and controlling this screen)",
    )
    asked = [names[k] for k in names if use[k]]
    print(flush=True)
    print(f"{server} asks to use this computer as “{data['name']}”", flush=True)
    print(f"for up to {duration(data['hours'] * 3600)}, with:", flush=True)
    for line in asked or ["presence only: it shows as online, nothing else"]:
        print("  - " + line, flush=True)
    print(
        f"Whoever runs that server can then act as your {client.SYSTEM} account on this computer,\n"
        "including files outside any project. Nothing is installed. It ends when you\n"
        "press Ctrl+C or close this window, when the time is up, or when they end it.",
        flush=True,
    )
    try:
        out, answer = client.console()
        with out as tty, answer as reply:
            tty.write("Allow this? Type yes to continue: ")
            tty.flush()
            if reply.readline().strip().lower() != "yes":
                raise ValueError("Not allowed. Nothing was registered.")
    except OSError as exc:
        raise ValueError("Run this in an interactive terminal to allow it.") from exc
    # Registered first: the command's code is only good for a short while.
    result = client.Portal(server).call("device-enroll", dict(code=code, setup=data))
    if result["id"] != data["id"] or result["url"] != server:
        raise ValueError("Unexpected registration response.")
    machine = dict(
        server=server,
        machine=data["id"],
        name=data["name"],
        token=result["key"],
        certificate=None,
        managed=dict(
            kind="temporary",
            grants=use,
            settings={k: use[k] for k in (*DEVICE_SWITCHES, "timeout")},
            applied=0,
            checked=0,
        ),
    )
    runtime = TemporaryRuntime(machine, int(result["expires"]))
    try:
        with windows_session(runtime.goodbye) if WINDOWS else contextlib.nullcontext():
            return temporary_run(runtime, use, names, server)
    except OSError:
        # Before the session could begin: it must not stay registered.
        runtime.goodbye()
        raise


class Quiet:
    """Output that may get lost: with its window closed, a session has no terminal
    any more, and an error about that must not keep it from ending in order."""

    def __init__(self, stream):
        self.stream = stream

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, text):
        try:
            return self.stream.write(text)
        except (OSError, ValueError):
            return len(text)

    def flush(self):
        try:
            self.stream.flush()
        except (OSError, ValueError):
            pass


def temporary_run(runtime, use, names, server):
    with contextlib.redirect_stdout(Quiet(sys.stdout)), contextlib.redirect_stderr(Quiet(sys.stderr)):
        return temporary_session(runtime, use, names, server)


def temporary_session(runtime, use, names, server):
    threading.Thread(target=runtime.guard, daemon=True).start()
    machine = runtime.machine
    try:
        for service, reason in temporary_tools(use, server).items():
            use[service] = machine["managed"]["settings"][service] = False
            print(f"Left out: {names[service].split(' (')[0]}. {reason}", flush=True)
        print(
            f"Connected as “{machine['name']}”. Ends in "
            f"{duration(runtime.expires - time.time())} or when you press Ctrl+C.",
            flush=True,
        )
        runtime.run()
    finally:
        print("Ending. Waiting for any running command to finish.", flush=True)
        runtime.close()
    print(runtime.ended + " This computer is no longer registered.", flush=True)
    return 0


def run(machine, args):
    if os.getuid() == 0:
        raise ValueError("Run as a non-root Linux user.")
    with (CONFIG / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(
                "This client is already running. Use allmachine status."
            ) from exc
        if os.environ.get("INVOCATION_ID") and options(machine)["autostart"]:
            # An installation from before this was automatic repairs itself here.
            keep_after_logout()
        client.forget_chat(CONFIG)
        runtime = Runtime(machine, args)
        try:
            runtime.run()
        finally:
            runtime.close()
    if runtime.reexec:
        # Do not resolve a remembered mount again by name after a remote update.
        os.execv(str(BIN), [str(BIN), "run", "--route", args.route])


class Local:
    """This headless client as the menu in console_menu.py sees it."""

    graphical = False
    version = updates.label()

    def command(self, *argv):
        return dispatch(parser().parse_args(argv))

    @property
    def registered(self):
        return KEY.exists()

    def heading(self):
        machine = key() if self.registered else {}
        return machine.get("name") or machine.get("machine") or "Not registered", machine.get("server") or self.server()

    def identity(self):
        return key()["machine"]

    def server(self):
        with contextlib.suppress(ValueError, OSError):
            return origin()
        return ""

    def host(self):
        return socket.gethostname()

    def suggested(self):
        return parser().parse_args(["register"]).id

    def values(self):
        return current(key())

    def apply(self, changes):
        configure(key(), changes)

    # Port tunnels: the running client looks at the file every second.

    def tunnels(self):
        try:
            state = json.loads((CONFIG / "tunnel-state.json").read_text())
        except (OSError, ValueError):
            state = dict(catalog=[], uses=[])
        return dict(settings=client.tunnel_settings(CONFIG), catalog=state["catalog"], uses=state["uses"])

    def save_tunnels(self, settings):
        return client.save_tunnel_settings(CONFIG, settings)

    # Folders.

    def user(self):
        return (credentials(key()) or {}).get("user") if self.registered else None

    def profile(self):
        machine = key()
        record = credentials(machine)
        if not record:
            raise ValueError("Sign in first.")
        portal = client.Portal(machine["server"], machine.get("certificate"))
        return machine, portal.restore(CONFIG, record)

    def folders(self):
        if not self.user():
            return dict(user=None)
        machine, profile = self.profile()
        user = profile["me"]["name"]
        prefs = preferences(machine, user)
        return dict(
            user=user,
            place=str(HOME / client.DEFAULT_LINK_FOLDER),
            offered=[
                (x["name"], x["share"] in prefs["mounts"], "" if x.get("available") else "offline")
                for x in profile["locations"]
                if x.get("share") and not client.own_share(x, machine)
            ],
            shared=[(root, item["publication"]["desktop"]) for root, item in prefs["publications"].items()],
            parents=client.approved_roots(CONFIG, machine, user),
        )

    def connect(self, name, on):
        if not on:
            return self.command("unmount", name)
        install_tools(mount=True)
        machine, profile = self.profile()
        prefs = preferences(machine, profile["me"]["name"])
        remember_mounts(prefs, profile, [name], machine)
        client.private_json(CONFIG / "folders.json", prefs)
        print("Saved. A running client connects it in a few seconds.")

    def share(self, path, desktop):
        path = Path(path).expanduser().absolute()
        machine, profile = self.profile()
        item = publication(machine, profile, path, desktop, True)
        if item:
            install_tools(publish=True)
            prefs = preferences(machine, profile["me"]["name"])
            prefs["publications"][str(path)] = item
            client.private_json(CONFIG / "folders.json", prefs)
            print("Saved. A running client shares it in a few seconds.")

    def unshare(self, path):
        self.quietly("unpublish", path)

    def approve(self, path, desktop):
        self.command("approve-root", path, *(["--desktop"] if desktop else []))

    def withdraw(self, identity):
        self.quietly("remove-root", identity)

    def quietly(self, *argv):
        with contextlib.redirect_stdout(None):
            self.command(*argv)

    # The account and the registration.

    def sign_in(self):
        self.command("login")

    def sign_out(self):
        self.command("logout")

    def register(self, server, identity, name, certificate):
        self.command(
            "register", "--server=" + server, "--id=" + identity, "--name=" + name,
            *(["--certificate=" + certificate] if certificate else []),
        )  # fmt: skip

    def bring(self, path):
        self.command("import", str(Path(path).expanduser()))

    def forget(self):
        self.command("forget")

    # The client itself.

    def tools(self):
        return [
            ("mount", "Connect folders", client.requirements(headless=True), "SSHFS and FUSE, to connect shared folders."),
            ("publish", "Share folders", client.publishing_tools(), "What serves a folder of this computer to others."),
            ("terminal", "Remote terminal", client.terminal_requirements(), "What runs the shell in the browser."),
        ]

    def install_tool(self, name):
        install_tools(**{name: True})
        print("Ready.")

    def update(self, check):
        from .console_menu import QUIT

        if upgrade(key() if self.registered else dict(server=origin()), check):
            print("Restart the client to use the update. This menu closes now, as its own files were replaced.")
            return QUIT

    def running(self):
        try:
            return time.time() - json.loads((CONFIG / "state.json").read_text())["time"] < 45
        except (OSError, ValueError, KeyError):
            return False

    def lifecycles(self):
        if not UNIT.is_file():
            return [("install", "Install the service", "Runs the client in the background for this Linux user.")]
        return [
            ("start", "Start", "Starts the user service."),
            ("restart", "Restart", "Ends folders, terminals and running commands first."),
            ("stop", "Stop", "Ends folders, terminals and running commands."),
            ("remove", "Remove the service", "Stops it and removes it from this Linux user. The registration stays."),
        ]

    def lifecycle(self, action):
        failed = self.command("service", action)
        if not failed and action in ("start", "restart", "stop"):
            print(dict(start="Started.", restart="Restarted.", stop="Stopped.")[action])

    def report(self):
        self.command("status")


def parser(*, graphical=False):
    top = argparse.ArgumentParser(
        prog="allmachine",
        description="Allmachine graphical client controls"
        if graphical
        else "Allmachine headless Linux client",
    )
    top.add_argument("--version", action="version", version=updates.label())
    sub = top.add_subparsers(dest="action", required=True)
    if not graphical:
        p = sub.add_parser("install", help="Install for this Linux user")
        p.add_argument("--profile", type=Path, help=argparse.SUPPRESS)
        p.add_argument("--approved", action="store_true", help=argparse.SUPPRESS)
        p = sub.add_parser(
            "temporary",
            help="Register for a while with a command copied from the dashboard",
        )
        p.add_argument("--profile", type=Path, help=argparse.SUPPRESS)
    p = sub.add_parser("register", help="Register with an admin account")
    p.add_argument("--server")
    p.add_argument(
        "--id",
        default=re.sub("[^a-z0-9_-]", "-", socket.gethostname().lower())[:48].strip(
            "-_"
        )
        or "server",
    )
    p.add_argument("--name", default=socket.gethostname())
    p.add_argument("--user")
    p.add_argument("--certificate", type=Path)
    p = sub.add_parser("import", help="Import a private dashboard machine file")
    p.add_argument("file", type=Path)
    p.add_argument("--certificate", type=Path)
    sub.add_parser("config-menu", help="Change every setting of this client with the arrow keys")
    p = sub.add_parser(
        "set", help="Change one local setting without the menu, for example: set commands on"
    )
    p.add_argument(
        "setting",
        choices=[
            *(["folders"] if graphical else []),
            "commands",
            "timeout",
            "terminal",
            "desktop" if graphical else "terminal_sudo",
            "tunnels",
            "metrics",
            "autostart",
            "remote_config",
            "remote_updates",
        ],
    )
    p.add_argument("value", help="on or off, or seconds for timeout")
    if graphical:
        sub.add_parser(
            "cancel", help="Dismiss a question or pending action in the client"
        )
    if not graphical:
        sub.add_parser(
            "terminal-sudo",
            help="Choose normal Linux sudo policy in this machine’s terminal only",
        ).add_argument("operation", choices=("enable", "disable", "status"))
        sub.add_parser(
            "forget", help="Forget this registration locally after stopping the service"
        )
    sub.add_parser("status", help="Show local configuration and service status")
    sub.add_parser("dashboard", help="Show dashboard and desktop addresses")
    p = sub.add_parser("tools", help="Install optional dependencies for this account")
    for option in ("terminal", "mount", "publish"):
        p.add_argument("--" + option, action="store_true")
    if graphical:
        p.add_argument(
            "--desktop", action="store_true", help="Set up graphical desktop sharing"
        )
        sub.add_parser(
            "admin-windows",
            help="Windows only: let viewers you allow use windows with administrator rights",
        ).add_argument("operation", choices=("status", "allow", "remove"))
    p = sub.add_parser(
        "service",
        help="Manage the GUI process" if graphical else "Manage your systemd user unit",
    )
    p.add_argument(
        "operation",
        choices=["start", "stop", "restart", "status"]
        + ([] if graphical else ["install", "remove"]),
    )
    p = sub.add_parser(
        "start",
        help="Start the client on this PC’s desktop, also over SSH"
        if graphical
        else "Start the client service",
    )
    if graphical:
        p.add_argument("--hidden", action="store_true", help="Do not open the window")
    for name, text in (
        ("restart", "Restart the client"),
        ("quit", "Stop the client"),
    ):
        p = sub.add_parser(name, help=text)
        if graphical:
            p.add_argument(
                "--force",
                action="store_true",
                help="End a client that is busy or not answering",
            )
            p.add_argument(
                "-y", "--yes", action="store_true", help="Do not ask to confirm"
            )
    p = sub.add_parser(
        "update", help="Update the installed client from the configured server"
    )
    p.add_argument("--check", action="store_true")
    p = sub.add_parser(
        "login",
        help="Save a revocable sign-in for folders and reconnect after restarts",
    )
    p.add_argument("--user")
    p.add_argument("--mount", action="append", default=[], metavar="NAME")
    sub.add_parser("logout", help="Revoke the saved folder sign-in on this machine")
    p = sub.add_parser(
        "tunnels",
        help="Port tunnels: publish ports of this machine, use ports other computers publish",
        description="Without arguments, show the settings, what other computers publish and "
        "the state of the ports used here. A running client picks a change up in a few seconds.",
    )
    p.add_argument("state", nargs="?", choices=("on", "off"))
    p.add_argument(
        "--publish", action="append", default=[], metavar="PORT[:PUBLIC][/udp][=NAME]",
        help="Publish a port of this machine, such as 8080, 8080:18080=web or 53/udp",
    )
    p.add_argument(
        "--unpublish", action="append", default=[], metavar="PUBLIC[/udp]",
        help="Stop publishing the port others see under this number",
    )
    p.add_argument(
        "--use", action="append", default=[], metavar="MACHINE:PUBLIC[:LOCAL][/udp]",
        help="Make a port another computer publishes answer on this machine",
    )
    p.add_argument(
        "--unuse", action="append", default=[], metavar="MACHINE:PUBLIC[/udp]",
        help="Stop using that port",
    )
    sub.add_parser("notes", help="Share notes with the other agents of the server", add_help=False)
    sub.add_parser("agents", help='What the agents of the server are doing; say what you do with allmachine -x "WHAT"', add_help=False)
    sub.add_parser("roots", help="List approved parent directories")
    p = sub.add_parser(
        "approve-root",
        help="Allow admins to share subfolders inside a dedicated local directory",
    )
    p.add_argument("path", type=Path)
    p.add_argument(
        "--desktop", action="store_true", help="Also allow shared desktop access"
    )
    sub.add_parser("remove-root", help="Remove a parent approval").add_argument("id")
    sub.add_parser("unmount", help="Forget a locally remembered mount").add_argument(
        "name"
    )
    sub.add_parser("unpublish", help="Forget a locally shared folder").add_argument(
        "path"
    )
    p = sub.add_parser("folders", help="Sign in and list available folders")
    p.add_argument("--user")
    p = sub.add_parser(
        "run",
        help="Open the GUI or connect folders in the running client"
        if graphical
        else "Run enabled services until Ctrl+C",
    )
    if not graphical:
        p.add_argument("--user", help="Dashboard username for folders")
        p.add_argument(
            "--once",
            action="store_true",
            help="Use a temporary folder sign-in and choices for this run",
        )
        p.add_argument("--route", choices=["auto", "remote", "direct"], default="auto")
    p.add_argument(
        "--mount",
        action="append",
        default=[],
        metavar="NAME",
        help="Mount a dashboard folder under ~/allmachine-mounts",
    )
    p.add_argument(
        "--publish",
        action="append",
        default=[],
        metavar="PATH",
        help="Publish a local folder to authorized users",
    )
    p.add_argument(
        "--publish-desktop",
        action="append",
        default=[],
        metavar="PATH",
        help="Also grant shared desktop access to this local folder",
    )
    return top


def dispatch(args):
    action = args.action
    if action == "install":
        if os.getuid() == 0:
            raise ValueError("Run the installer as an unprivileged user.")
        return install(args.profile, args.approved)
    if action == "temporary":
        return temporary(args.profile)
    if action == "tools":
        return install_tools(
            terminal=args.terminal, mount=args.mount, publish=args.publish
        )
    if action in ("register", "import"):
        if KEY.exists():
            raise ValueError(
                "Already registered. Remove the old local registration before replacing it."
            )
        cert = args.certificate.read_text() if args.certificate else None
        if action == "import":
            record = load(args.file)
            return register(
                record["url"],
                record["machine"],
                record["machine"],
                record["token"],
                cert,
            )
        url = client.address(args.server or origin())
        portal, profile = login(url, cert, args.user)
        try:
            if not profile.get("can_register"):
                raise ValueError("Sign in as a dashboard administrator.")
            result = portal.call(
                "machine", dict(op="create", id=args.id, name=args.name)
            )
            return register(url, args.name, result["id"], result["key"], cert)
        finally:
            portal.logout()
    if action == "config-menu":
        from .console_menu import edit

        return edit(Local())
    machine = key()
    if action == "forget":
        with (CONFIG / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(
                    "Stop the foreground client or use allmachine service stop first."
                ) from exc
            if (
                input("Type the machine ID to forget its local key: ").strip()
                != machine["machine"]
            ):
                print("Canceled.")
                return
            if UNIT.is_file() and UNIT.read_text() in (SERVICE, OLD_SERVICE):
                autostart(False)
            signout(machine)
            KEY.unlink()
            print(
                "Local registration forgotten. Revoke the machine in Home → Machines."
            )
        return
    if action == "terminal-sudo":
        if args.operation == "status":
            print("Enabled" if machine.get("terminal_sudo") is True else "Disabled")
            return
        return set_terminal_sudo(machine, args.operation == "enable")
    if action == "set":
        return configure(machine, setting_change(args.setting, args.value))
    if action == "status":
        report = dict(
            version=updates.installed(),
            machine=machine["machine"],
            server=machine["server"],
            settings=options(machine),
            terminal_sudo=machine.get("terminal_sudo") is True,
            signed_in_as=(credentials(machine) or {}).get("user"),
        )
        path = CONFIG / "state.json"
        if path.exists():
            state = json.loads(path.read_text())
            if time.time() - state["time"] < 45:
                report["running"] = state
        lasting = stays_after_logout()
        if lasting is not None:
            report["stays_running_after_logout"] = lasting
        print(json.dumps(report, indent=2))
        if lasting is False:
            print(LINGER_HINT + getpass.getuser(), file=sys.stderr)
    if action == "dashboard":
        print(machine["server"] + "/", machine["server"] + "/?desktop=1", sep="\n")
    if action == "tunnels":
        return tunnels_command(args, Local())
    if action in (
        "login",
        "logout",
        "folders",
        "approve-root",
        "remove-root",
        "roots",
        "unmount",
        "unpublish",
    ):
        return folder_command(machine, args)
    if action == "update":
        if upgrade(machine, args.check):
            print("Restart the client to use the update.")
    if action == "run":
        return run(machine, args)
    if action in ("start", "restart", "quit"):
        if not UNIT.is_file():
            raise ValueError(
                "No user service is installed. Run allmachine service install, or stop a foreground client with Ctrl+C."
            )
        systemctl("stop" if action == "quit" else action, UNIT.name)
        print(dict(start="Started.", restart="Restarted.", quit="Stopped.")[action])
        if action != "quit":
            linger_note()
        return
    if action == "service":
        op = args.operation
        if op == "install":
            setup_unit()
            autostart(options(machine)["autostart"])
            op = "start"
        if op == "remove":
            if UNIT.is_file() and UNIT.read_text() in (SERVICE, OLD_SERVICE):
                systemctl("disable", "--now", UNIT.name)
                UNIT.unlink()
                systemctl("daemon-reload")
        else:
            code = systemctl(op, UNIT.name, check=False).returncode
            if op in ("start", "restart") and not code:
                linger_note()
            return code


def tunnels_command(args, local):
    def split(text, least, most):
        text, _, name = text.partition("=")
        text, slash, proto = text.partition("/")
        parts = text.split(":")
        if not least <= len(parts) <= most or (slash and proto not in ("tcp", "udp")):
            raise ValueError("See allmachine tunnels --help for how to write this.")
        return parts, proto or "tcp", name

    def number(text):
        if not text.isdigit():
            raise ValueError("Ports are numbers from 1 to 65535.")
        return int(text)

    state = local.tunnels()
    saved = state["settings"]
    changed = bool(args.state or args.publish or args.unpublish or args.use or args.unuse)
    if args.state:
        saved["enabled"] = args.state == "on"
    for text in args.unpublish:
        (public,), proto, _ = split(text, 1, 1)
        saved["publish"] = [
            p for p in saved["publish"] if (p["public"], p["proto"]) != (number(public), proto)
        ]
    for text in args.publish:
        parts, proto, name = split(text, 1, 2)
        port = number(parts[0])
        saved["publish"].append(
            dict(port=port, public=number(parts[1]) if len(parts) > 1 else port, proto=proto, name=name)
        )
    for text in args.unuse:
        (machine, public), proto, _ = split(text, 2, 2)
        saved["use"] = [
            u for u in saved["use"] if (u["machine"], u["public"], u["proto"]) != (machine, number(public), proto)
        ]
    for text in args.use:
        parts, proto, _ = split(text, 2, 3)
        public = number(parts[1])
        saved["use"].append(
            dict(machine=parts[0], public=public, proto=proto, local=number(parts[2]) if len(parts) > 2 else public)
        )
    if changed:
        saved = local.save_tunnels(saved)

    def shown(public, proto):
        return str(public) + ("/udp" if proto == "udp" else "")

    print("Port tunnels:", "on" if saved["enabled"] else "off")
    print("Published from this machine:" + ("" if saved["publish"] else " none"))
    for item in saved["publish"]:
        print(
            f"  port {item['port']} as {shown(item['public'], item['proto'])}"
            + (f" · {item['name']}" if item["name"] else "")
        )
    states = {(u["machine"], u["public"], u["proto"]): u for u in state["uses"]}
    print("Taken on this machine:" + ("" if saved["use"] else " none"))
    for item in saved["use"]:
        known = states.get((item["machine"], item["public"], item["proto"]), {})
        words = (
            "open" if known.get("state") == "open" else known.get("error") or "waiting for the client"
        )
        print(
            f"  {item['machine']}:{shown(item['public'], item['proto'])} on 127.0.0.1:{item['local']} · {words}"
        )
    print("Published by other computers:" + ("" if state["catalog"] else " none known"))
    for item in state["catalog"]:
        print(
            f"  {item['machine']}:{shown(item['public'], item['proto'])}"
            + (f" · {item['name']}" if item["name"] else "")
        )
    if changed:
        print("Saved. A running client picks this up within a few seconds.")
    return None


def main():
    if sys.argv[1:] and sys.argv[1] in client.AGENT_COMMANDS:
        # Its own options, passed on as they are.
        try:
            raise SystemExit(client.agent_command(sys.argv[1:], key() if KEY.exists() else None))
        except (OSError, ValueError) as exc:
            raise SystemExit("Allmachine: " + str(exc)) from None
    args = parser().parse_args()
    try:
        return dispatch(args)
    except (
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        EOFError,
        ImportError,
    ) as exc:
        print("Allmachine:", str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
