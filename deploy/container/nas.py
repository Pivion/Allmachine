#!/usr/bin/python3 -I
"""TrueNAS from a cloud desktop, as far as an administrator allowed it.

Every request goes over this desktop's own channel to the dashboard, which
holds the key and decides what this desktop may do.
"""

import argparse
import json
import socket
import time

SOCKET = "/run/allmachine-admin/admin.sock"
MORE = """
Take a snapshot before work that could damage many files:
  allmachine nas snapshot tank/projects --name before-cleanup
A snapshot covers its dataset, not the datasets inside it. "datasets" shows
which folder on the TrueNAS belongs to which dataset.

where this desktop may change TrueNAS:
  allmachine nas call pool.dataset.create '[{"name": "tank/new"}]'
Methods and parameters are those of the TrueNAS API. What cannot be taken back
asks for its name again with --confirm: ask the user before you do that. Going
back to a snapshot discards everything written since, for everybody.
"""


def ask(body):
    """Send one request. Returns its data, or ends with the reason it failed."""
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(150)
            conn.connect(SOCKET)
            conn.sendall(json.dumps(dict(op="nas", body=body)).encode() + b"\n")
            reply = json.loads(conn.makefile("rb").readline(8 * 1024 * 1024))
    except (OSError, ValueError):
        raise SystemExit("The dashboard did not answer.") from None
    data = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(data, dict) or reply.get("status") != 200:
        raise SystemExit(str((data or {}).get("error") or "The request failed.")[:1000])
    return data


def size(number):
    if not isinstance(number, (int, float)):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return f"{number:.0f} {unit}" if unit in ("B", "KB") else f"{number:.1f} {unit}"
        number /= 1024


def moment(seconds):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds)) if seconds else "-"


def show(data):
    print(json.dumps(data, indent=2, ensure_ascii=False))


def status(seen):
    print(f"{seen['name']} · {seen['version']}")
    print("\nPools")
    for one in seen["pools"]:
        print(f"  {one['name']:<14} {one['status']:<10} {size(one['used'])} used, {size(one['free'])} free", end="")
        print(f" · last check {moment(one['checked'])}, {one['errors'] or 0} errors" if one["checked"] else "", one["detail"] and "· " + one["detail"])
    print("\nAlerts")
    for one in seen["alerts"]:
        print(f"  {one['level']:<9} {moment(one['time'])}  {one['text']}")
    if not seen["alerts"]:
        print("  none")
    print("\nDisks")
    for one in seen["disks"]:
        heat = f"{one['temperature']} °C" if isinstance(one["temperature"], (int, float)) else ""
        print(f"  {one['name']:<9} {size(one['size']):>9}  {one['kind']:<4} {one['pool'] or 'not in a pool':<14} {one['model']}  {heat}")
    print("\nTasks")
    for one in seen["tasks"]:
        state = one["state"] or "never ran"
        print(f"  {one['kind']:<13} {one['name'][:44]:<44} {state if one['enabled'] else 'switched off'}  {moment(one['ended'])}", one["error"])
    if not seen["tasks"]:
        print("  none")
    if seen["missing"]:
        print("\nThe account of TrueNAS may not see: " + ", ".join(seen["missing"]))


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="allmachine nas",
        description="The storage of the user's TrueNAS: health, space and snapshots.",
        epilog=MORE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="action", required=True)
    one = sub.add_parser("status", help="Pools, disks, alerts and backup tasks")
    one.add_argument("--fresh", action="store_true", help="Ask TrueNAS now, not up to five minutes ago")
    one.add_argument("--json", action="store_true")
    sub.add_parser("datasets", help="Datasets with their folder and space").add_argument("--json", action="store_true")
    one = sub.add_parser("snapshots", help="Snapshots, newest first")
    one.add_argument("dataset", nargs="?", default="")
    one.add_argument("--json", action="store_true")
    one = sub.add_parser("snapshot", help="Take a snapshot of a dataset")
    one.add_argument("dataset")
    one.add_argument("--name", default="", help="Added to allmachine-, otherwise date and time")
    sub.add_parser("drop", help="Delete a snapshot that this desktop took").add_argument("id", metavar="DATASET@NAME")
    one = sub.add_parser("call", help="Call a method of the TrueNAS API")
    one.add_argument("method")
    one.add_argument("params", nargs="?", default="[]", help="A JSON list")
    one.add_argument("--confirm", help="The name of what is changed for good")
    one = sub.add_parser("allow", help="Say what a cloud desktop may do (Development level)")
    one.add_argument("name", metavar="DESKTOP_ID")
    one.add_argument("level", choices=("read", "snapshot", "manage", "none"))
    args = parser.parse_args(argv)
    if args.action in ("status", "datasets"):
        seen = ask(dict(op="status", fresh=getattr(args, "fresh", False)))
        if args.json:
            show(seen if args.action == "status" else seen["datasets"])
        elif args.action == "status":
            status(seen)
        else:
            for one in seen["datasets"]:
                print(f"{one['name']:<40} {size(one['used']):>9} used {size(one['free']):>9} free  {one['folder'] or one['kind']}{'  locked' if one['locked'] else ''}")
    elif args.action == "snapshots":
        found = ask(dict(op="snapshots", dataset=args.dataset))["snapshots"]
        if args.json:
            show(found)
        else:
            for one in found[:200]:
                print(f"{moment(one['time'])}  {size(one['used']):>9}  {one['id']}{'  (taken from this desktop)' if one['mine'] else ''}")
            if len(found) > 200:
                print(f"… and {len(found) - 200} older ones. Name a dataset, or use --json.")
            if not found:
                print("There are no snapshots.")
    elif args.action == "snapshot":
        print("Taken:", ask(dict(op="take", dataset=args.dataset, name=args.name))["id"])
    elif args.action == "drop":
        print("Deleted:", ask(dict(op="drop", id=args.id))["deleted"])
    elif args.action == "allow":
        ask(dict(op="choose", name=args.name, level=args.level))
        print(f"{args.name}: {args.level}")
    else:
        try:
            params = json.loads(args.params)
        except ValueError as exc:
            raise SystemExit(f"That is not valid JSON: {exc}") from None
        done = ask(dict(op="call", method=args.method, params=params, confirm=args.confirm))
        if done.get("running"):
            print("It takes longer and goes on. See: allmachine nas call core.get_jobs '[[], {\"order_by\": [\"-id\"], \"limit\": 5}]'")
        else:
            show(done["result"])


if __name__ == "__main__":
    main()
