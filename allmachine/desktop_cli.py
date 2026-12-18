"""Local command line for a graphical installation, sharing the Qt registration."""

import json
import socket
import subprocess
import sys
from pathlib import Path

from . import client, headless, updates
from .common import device_settings

HOME = Path.home()
BASE = HOME / ".local/share/allmachine"
CONFIG = HOME / ".config/allmachine"
PREFS = CONFIG / "preferences.json"
KEY = CONFIG / "machine.json"


def request(op, **body):
    """The launcher is the sole writer of the live GUI state."""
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


def launch():
    subprocess.Popen(
        [command_path(), str(BASE / "run.py")],
        cwd=HOME,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def read_status():
    try:
        return request("status")
    except (FileNotFoundError, ConnectionRefusedError):
        if (CONFIG / "launcher.lock").exists():
            raise ValueError(
                "The graphical launcher is starting or busy. Retry in a moment."
            ) from None
        return dict(running=False)


def configure(machine, status):
    from .console_menu import edit

    before = client.desktop_options(machine)
    values = edit(machine, before)
    if values is None or values == before:
        print("No changes.")
        return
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
            print("Admins can request new launcher code from your configured server.")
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
        request("configure", machine=machine["machine"], before=before, values=values)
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
        )
        client.private_json(PREFS, prefs)
    print("Saved for the graphical launcher.")


def change_folders(args, machine, profile, running):
    if not running:
        raise ValueError("Start the graphical launcher with allmachine run first.")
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
    print("Folder choices sent to the graphical launcher.")


def dispatch(args):
    headless.CONFIG = CONFIG
    headless.KEY = KEY
    site = json.loads((BASE / "site.json").read_text())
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
                    version=updates.VERSION,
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
        if op in ("restart", "stop") and active:
            if (
                input(
                    "This disconnects folders, viewers and terminals. Type yes to continue: "
                )
                .strip()
                .lower()
                == "yes"
            ):
                request(op)
        elif op != "stop":
            launch()
        return
    if action == "update":
        origin = site.get("updates_url", site["url"])
        info = updates.check(origin)
        if not info:
            print("Up to date", updates.VERSION)
            return
        print("Available", info["version"])
        if args.check:
            return
        if (
            input(
                "Restart the launcher and disconnect folders, viewers and terminals? Type yes to update: "
            )
            .strip()
            .lower()
            != "yes"
        ):
            return
        if active:
            request("update")
            print("Update requested. Check the launcher for progress.")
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
            print("Updated the graphical launcher.")
        return
    if action in ("register", "import"):
        if active:
            raise ValueError(
                "Use Machines in the running launcher, or stop it before registering from a terminal."
            )
        if action == "register" and not args.server:
            args.server = prefs["server"]
        headless.dispatch(args)
        machine = headless.key()
        machine["managed"]["kind"] = "client"
        machine["managed"]["settings"]["worker"] = False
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
                            if x.get("share") and x["name"] == name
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
                "Disconnect the launcher’s folders and sign out? Type yes to continue: "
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
        raise ValueError("Register this desktop in Machines first.")
    if action == "config-menu":
        return configure(machine, status)
    if action in ("roots", "approve-root", "remove-root"):
        return headless.folder_command(machine, args)
    if action in ("run", "unpublish"):
        return change_folders(args, machine, status, active)
    raise ValueError("Unsupported graphical launcher command.")


def main():
    parser = headless.parser(graphical=True)
    try:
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
