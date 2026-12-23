#!/usr/bin/python3 -I
"""Manage Allmachine from a cloud desktop that an administrator allowed to.

Every request goes to the dashboard, which checks it against this desktop's
control level and runs it through the same rules as the dashboard itself.
"""

import argparse
import json
import socket
import sys

SOCKET = "/run/allmachine-admin/admin.sock"
OFF = (
    "Allmachine control is off for this desktop. An administrator can choose a "
    "level in the dashboard: Home, this desktop's menu, Edit."
)
LEVELS = dict(
    read="Read only",
    desktops="Manage cloud desktops",
    machines="Manage cloud desktops and machines",
    admin="Full administration",
    development="Development: full administration and a web session",
)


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
    sub.add_parser(
        "web", help="A single-use link that signs a browser in (Development level)"
    )
    ship = sub.add_parser(
        "deploy",
        help="Rebuild and replace the dashboard from a commit (Development level, host opt-in)",
    )
    ship.add_argument(
        "commit", nargs="?", help="Full commit hash. Leave out to see the last deployment"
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
    elif args.action == "deploy":
        if args.commit:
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
