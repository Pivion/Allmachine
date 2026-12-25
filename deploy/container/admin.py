#!/usr/bin/python3 -I
"""Manage Allmachine from a cloud desktop that an administrator allowed to.

Every request goes to the dashboard, which checks it against this desktop's
control level and runs it through the same rules as the dashboard itself.
"""

import argparse
import json
import socket
import sys
import time

SOCKET = "/run/allmachine-admin/admin.sock"
OFF = (
    "Allmachine control is off for this desktop. An administrator can choose a "
    "level in the dashboard: Home, this desktop's menu, Edit."
)
# What Configure on a computer's card can switch, as NAME=VALUE.
SERVICES = ("autostart", "commands", "desktop", "folders", "metrics", "terminal", "timeout", "tunnels")
LEVELS = dict(
    read="Read only",
    desktops="Manage cloud desktops",
    machines="Manage cloud desktops and machines",
    admin="Full administration",
    development="Development: full administration and a web session",
)

# How a deployment ended, in the words the dashboard uses too.
OUTCOMES = {
    "running": "Running",
    "succeeded": "Deployed",
    "failed": "Failed",
    "rolled back": "Rolled back",
    "interrupted": "Interrupted",
    "unknown": "Not recorded",
}


def history(entries, count):
    """Print the newest deployments, each with a line of details."""
    if not entries:
        print("No deployment has been recorded yet.")
    for e in entries[:count]:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["started"]))
        print(
            f"{when}  {OUTCOMES.get(e.get('state'), 'Not recorded'):<12}  {e.get('version', '-'):<8}"
            f"  {e.get('commit', '')[:7]:<7}  {e.get('change', '')}".rstrip()
        )
        more = ["by " + e["by"]] if e.get("by") else []
        if e.get("finished"):
            took = max(0, int(e["finished"] - e["started"]))
            more.append("took " + (f"{took // 60} min " if took >= 60 else "") + f"{took % 60} s")
        if e.get("state") in ("failed", "rolled back", "interrupted") and e.get("at"):
            more.append("stopped at: " + e["at"])
        if e.get("backup"):
            more.append("backup " + e["backup"])
        if more:
            print("    " + " · ".join(more))
    if len(entries) > count:
        print(f"{len(entries) - count} older: allmachine admin deploy --history {len(entries)}")


def message_command(args):
    if args.clear and args.text:
        raise SystemExit("Give a text or --clear, not both.")
    if args.clear:
        print("Cleared." if post("agents", dict(op="clear"))["cleared"] else "There was no message.")
        return
    if args.text:
        body = dict(op="message", text=args.text)
        if args.minutes is not None:
            body["minutes"] = args.minutes
        post("agents", body)
        print("Every agent sees it with its next allmachine command. Who has: allmachine admin message")
        return
    state = get("state").get("agents") or {}
    message, agents = state.get("message"), state.get("agents", [])
    if not message:
        print("There is no message.")
        return
    until = time.strftime(", until %Y-%m-%d %H:%M", time.localtime(message["until"])) if message["until"] else ""
    print(f"{message['text']}\n  from {message['author']}{until}")
    for agent in agents:
        place = " · ".join(filter(None, [agent["name"], agent["origin_name"], agent["project"]]))
        print(("  seen      " if agent["told"] else "  NOT SEEN  ") + place)
    if not agents:
        print("  No agent has run a command in the last hour.")


def tools_command(args):
    if args.commit and args.server:
        raise SystemExit("Name a commit or --server, not both.")
    if args.commit:
        code, data = ask(dict(op="deploy", commit=args.commit, tools=True))
        if code != 200:
            fail(data)
        for _ in range(90):
            time.sleep(2)
            code, data = ask(dict(op="deploy-status"))
            if code == 200 and data.get("commit") == args.commit and data.get("state") != "running":
                break
        else:
            raise SystemExit("It takes longer than usual. Follow it with: allmachine admin deploy")
        if data["state"] != "succeeded":
            raise SystemExit("Not published: " + str(data.get("step")))
    code, state = ask(dict(op="tools", server=args.server))
    if code != 200:
        fail(state)
    if not state:
        print("The server has not published a command yet. Desktops use the one of their image.")
        return
    about = state.get("about")
    if about:
        by = f", by {about['by']}" if about.get("by") else ""
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(about["time"]))
        print(f"Running desktops use the command of commit {about.get('commit', '')[:12]}, published {when}{by}.")
        print(f"  {about.get('change', '')}")
        print("The next server version replaces it. Go back now with: allmachine admin update-tools --server")
    else:
        print(f"Running desktops use the command of the server, version {state.get('version')}.")


def ask(request):
    """Send one request. Returns (status, data)."""
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(960)
            conn.connect(SOCKET)
            conn.sendall(json.dumps(request).encode() + b"\n")
            reply = json.loads(conn.makefile("rb").readline(8 * 1024 * 1024))
    except FileNotFoundError:
        return 403, dict(error=OFF)
    except (OSError, ValueError):
        return 503, dict(error="Allmachine control did not answer.")
    return reply.get("status", 500), reply.get("data")


def fail(data):
    text = data.get("error") if isinstance(data, dict) else data
    if isinstance(data, dict) and not text:
        text = data.get("detail") or json.dumps(data)
    raise SystemExit(str(text)[:600])


def get(action):
    status, data = ask(dict(method="GET", action=action))
    if status != 200:
        fail(data)
    return data


def post(action, body):
    status, data = ask(dict(method="POST", action=action, body=body))
    if status != 200:
        fail(data)
    return data


def show(data):
    print(json.dumps(data, indent=2, sort_keys=True))


def desktops():
    return (get("settings").get("desktops") or {}).get("items", [])


def find(name):
    matches = [
        d for d in desktops() if name in (d["id"], d["name"]) or name == d["name"].lower()
    ]
    if len(matches) != 1:
        raise SystemExit("No cloud desktop is named " + name + ".")
    return matches[0]


def status():
    state, settings = get("state"), get("settings")
    desk = settings.get("desktops") or {}
    print("Server", state.get("server_version"), "· client", state.get("client_version"))
    if desk.get("error"):
        print("Desktop manager:", desk["error"])
    if desk.get("progress"):
        print("In progress:", desk["progress"]["name"], "·", desk["progress"]["step"])
    print("\nCloud desktops")
    for d in desk.get("items", []):
        options = d["options"]
        notes = [
            d["status"],
            "control " + options.get("control", "off"),
            "Software app on" if options.get("software") else "",
            "image update available" if d.get("outdated") else "",
            str(len(options["apps"]) + len(options.get("packages", []))) + " apps",
        ]
        print(" ", d["name"], "(" + d["id"] + ")", "·", " · ".join(n for n in notes if n))
    print("\nMachines")
    for m in state.get("machines", []):
        if m["id"] == "vm":
            continue
        system = m.get("system") or {}
        notes = [
            "online" if m.get("online") else "offline",
            "agent commands on" if m.get("work") else "",
            "client " + system["version"] if system.get("version") else "",
        ]
        print(" ", m["name"], "(" + m["id"] + ")", "·", " · ".join(n for n in notes if n))


def machine(name):
    """A registered computer by ID or name: (id, what the server knows of it)."""
    found = [
        m for m in get("state").get("machines", [])
        if m["id"] != "vm" and name in (m["id"], m["name"])
    ]
    exact = [m for m in found if m["id"] == name]
    if len(exact or found) != 1:
        raise SystemExit("No single machine is named " + name + ". Use an ID from 'allmachine admin status'.")
    return (exact or found)[0]["id"], (exact or found)[0]


def switch(name, text):
    if text not in ("on", "off"):
        raise SystemExit(f"Write {name}=on or {name}=off.")
    return text == "on"


def pairs(items, known):
    """NAME=VALUE arguments as a dict, each name one that exists."""
    result = {}
    for item in items:
        name, equals, value = item.partition("=")
        if not equals or name not in known:
            raise SystemExit("Write settings as NAME=VALUE. Names: " + ", ".join(sorted(known)) + ".")
        result[name] = value
    return result


def port(text, least, most):
    """PORT parts, protocol and name, written as the clients' tunnels command takes them."""
    text, _, name = text.partition("=")
    text, slash, proto = text.partition("/")
    parts = text.split(":")
    numbers = parts[1:] if least > 1 else parts
    if (
        not least <= len(parts) <= most
        or (slash and proto not in ("tcp", "udp"))
        or not all(n.isascii() and n.isdigit() and 1 <= int(n) <= 65535 for n in numbers)
    ):
        raise SystemExit("See 'allmachine admin machine --help' for how to write a port.")
    return [*parts[: len(parts) - len(numbers)], *map(int, numbers)], proto or "tcp", name


def tunnel_change(now, args, enabled=None):
    """A computer's tunnel settings with only what was asked for changed."""
    publish = [{k: p[k] for k in ("port", "public", "proto", "name")} for p in now["publish"]]
    use = [{k: u[k] for k in ("machine", "public", "proto", "local")} for u in now["use"]]
    for text in args.unpublish:
        (public,), proto, _ = port(text, 1, 1)
        kept = [p for p in publish if (p["public"], p["proto"]) != (public, proto)]
        if len(kept) == len(publish):
            raise SystemExit(f"Port {text} is not published there.")
        publish = kept
    for text in args.publish:
        numbers, proto, name = port(text, 1, 2)
        publish.append(dict(port=numbers[0], public=numbers[-1], proto=proto, name=name))
    for text in args.unuse:
        (source, public), proto, _ = port(text, 2, 2)
        kept = [u for u in use if (u["machine"], u["public"], u["proto"]) != (source, public, proto)]
        if len(kept) == len(use):
            raise SystemExit(f"{text} is not used there.")
        use = kept
    for text in args.use:
        (source, public, *local), proto, _ = port(text, 2, 3)
        # Asked for again, it is the local port that changes.
        use = [u for u in use if (u["machine"], u["public"], u["proto"]) != (source, public, proto)]
        use.append(dict(machine=source, public=public, proto=proto, local=local[0] if local else public))
    return dict(enabled=now["enabled"] if enabled is None else enabled, publish=publish, use=use)


def machine_view(key, known, device, tunnels):
    grants = (device or {}).get("grants", {})
    result = dict(
        id=key,
        name=known["name"],
        online=known.get("online"),
        remote_config=grants.get("remote_config") is True,
        remote_updates=grants.get("remote_updates") is True,
        settings={k: v for k, v in (device or {}).get("desired", {}).items() if k != "worker"},
        tunnels=None,
    )
    if type((device or {}).get("folder_service")) is bool:
        result["settings"]["folders"] = device["folder_service"]
    if tunnels and tunnels["known"]:
        result["settings"]["tunnels"] = tunnels["enabled"]
        result["tunnels"] = {k: tunnels[k] for k in ("publish", "use")}
    return result


def machine_command(args):
    """Show one computer's settings, or change those that were named."""

    def look():
        settings = get("settings")
        tunnels = (settings.get("tunnels") or {}).get("machines", [])
        return (
            (settings.get("installations") or {}).get(key),
            next((t for t in tunnels if t["name"] == key), None),
        )

    key, known = machine(args.name)
    device, tunnels = look()
    wanted = pairs(args.settings, SERVICES)
    ports = args.publish or args.unpublish or args.use or args.unuse
    if not wanted and not ports:
        return show(machine_view(key, known, device, tunnels))
    if not device or device.get("grants", {}).get("remote_config") is not True:
        raise SystemExit(
            "That computer does not allow configuration from the dashboard. Its owner allows it in the client: Preferences, Remote configuration."
        )
    enabled = switch("tunnels", wanted.pop("tunnels")) if "tunnels" in wanted else None
    change = None
    if ports or enabled is not None:
        if not tunnels or not tunnels["known"] or not tunnels["remote"]:
            raise SystemExit(
                "Port tunnels cannot be changed now: the computer has to be online with client 0.16.0 or newer, and tunnels allowed under Settings, General."
            )
        change = tunnel_change(tunnels, args, enabled)
    if wanted:
        body = dict(machine=key, op="configure", settings=dict(device["desired"]))
        if "folders" in wanted:
            body["folders"] = switch("folders", wanted.pop("folders"))
        if "timeout" in wanted:
            text = wanted.pop("timeout")
            if not (text.isascii() and text.isdigit()):
                raise SystemExit("Write timeout as seconds. 0 is no limit.")
            body["settings"]["timeout"] = int(text)
        body["settings"].update({name: switch(name, text) for name, text in wanted.items()})
        post("device-config", body)
    if change:
        post("tunnel-config", dict(machine=key, settings=change))
    show(machine_view(key, known, *look()))
    print("Saved. The computer follows within about 15 seconds.", file=sys.stderr)


def settings_command(items):
    """Show the server's general settings, or change those that were named."""
    now = (get("settings").get("configuration") or {}).get("general") or {}
    wanted = pairs(items, now)
    if wanted:
        for name, text in wanted.items():
            if type(now[name]) is bool:
                now[name] = switch(name, text)
            elif type(now[name]) is int:
                if not (text.isascii() and text.isdigit()):
                    raise SystemExit(f"Write {name} as a number.")
                now[name] = int(text)
            else:
                now[name] = text
        now = post("configure", dict(section="general", values=now))
    show(now)


def main(argv):
    top = argparse.ArgumentParser(
        prog="allmachine admin",
        description="Manage Allmachine from this cloud desktop, within its control level.",
        epilog="desktop apply NAME makes a desktop anew from the server's current image and keeps its home: "
        "this is what 'image update available' in status asks for. desktop update-apps NAME does the same and "
        "also updates its apps. Stopping, restarting or updating a desktop closes its windows, also your own session if it "
        "is this one, and is refused while a job runs on any machine. deploy takes a full 40-character commit hash of "
        "the host's configured checkout, makes a backup, restarts the dashboard, and goes back by itself if "
        "the new one does not work. Ask the user first for each of these.",
    )
    sub = top.add_subparsers(dest="action", required=True)
    sub.add_parser("level", help="This desktop's control level and what it allows")
    sub.add_parser("status", help="Server, cloud desktops and machines at a glance")
    sub.add_parser("desktops", help="Cloud desktops with their full settings, as JSON")
    sub.add_parser("log", help="Recent changes made from cloud desktops")
    read = sub.add_parser("get", help="Read a dashboard endpoint: state, settings, changes")
    read.add_argument("endpoint")
    write = sub.add_parser(
        "post", help="Send a dashboard action. JSON comes from the argument or standard input"
    )
    write.add_argument("endpoint")
    write.add_argument("body", nargs="?", default="-")
    desk = sub.add_parser("desktop", help="Start, stop, restart or update one cloud desktop")
    desk.add_argument(
        "operation", choices=["start", "stop", "restart", "apply", "update-apps"]
    )
    desk.add_argument("name")
    box = sub.add_parser(
        "machine",
        help="Show or change the settings of one registered computer, its port tunnels included",
        description="Without settings, show them. Only what is named changes. The computer has to allow remote "
        "configuration. Settings: autostart, commands, desktop, folders, metrics, terminal and tunnels, each on "
        "or off, and timeout in seconds.",
        epilog="Example: allmachine admin machine laptop tunnels=on --use workstation:8080:18080",
    )
    box.add_argument("name", help="Machine ID or name")
    box.add_argument("settings", nargs="*", metavar="NAME=VALUE")
    for option, form, text in (
        ("--publish", "PORT[:PUBLIC][/udp][=NAME]", "Publish a port of that computer, such as 8080:18080=web or 53/udp"),
        ("--unpublish", "PUBLIC[/udp]", "Stop publishing the port others see under this number"),
        ("--use", "MACHINE:PUBLIC[:LOCAL][/udp]", "Make a port another computer publishes answer on that computer"),
        ("--unuse", "MACHINE:PUBLIC[/udp]", "Stop using that port"),
    ):
        box.add_argument(option, action="append", default=[], metavar=form, help=text)
    general = sub.add_parser(
        "settings", help="Show or change the server's general settings: Settings, General on the dashboard"
    )
    general.add_argument("settings", nargs="*", metavar="NAME=VALUE")
    sub.add_parser(
        "web", help="A single-use link that signs a browser in (Development level)"
    )
    own = sub.add_parser(
        "update-tools",
        help="Give running desktops the allmachine command of a commit, without a deployment (Development level, host opt-in), or see which they use",
        epilog="If a published command is broken: ALLMACHINE_BUILTIN=1 allmachine admin update-tools --server",
    )
    own.add_argument("commit", nargs="?", help="Full commit hash. Leave it out to see which command desktops use")
    own.add_argument("--server", action="store_true", help="Use the command of the server's own version again")
    say = sub.add_parser(
        "message",
        help="Show every agent a message with its next allmachine command (Development level), or see who has seen it",
    )
    say.add_argument("text", nargs="?", help="Leave it out to see the message there is and who has seen it")
    say.add_argument("--minutes", type=int, help="How long it stands; until it is cleared unless given")
    say.add_argument("--clear", action="store_true", help="Take the message back")
    ship = sub.add_parser(
        "deploy",
        help="Rebuild and replace the dashboard from a commit (Development level, host opt-in)",
    )
    ship.add_argument(
        "commit", nargs="?", help="Full commit hash. Leave out to see the last deployment"
    )
    ship.add_argument(
        "--history",
        nargs="?",
        type=int,
        const=20,
        metavar="COUNT",
        help="List the newest deployments and how they went, 20 unless you say how many",
    )
    args = top.parse_args(argv)
    if args.action == "level":
        code, data = ask(dict(op="level"))
        if code != 200:
            fail(data)
        print(LEVELS.get(data["level"], data["level"]))
        print("\n".join("  " + line for line in data["allowed"]))
    elif args.action == "status":
        status()
    elif args.action == "desktops":
        show(desktops())
    elif args.action == "log":
        for entry in get("settings").get("control_log", []):
            print(entry["time"], entry["desktop"], entry["status"], entry["action"])
    elif args.action == "get":
        show(get(args.endpoint))
    elif args.action == "post":
        text = sys.stdin.read() if args.body == "-" else args.body
        try:
            body = json.loads(text)
        except ValueError as exc:
            raise SystemExit("The body is not valid JSON.") from exc
        show(post(args.endpoint, body))
    elif args.action == "desktop":
        target = find(args.name)
        show(post("desktops", dict(op=args.operation, id=target["id"])))
    elif args.action == "machine":
        machine_command(args)
    elif args.action == "settings":
        settings_command(args.settings)
    elif args.action == "update-tools":
        tools_command(args)
    elif args.action == "message":
        message_command(args)
    elif args.action == "deploy":
        if args.history is not None:
            if args.commit:
                raise SystemExit("--history only lists deployments. Leave out the commit.")
            code, data = ask(dict(op="deploy-history"))
            if code != 200:
                fail(data)
            history(data, max(1, args.history))
        elif args.commit:
            code, data = ask(dict(op="deploy", commit=args.commit))
            if code != 200:
                fail(data)
            print(
                "Deployment started. The dashboard restarts during it; run"
                " 'allmachine admin deploy' to follow the result."
            )
        else:
            code, data = ask(dict(op="deploy-status"))
            if code != 200:
                fail(data)
            print(data.get("state"), "·", data.get("step"))
            if data.get("commit"):
                print("commit", data["commit"], "· backup", data.get("backup", "none yet"))
            print("\n".join(data.get("log", [])[-15:]))
    elif args.action == "web":
        code, data = ask(dict(op="session"))
        if code != 200:
            fail(data)
        print(data["url"])
        print(
            "Open it in this desktop's browser within two minutes. It works once.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
