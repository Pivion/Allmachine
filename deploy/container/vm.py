#!/usr/bin/python3 -I
"""Virtual machines and containers on Proxmox, from a cloud desktop.

Every request goes to the dashboard, which holds the Proxmox API token and
checks the request against the permissions an administrator gave this
desktop. Nothing here talks to Proxmox directly.
"""

import argparse
import json
import socket
import sys
import time

SOCKET = "/run/allmachine-admin/admin.sock"
NONE = (
    "This desktop has no Proxmox permissions. An administrator grants them in "
    "the dashboard: Settings, Integrations."
)


def ask(body):
    """Send one request. Returns its data, or ends with the reason it failed."""
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            # Cloning a large template or a backup can take a long time.
            conn.settimeout(3700)
            conn.connect(SOCKET)
            conn.sendall(json.dumps(dict(op="proxmox", body=body)).encode() + b"\n")
            reply = json.loads(conn.makefile("rb").readline(8 * 1024 * 1024))
    except FileNotFoundError:
        raise SystemExit(
            NONE + " If it was just granted, update this desktop's image first."
        ) from None
    except (OSError, ValueError):
        raise SystemExit("The dashboard did not answer.") from None
    data = reply.get("data")
    if reply.get("status") != 200:
        text = data.get("error") if isinstance(data, dict) else data
        raise SystemExit(str(text or "The request failed.")[:800])
    return data


def age(seconds):
    if not seconds:
        return "-"
    if seconds >= 172800:
        return f"{seconds // 86400}d"
    if seconds >= 3600:
        return f"{seconds // 3600}h"
    return f"{max(1, seconds // 60)}m"


def table(rows, columns):
    if not rows:
        print("Nothing to list.")
        return
    cells = [[str(row.get(key, "")) for key, _ in columns] for row in rows]
    widths = [
        max(len(title), *(len(line[i]) for line in cells))
        for i, (_, title) in enumerate(columns)
    ]
    for line in ([title for _, title in columns], *cells):
        print("  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip())


def guest_line(g):
    return dict(
        g,
        kind="container" if g["kind"] == "ct" else "vm",
        memory=f"{g['memory']} MB",
        disk=f"{g['disk']} GB",
        up=age(g.get("uptime")),
        by="Allmachine" if g["managed"] else "-",
    )


GUEST = (
    ("id", "ID"),
    ("name", "NAME"),
    ("kind", "KIND"),
    ("node", "NODE"),
    ("status", "STATUS"),
    ("cores", "CORES"),
    ("memory", "MEMORY"),
    ("disk", "DISK"),
    ("up", "UP"),
    ("by", "CREATED BY"),
)


def parser():
    top = argparse.ArgumentParser(
        prog="allmachine vm",
        description="Virtual machines and containers on the Proxmox host this Allmachine is connected to.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
What works depends on the permissions an administrator gave this desktop. A
refused command names the one it needs. Without the permission to act on
existing guests, only those created here can be changed.

Look first: hosts, status, list, templates. Then for example
  allmachine vm create build-box --template 9000 --cores 4 --memory 8192
  allmachine vm create win --iso local:iso/win11.iso --ostype win11 --disk 80 \\
      --cores 4 --memory 8192

A guest made from an ISO still has to be installed. With --unattend and an ISO
that holds an answer file (put on a storage with upload) it installs itself.
Otherwise somebody clicks through it in the Proxmox console, which you cannot
open: tell the user.

Take a snapshot before a risky change. delete is for good and wants --confirm
with the guest's name. With api, read with GET before you change anything.""",
    )
    top.add_argument("--json", action="store_true", help="Print the reply as JSON")
    top.add_argument(
        "--host",
        help="Which Proxmox host, where this desktop may use several. See allmachine vm hosts",
    )
    sub = top.add_subparsers(dest="action", required=True)
    sub.add_parser("hosts", help="The Proxmox hosts this desktop may use, and what it may do on each")
    sub.add_parser("status", help="Hosts, storage, limits and Proxmox version")
    p = sub.add_parser("list", help="Virtual machines and containers")
    p.add_argument("--all", action="store_true", help="Include templates")
    sub.add_parser("templates", help="What a new guest can be created from")
    sub.add_parser("info", help="One guest, with its addresses").add_argument("id", type=int)
    p = sub.add_parser("create", help="Create a virtual machine or container from a template")
    p.add_argument("name", help="Host name: lowercase letters, digits and hyphens")
    p.add_argument(
        "--template",
        help="A template's ID, or for a container an image such as local:vztmpl/debian-12.tar.zst",
    )
    p.add_argument(
        "--iso",
        help="Instead of a template: an ISO such as local:iso/debian-12.iso. Makes a new, empty virtual machine that starts from it; needs --disk",
    )
    p.add_argument(
        "--ostype",
        help="With --iso: l26 for Linux (default), win11, win10, w2k22, w2k25, other. A Windows type gets UEFI, and Windows 11 a TPM",
    )
    p.add_argument(
        "--drivers",
        help="With --iso for Windows: the virtio-win driver ISO as a second CD drive. With it the disk and network are VirtIO; without it SATA and e1000, which Windows installs on unaided",
    )
    p.add_argument("--container", action="store_true", help="Create a container, not a virtual machine")
    p.add_argument(
        "--unattend",
        help="With --iso: an ISO holding an answer file, as a further CD drive, for an install nobody has to click through",
    )
    p.add_argument("--node", help="Node for a guest made from an image or ISO, if there are several")
    p.add_argument("--cores", type=int, required=True)
    p.add_argument("--memory", type=int, required=True, help="In megabytes")
    p.add_argument("--disk", type=int, help="Disk size in gigabytes: the new disk with --iso, otherwise grow the first disk to it")
    p.add_argument("--ssh-key", help="File with one public key to allow in the guest")
    p.add_argument("--user", help="Cloud-init user of a virtual machine")
    p.add_argument("--no-start", action="store_true")
    p.add_argument(
        "--register",
        action="store_true",
        help="Also register it with Allmachine as a machine, with agent commands and the terminal on",
    )
    for name, text in (
        ("start", "Start"),
        ("shutdown", "Shut down cleanly"),
        ("stop", "Stop at once, like pulling the plug"),
        ("reboot", "Restart"),
    ):
        sub.add_parser(name, help=text).add_argument("id", type=int)
    p = sub.add_parser("resize", help="Change cores or memory, or grow the first disk")
    p.add_argument("id", type=int)
    p.add_argument("--cores", type=int)
    p.add_argument("--memory", type=int, help="In megabytes")
    p.add_argument("--disk", type=int, help="In gigabytes. Disks only grow")
    sub.add_parser("snapshots", help="List a guest's snapshots").add_argument("id", type=int)
    p = sub.add_parser("snapshot", help="Take a snapshot")
    p.add_argument("id", type=int)
    p.add_argument("name")
    p.add_argument("--description")
    for name, text in (
        ("rollback", "Go back to a snapshot. Changes since then are lost"),
        ("unsnapshot", "Remove a snapshot"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("id", type=int)
        p.add_argument("name")
    sub.add_parser("backup", help="Back up to the backup storage").add_argument("id", type=int)
    sub.add_parser("backups", help="List a guest's backups").add_argument("id", type=int)
    p = sub.add_parser("delete", help="Delete a guest and its disks for good")
    p.add_argument("id", type=int)
    p.add_argument("--confirm", required=True, metavar="NAME", help="The guest's name")
    p = sub.add_parser(
        "register",
        help="Register a guest with Allmachine as a machine, so agents can run commands in it",
    )
    p.add_argument("id", type=int)
    p.add_argument("--user", help="Linux user in the guest to register as (default ubuntu)")
    p.add_argument(
        "--command",
        action="store_true",
        help="Only print the one-use command to run inside the guest",
    )
    p = sub.add_parser(
        "upload",
        help="Put a small ISO, such as an answer file, on a storage, where this desktop has full control",
    )
    p.add_argument("file")
    p.add_argument("--storage", required=True, help="Such as local")
    p.add_argument("--name", help="File name on the storage (default: the file's own)")
    p.add_argument("--node")
    p = sub.add_parser(
        "api",
        help="Call any Proxmox API path, where this desktop has full control",
        description="One call to the Proxmox API as it is, for example: allmachine vm api GET /nodes/pve/qemu/100/config, or allmachine vm api PUT /nodes/pve/qemu/100/config cores=4 onboot=1. The reply is printed as JSON. Paths under /access are not reachable.",
    )
    p.add_argument("method", choices=("GET", "POST", "PUT", "DELETE"))
    p.add_argument("path", help="Such as /nodes/pve/qemu/100/config")
    p.add_argument("params", nargs="*", metavar="NAME=VALUE", help="Repeat a name to send a list")
    p.add_argument("--wait", action="store_true", help="Wait for the task the call starts")
    return top


def registration(result):
    if not result:
        return
    if result.get("registered"):
        print(f"Registered with Allmachine as {result['machine']}. It appears under Machines once its client connects.")
    else:
        print(result.get("note", ""))
        print(result.get("command", ""))


def main():
    args = parser().parse_args()
    action = args.action
    body = dict(op=action, host=args.host)
    if hasattr(args, "id"):
        body["id"] = args.id
    if action == "create":
        if bool(args.template) == bool(args.iso):
            raise SystemExit("Give either --template or --iso.")
        template = args.template
        if template and template.isdigit():
            template = int(template)
        body.update(
            iso=args.iso,
            ostype=args.ostype,
            drivers=args.drivers,
            unattend=args.unattend,
            kind="ct" if args.container else "vm",
            name=args.name,
            template=template,
            node=args.node,
            cores=args.cores,
            memory=args.memory,
            disk=args.disk,
            user=args.user,
            start=not args.no_start,
            register=args.register,
        )
        if args.ssh_key:
            try:
                with open(args.ssh_key, encoding="utf-8") as source:
                    body["ssh_key"] = source.read(16384).strip()
            except OSError as exc:
                raise SystemExit(f"Cannot read {args.ssh_key}: {exc.strerror}") from None
    elif action == "resize":
        body.update(cores=args.cores, memory=args.memory, disk=args.disk)
    elif action in ("snapshot", "rollback", "unsnapshot"):
        body["name"] = args.name
        if action == "snapshot":
            body["description"] = args.description
    elif action == "delete":
        body["confirm"] = args.confirm
    elif action == "upload":
        import base64
        import os

        try:
            with open(args.file, "rb") as source:
                data = source.read(3 * 1024 * 1024)
        except OSError as exc:
            raise SystemExit(f"Cannot read {args.file}: {exc.strerror}") from None
        body.update(
            storage=args.storage,
            name=args.name or os.path.basename(args.file),
            node=args.node,
            data=base64.b64encode(data).decode(),
        )
    elif action == "api":
        params = {}
        for item in args.params:
            name, found, value = item.partition("=")
            if not found:
                raise SystemExit(f"Write parameters as NAME=VALUE, not {item}.")
            if name in params:
                params[name] = [*([params[name]] if not isinstance(params[name], list) else params[name]), value]
            else:
                params[name] = value
        body.update(method=args.method, path=args.path, params=params, wait=args.wait)
        print(json.dumps(ask(body).get("data"), indent=2, sort_keys=True))
        return 0
    elif action == "register":
        body["user"] = args.user
        if args.command:
            body["deliver"] = "command"
    body = {k: v for k, v in body.items() if v is not None}
    data = ask(body)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    if action == "hosts":
        table(
            [dict(h, may=", ".join(h["permissions"])) for h in data["hosts"]],
            (("name", "HOST"), ("url", "ADDRESS"), ("may", "THIS DESKTOP MAY")),
        )
    elif action == "status":
        print("Proxmox", data.get("version") or "")
        table(
            [
                dict(
                    n,
                    state="online" if n["online"] else "offline",
                    cpu=f"{n['cpu']}% of {n['cores']}",
                    memory=f"{n['memory_used']} / {n['memory']} MB",
                    disk=f"{n['disk_used']} / {n['disk']} GB",
                    up=age(n["uptime"]),
                )
                for n in data["nodes"]
            ],
            (("node", "NODE"), ("state", "STATE"), ("cpu", "CPU"), ("memory", "MEMORY"), ("disk", "DISK"), ("up", "UP")),
        )
        print()
        table(
            [
                dict(s, use=f"{s['used']} / {s['size']} GB", state="ok" if s["online"] else "unavailable")
                for s in data["storage"]
            ],
            (("storage", "STORAGE"), ("node", "NODE"), ("use", "USED"), ("content", "HOLDS"), ("state", "STATE")),
        )
        if data.get("note"):
            print("\n" + data["note"])
        limits = data["limits"]
        print(
            f"\nLimits for guests created here: {limits['guests']} guests, each up to "
            f"{limits['cores']} cores, {limits['memory']} MB memory and {limits['disk']} GB disk."
        )
    elif action == "list":
        guests = [g for g in data["guests"] if args.all or not g["template"]]
        table([guest_line(g) for g in sorted(guests, key=lambda g: g["id"])], GUEST)
    elif action == "templates":
        print("Templates to clone (use the ID with --template):")
        table([guest_line(g) for g in data["templates"]], GUEST[:4] + GUEST[5:8])
        if data["container_images"]:
            print("\nContainer images (use with --container --template IMAGE):")
            table(data["container_images"], (("node", "NODE"), ("image", "IMAGE")))
        if data.get("isos"):
            print("\nISOs (use with --iso ISO --disk GB for a new, empty virtual machine):")
            table(
                [dict(i, size=f"{i['size']} GB") for i in data["isos"]],
                (("node", "NODE"), ("image", "ISO"), ("size", "SIZE")),
            )
    elif action in ("info", "create", "resize", "register"):
        table([guest_line(data)], GUEST)
        if data.get("addresses"):
            print("Addresses:", ", ".join(data["addresses"]))
        registration(data.get("registration"))
    elif action == "snapshots":
        table(
            [dict(s, when=time.strftime("%Y-%m-%d %H:%M", time.localtime(s["time"])) if s["time"] else "-") for s in data["snapshots"]],
            (("name", "NAME"), ("when", "TAKEN"), ("description", "DESCRIPTION")),
        )
    elif action == "backups":
        table(
            [dict(b, when=time.strftime("%Y-%m-%d %H:%M", time.localtime(b["time"])), size=f"{b['size']} GB") for b in data["backups"]],
            (("file", "FILE"), ("when", "TAKEN"), ("size", "SIZE")),
        )
    elif action == "upload":
        print("Uploaded as", data["image"])
    else:
        print("Done:", data.get("done", action), data.get("name") or "", f"(guest {data.get('id')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
