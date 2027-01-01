"""Local command line for a graphical installation, sharing the Qt registration."""

import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import client, headless, updates, worker
from .common import device_settings

HOME = Path.home()
BASE = HOME / ".local/share/allmachine"
CONFIG = HOME / ".config/allmachine"
PREFS = CONFIG / "preferences.json"
KEY = CONFIG / "machine.json"


def request(op, **body):
    """The client is the sole writer of the live GUI state."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(45)
        sock.connect(str(CONFIG / "desktop.sock"))
        sock.sendall(json.dumps(dict(op=op, **body)).encode())
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as stream:
            reply = json.load(stream)
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply


def command_path():
    local = BASE / "venv/bin/python"
    return str(local) if local.is_file() else sys.executable


SESSION_KEYS = (
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_DESKTOP",
    "XDG_SESSION_TYPE",
    "DESKTOP_SESSION",
)


def process_environment(pid):
    data = (Path("/proc") / str(pid) / "environ").read_bytes()
    return {
        os.fsdecode(key): os.fsdecode(value)
        for key, value in (
            item.split(b"=", 1) for item in data.split(b"\0") if b"=" in item
        )
    }


def account_environments():
    """Environments of this account's processes, oldest process first."""
    uid = os.getuid()
    for entry in sorted(
        (item for item in Path("/proc").iterdir() if item.name.isdigit()),
        key=lambda item: int(item.name),
    ):
        try:
            if entry.stat().st_uid == uid:
                yield process_environment(entry.name)
        except (OSError, ValueError):
            continue


def session_environment():
    """Environment for a window on this account's logged-in desktop.

    A shell over SSH has no display. Borrow the display settings from the
    earliest process of this account that has them, such as the session
    manager, so the client can open on the PC's own screen.
    """
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        return None
    uid, found = os.getuid(), None
    for env in account_environments():
        runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
        if env.get("WAYLAND_DISPLAY"):
            name = env["WAYLAND_DISPLAY"]
            if (Path(name) if name.startswith("/") else Path(runtime, name)).exists():
                found = env
                break
        elif env.get("DISPLAY") and not found:
            found = env
    if not found:
        raise ValueError(
            "No desktop session was found for this account. Log in on this PC’s screen, then try again."
        )
    session = {k: v for k, v in os.environ.items() if not k.startswith("SSH_")}
    session.update({k: found[k] for k in SESSION_KEYS if k in found})
    session.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    return session


def app_scope():
    """Command prefix that runs the client as the desktop application.

    Desktop portals remember screen-sharing approval per application and
    read the application from the systemd scope name. A client started
    from a shell would otherwise be anonymous and prompt on the PC's screen
    for every remote desktop connection.
    """
    tool = shutil.which("systemd-run")
    if not tool:
        return []
    return [
        tool,
        "--user",
        "--scope",
        "--quiet",
        "--collect",
        "--slice=app.slice",
        f"--unit=app-allmachine-{secrets.token_hex(4)}.scope",
        "--",
    ]


def launch(env=None, wait=20, hidden=False):
    """Start the client and wait until it answers the local CLI."""
    if env is None:
        env = session_environment()
    command = [command_path(), str(BASE / "run.py"), *([client.HIDDEN] if hidden else [])]
    scope = app_scope()
    # Without a reachable systemd user manager, start it directly instead.
    for prefix in [scope, []] if scope else [[]]:
        child = subprocess.Popen(
            prefix + command,
            cwd=HOME,
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                if request("status").get("running"):
                    return
            except (OSError, ValueError):
                pass
            if child.poll() not in (None, 0):
                break
            time.sleep(0.2)
        else:
            raise ValueError(
                "The client did not answer after starting. Check allmachine status."
            )
    raise ValueError(
        "The client could not start. Check that this account is logged in on the PC’s screen."
    )


def launcher_process():
    """The running client's process ID and environment, or None.

    The lock file can outlive its process, so confirm that the ID still
    belongs to this account's client before anything signals it.
    """
    try:
        pid = int((CONFIG / "launcher.lock").read_text().split()[0])
        folder = Path("/proc") / str(pid)
        if folder.stat().st_uid != os.getuid():
            return None
        command = (folder / "cmdline").read_bytes().split(b"\0")
        if os.fsencode(str(BASE / "run.py")) not in command:
            return None
        return pid, process_environment(pid)
    except (OSError, ValueError, IndexError):
        return None


def end_launcher(pid, wait=10):
    """Ask the client to exit, then end it if it does not."""

    def gone():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            # A zombie has exited but waits for its parent to collect it.
            return (Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[
                1
            ].split()[0] == "Z"
        except (OSError, IndexError):
            return True

    for sign in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sign)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if gone():
                return
            time.sleep(0.1)
    raise ValueError("The client did not stop.")


def confirmed(yes=False):
    return yes or (
        input("This disconnects folders, viewers and terminals. Type yes to continue: ")
        .strip()
        .lower()
        == "yes"
    )


def await_launcher(running, wait=30):
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if bool(launcher_process()) == running:
            return True
        time.sleep(0.2)
    return False


def lifecycle(action, force=False, yes=False, hidden=False):
    """Start, restart or quit the graphical client from a shell."""
    restart = action == "restart"
    found = launcher_process()
    if action == "start" or not found:
        if found:
            print("Already running.")
        elif action == "quit":
            print("Not running.")
        else:
            launch(hidden=hidden)
            print("Started.")
        return
    if not confirmed(yes):
        print("Canceled.")
        return
    pid, env = found
    if force:
        end_launcher(pid)
        if restart:
            # Reuse the old process's session so the window opens on its
            # desktop even when this command runs over SSH.
            launch(env)
        print("Restarted." if restart else "Stopped.")
        return
    try:
        request("restart" if restart else "stop")
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"{exc} To end it now, run allmachine {action} --force."
        ) from None
    if restart:
        # The client replaces itself in place once its services have stopped.
        print("Restart requested.")
    elif await_launcher(False):
        print("Stopped.")
    else:
        print(
            "Quit requested. The client is still finishing its work. Use allmachine quit --force to end it now."
        )


def read_status():
    try:
        return request("status")
    except (FileNotFoundError, ConnectionRefusedError):
        # A lock file left by a client that crashed or was killed is not busy.
        if launcher_process():
            raise ValueError(
                "The graphical client is starting or busy. Retry in a moment."
            ) from None
        return dict(running=False)


def current(machine):
    """Every setting that can be switched on this PC, as it is now."""
    saved = json.loads(PREFS.read_text()) if PREFS.exists() else {}
    return dict(
        client.desktop_options(machine),
        folders=saved.get("folders", True),
        tunnels=client.tunnel_settings(CONFIG)["enabled"],
    )


def configure(machine, status, changes):
    shown = current(machine)
    services = {key: shown[key] for key in ("folders", "tunnels")}
    before = {key: value for key, value in shown.items() if key not in services}
    values = dict(shown, **changes)
    if values == shown:
        print("No changes.")
        return
    wanted = {key: values.pop(key) for key in services}
    switched = {key: on for key, on in wanted.items() if on != services[key]}
    values = device_settings(values, "client", install=True)
    enabled = [
        k
        for k in (
            "terminal",
            "desktop",
            "commands",
            "remote_config",
            "remote_updates",
            "autostart",
        )
        if values[k] and not before[k]
    ]
    if enabled:
        print("Enabling", ", ".join(enabled))
        if "remote_config" in enabled:
            print(
                "Dashboard admins can later enable any service, including a shell, desktop sharing and agent commands."
            )
        if "remote_updates" in enabled:
            print("Admins can request new client code from your configured server.")
        if set(enabled) & {"terminal", "desktop", "commands"}:
            print(
                "Authorized users may control your Linux account and access files outside projects."
            )
    print("Changes apply to this GUI registration and can restart affected services.")
    if input("Type yes to apply: ").strip().lower() != "yes":
        return
    if values["terminal"] and not before["terminal"]:
        headless.install_tools(terminal=True)
    if values["desktop"] and not before["desktop"] and client.screen_requirements():
        client.setup_screen(machine["server"])
    if status["running"]:
        if values != before:
            # Both at once: the client is busy for a while with the first of two.
            request("configure", machine=machine["machine"], before=before, values=values, services=switched)
        else:
            request("services", **switched)
    else:
        if read_status()["running"] or headless.key() != machine:
            raise ValueError("Settings changed. Reopen the menu.")
        if values["autostart"] != before["autostart"]:
            client.gui_autostart(values["autostart"])
        client.private_json(KEY, client.desktop_configuration(machine, values))
        prefs = json.loads(PREFS.read_text()) if PREFS.exists() else {}
        prefs.update(
            agent_work=values["commands"],
            timeout=values["timeout"],
            worker_metrics=values["metrics"],
            folders=wanted["folders"],
        )
        client.private_json(PREFS, prefs)
        if "tunnels" in switched:
            client.save_tunnel_settings(CONFIG, dict(client.tunnel_settings(CONFIG), enabled=wanted["tunnels"]))
    print("Saved for the graphical client.")


def change_folders(args, machine, profile, running):
    if not running:
        raise ValueError("Start the graphical client with allmachine run first.")
    if args.action == "unmount":
        request("unmount", name=args.name)
        return
    if args.action == "unpublish":
        request("unpublish", root=str(Path(args.path).expanduser().absolute()))
        return
    for name in args.mount:
        request("mount", name=name)
    for path in args.publish + args.publish_desktop:
        root = Path(path).expanduser().absolute()
        client.local_folder(root)
        allow = path in args.publish_desktop
        if not profile.get("signed_in_as"):
            raise ValueError("Sign in first.")
        print(
            "Users with folder access can edit or delete files in",
            root,
            "after future restarts too.",
        )
        if allow:
            print("Everyone on the shared desktop can also edit them.")
        if input("Type yes to share: ").strip().lower() != "yes":
            continue
        headless.install_tools(publish=True)
        request(
            "publish",
            root=str(root),
            desktop=allow,
            machine=machine["machine"],
            user=profile["signed_in_as"],
        )
    print("Folder choices sent to the graphical client.")


def upgrade(site, active, check=False):
    """Look for a newer client and install it after a yes. True once that was started."""
    origin = site.get("updates_url", site["url"])
    info = updates.check(origin)
    if not info:
        print("Up to date", updates.label())
        return False
    print("Available", updates.label(updates.offered(info)))
    headless.print_news(origin)
    if check:
        return False
    if (
        input(
            "Restart the client and disconnect folders, viewers and terminals? Type yes to update: "
        )
        .strip()
        .lower()
        != "yes"
    ):
        return False
    if active:
        request("update")
        print("Update requested. Check the client for progress.")
    else:
        updates.install(origin, info, BASE)
        subprocess.run(
            [
                command_path(),
                "-c",
                "from allmachine.linux import install_command; install_command()",
            ],
            cwd=BASE,
            check=True,
        )
        print("Updated the graphical client.")
    return True


def site_file():
    return json.loads((BASE / "site.json").read_text())


class Local(headless.Local):
    """The graphical client as the menu in console_menu.py sees it.

    While it runs, the client itself makes every change, as it alone writes
    its live state. Stopped, what needs no window is written to its files.
    """

    graphical = True

    def command(self, *argv):
        return dispatch(headless.parser(graphical=True).parse_args(argv))

    def prefs(self):
        return client.settings(PREFS, site_file())

    def server(self):
        return self.prefs()["server"]

    def values(self):
        return current(headless.key())

    def apply(self, changes):
        machine = headless.key()
        configure(machine, read_status(), changes)
        # The running client may first have to end what uses a service.
        until = time.monotonic() + 8
        while self.running() and time.monotonic() < until:
            now = self.values()
            if all(now[name] == value for name, value in changes.items()):
                return
            time.sleep(0.3)

    def tunnels(self):
        if self.running():
            return request("tunnels")
        return dict(settings=client.tunnel_settings(CONFIG), catalog=[], uses=[])

    def save_tunnels(self, settings):
        if self.running():
            return request("tunnels", settings=worker.tunnel_config(settings))["settings"]
        return client.save_tunnel_settings(CONFIG, settings)

    def user(self):
        status = read_status()
        if status["running"]:
            return status.get("signed_in_as")
        return (client.saved_login(CONFIG, self.server()) or {}).get("user")

    def folders(self):
        status = read_status()
        if not status["running"]:
            return dict(user=None, reason="Start the client first, under Run and stop.")
        user = status.get("signed_in_as")
        if not user:
            return dict(user=None)
        machine = headless.key()
        return dict(
            user=user,
            place=self.preferences()["shortcut_folder"],
            offered=[(name, name in status["mounted"], "") for name in status["folders"]],
            shared=[
                (place["root"], place["publication"].get("desktop") is True)
                for place in self.prefs()["places"]
                if place.get("publication")
            ],
            parents=client.approved_roots(CONFIG, machine, user),
        )

    def connect(self, name, on):
        if on:
            headless.install_tools(mount=True)
        request("mount" if on else "unmount", name=name)
        print("The client connects it now." if on else "The client disconnects it now.")

    def share(self, path, desktop):
        self.command("run", "--publish-desktop" if desktop else "--publish", path)

    def register(self, server, identity, name, certificate):
        self.stopped(lambda: super(Local, self).register(server, identity, name, certificate))

    def bring(self, path):
        self.stopped(lambda: super(Local, self).bring(path))

    def stopped(self, action):
        """Registering needs the window closed. It opens again afterwards."""
        was = self.running()
        if was:
            print("The client has to stop for this and starts again afterwards.")
            lifecycle("quit")
            if launcher_process():
                raise ValueError("The client is still running. Try again once it has stopped.")
        try:
            action()
        finally:
            if was:
                launch()

    def forget(self):
        machine = headless.key()
        if not self.running():
            raise ValueError("Start the client first, under Run and stop.")
        if input("Type the machine ID to forget its local key: ").strip() != machine["machine"]:
            print("Canceled.")
            return
        request("forget", machine=machine["machine"])
        until = time.monotonic() + 15
        while KEY.exists() and time.monotonic() < until:
            time.sleep(0.3)
        print(
            "The client finishes its running work first. Look again in a moment."
            if KEY.exists()
            else "Local registration forgotten. Revoke the machine in Home → Machines."
        )

    def preferences(self):
        saved = self.prefs()
        return dict(
            theme=saved.get("theme", "system"),
            tray=saved.get("tray", True),
            check_updates=saved["check_updates"],
            editor=(saved.get("editor") or [""])[0],
            shortcut_folder=saved.get("shortcut_folder") or str(HOME / client.DEFAULT_LINK_FOLDER),
            route=saved["route"],
            mode=saved.get("mode", "files"),
            server=saved["server"],
            cert_path=saved.get("cert_path", ""),
        )

    def prefer(self, wanted):
        if self.running():
            request("preferences", values=wanted)
            return
        saved = client.changed_preferences(self.prefs(), wanted)
        if {"server", "mode", "cert_path"} & set(wanted) and self.user():
            raise ValueError("Sign out to change the server or usage mode.")
        if "shortcut_folder" in wanted:
            client.MountLinks(CONFIG, HOME, saved["shortcut_folder"]).prepare()
        client.private_json(PREFS, saved)

    def tools(self):
        found = [
            *super().tools(),
            ("desktop", "Remote desktop", client.screen_requirements(), "What shares the screen of this PC."),
        ]
        if client.WINDOWS:
            found.append(
                (
                    "admin-windows", "Administrator windows",
                    [] if client.admin_input_ready() else ["not allowed"],
                    "Lets viewers you allow use windows with administrator rights. Choose it again to take it back.",
                )
            )  # fmt: skip
        return found

    def install_tool(self, name):
        if name == "admin-windows":
            return self.command(name, "remove" if client.admin_input_ready() else "allow")
        self.command("tools", "--" + name)
        print("Ready.")

    def update(self, check):
        from .console_menu import QUIT

        if upgrade(site_file(), self.running(), check):
            print("This menu closes now, as the update replaces its own files.")
            return QUIT

    def running(self):
        return bool(read_status()["running"])

    def lifecycles(self):
        return [
            ("start", "Start", "Opens the client on this PC's desktop, also over SSH."),
            ("restart", "Restart", "Ends folders, viewers and terminals first."),
            ("quit", "Stop", "Ends folders, viewers and terminals."),
        ]

    def lifecycle(self, action):
        lifecycle(action)


def admin_windows(operation):
    """Whether viewers may be allowed to use windows with administrator rights."""
    if not client.WINDOWS:
        raise ValueError("Only Windows blocks the input of a viewer for such windows.")
    if operation != "status":
        print("Windows asks for permission. Answer it at this PC.")
        key = client.admin_input_setup(headless.key(), remove=operation == "remove")
        if operation == "allow":
            print("Key, the same as on the dashboard:", key)
    print("Administrator windows:", "allowed" if client.admin_input_ready() else "not allowed")


def dispatch(args):
    headless.CONFIG = CONFIG
    headless.KEY = KEY
    site = site_file()
    prefs = client.settings(PREFS, site)
    action = args.action
    if action == "dashboard":
        print(prefs["server"] + "/", prefs["server"] + "/?desktop=1", sep="\n")
        return
    if action == "tools":
        if args.desktop:
            client.setup_screen(prefs["server"])
        return headless.install_tools(
            terminal=args.terminal, mount=args.mount, publish=args.publish
        )
    if action == "admin-windows":
        return admin_windows(args.operation)
    if action == "cancel":
        if not launcher_process():
            print("Not running.")
            return
        print(request("cancel")["canceled"] or "Nothing is waiting.")
        return
    if action in ("start", "restart", "quit"):
        return lifecycle(
            action,
            getattr(args, "force", False),
            getattr(args, "yes", False),
            getattr(args, "hidden", False),
        )
    if action == "config-menu":
        from .console_menu import edit

        return edit(Local())
    if action == "tunnels":
        return headless.tunnels_command(args, Local())
    status = read_status()
    active = status["running"]
    if action == "status" or (action == "service" and args.operation == "status"):
        if KEY.is_file():
            machine = headless.key()
            status.update(
                machine=machine["machine"], settings=client.desktop_options(machine)
            )
        print(
            json.dumps(
                dict(
                    status,
                    version=updates.installed(),
                    kind="client",
                    server=prefs["server"],
                ),
                indent=2,
            )
        )
        return
    if action == "service" or (
        action == "run" and not (args.mount or args.publish or args.publish_desktop)
    ):
        op = args.operation if action == "service" else "start"
        if action == "run" and active:
            # The running client watches for this marker and shows its window.
            (CONFIG / "show-window").touch()
            return
        return lifecycle("quit" if op == "stop" else op)
    if action == "update":
        upgrade(site, active, args.check)
        return
    if action in ("register", "import"):
        if active:
            raise ValueError(
                "Use Preferences → Registration in the running client, or stop it before registering from a terminal."
            )
        if action == "register" and not args.server:
            args.server = prefs["server"]
        headless.dispatch(args)
        machine = headless.key()
        machine["managed"]["kind"] = "client"
        machine["managed"]["settings"]["worker"] = True
        client.private_json(KEY, machine)
        prefs.update(
            server=machine["server"],
            cert_path=str(args.certificate.resolve()) if args.certificate else "",
        )
        client.private_json(PREFS, prefs)
        return
    if action == "login":
        if status.get("signed_in_as"):
            raise ValueError(
                "Already signed in. Use allmachine run --mount NAME or sign out first."
            )
        cert = prefs.get("cert_path")
        portal, profile = headless.login(
            prefs["server"], Path(cert).read_text() if cert else None, args.user
        )
        machine = headless.key() if KEY.is_file() else {}
        try:
            if not portal.remember(CONFIG, profile, "desktop", machine):
                raise ValueError("Persistent sign-in is disabled in the dashboard.")
            if active:
                request(
                    "login",
                    user=profile["me"]["name"],
                    server=portal.url,
                    mount=args.mount,
                )
            else:
                prefs.update(username=profile["me"]["name"], persist_login=True)
                for name in args.mount:
                    entry = next(
                        (
                            x
                            for x in profile["locations"]
                            if x.get("share")
                            and x["name"] == name
                            and not client.own_share(x, machine)
                        ),
                        None,
                    )
                    if not entry:
                        raise ValueError("Unknown folder " + name)
                    opt = dict(
                        server=portal.url, user=prefs["username"], share=entry["share"]
                    )
                    if opt not in prefs["shares"]:
                        prefs["shares"].append(opt)
                client.private_json(PREFS, prefs)
        except Exception:
            portal.logout()
            raise
        print("Saved sign-in for", profile["me"]["name"])
        return
    if action == "logout" and active:
        if (
            input(
                "Disconnect the client’s folders and sign out? Type yes to continue: "
            )
            .strip()
            .lower()
            == "yes"
        ):
            request("logout")
            if not status.get("signed_in_as"):
                headless.signout(
                    headless.key() if KEY.exists() else dict(server=prefs["server"])
                )
        return
    if action == "folders" and active and status.get("signed_in_as"):
        for name in status["folders"]:
            print(name)
        return
    machine = headless.key() if KEY.exists() else dict(server=prefs["server"])
    if action == "logout":
        return headless.signout(machine)
    if action == "folders":
        return headless.folder_command(machine, args)
    if action == "unmount" or (
        action == "run" and not args.publish and not args.publish_desktop
    ):
        return change_folders(args, machine, status, active)
    if not KEY.exists():
        raise ValueError("Register this desktop in Preferences → Registration first.")
    if action == "set":
        return configure(
            machine, status, headless.setting_change(args.setting, args.value)
        )
    if action in ("roots", "approve-root", "remove-root"):
        return headless.folder_command(machine, args)
    if action in ("run", "unpublish"):
        return change_folders(args, machine, status, active)
    raise ValueError("Unsupported graphical client command.")


def main():
    parser = headless.parser(graphical=True)
    try:
        if sys.argv[1:] and sys.argv[1] in client.AGENT_COMMANDS:
            machine = json.loads(KEY.read_text()) if KEY.is_file() else None
            return client.agent_command(sys.argv[1:], machine)
        return dispatch(parser.parse_args())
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
