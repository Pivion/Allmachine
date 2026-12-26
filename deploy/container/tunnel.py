#!/usr/bin/python3 -I
"""Port tunnels between this cloud desktop and registered computers.

A tunnel lasts as long as the command that opened it: stop the command and
the tunnel is gone. Both ends only use 127.0.0.1, and a computer is reached
only on the ports its owner allowed there.
"""

import argparse
import os
import socket
import sys
import threading
from pathlib import Path

SOCKET = "/opt/allmachine/workspace/tunnel.sock"


def library():
    """The tunnel code is the client's own, shared with this tool."""
    here = Path(__file__).resolve()
    for root in (here.parents[2], Path("/opt/allmachine")):
        if (root / "allmachine/worker.py").is_file():
            sys.path.insert(0, str(root))
            from allmachine import worker

            return worker
    raise SystemExit("This desktop's image has no port tunnels yet. Recreate the desktop.")


class Channel:
    def __init__(self, path=SOCKET):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(12)
        try:
            self.sock.connect(path)
        except OSError:
            self.sock.close()
            if os.environ.get("SHARED_WORKSPACE") != "0" and (notice := library().desktop_notice()):
                raise SystemExit(notice) from None
            raise SystemExit(
                "Port tunnels are not available: this desktop has a separate home, or the server is older."
            ) from None
        self.sock.settimeout(None)
        self.stream = self.sock.makefile("rb")
        self.lock = threading.Lock()

    def send(self, frame):
        with self.lock:
            self.sock.sendall(len(frame).to_bytes(4, "big") + frame)

    def receive(self):
        head = self.stream.read(4)
        if len(head) < 4:
            return None
        frame = self.stream.read(int.from_bytes(head, "big"))
        return frame if len(frame) >= 5 else None


def ranges(items):
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in items) or "none"


def main(argv=None, path=SOCKET, out=print):
    parser = argparse.ArgumentParser(
        prog="allmachine tunnel",
        description="Reach a port of a registered computer from this desktop, offer one of "
        "this desktop's ports to a computer, or join two computers. A tunnel stays open until "
        "this command is stopped; run it in the background to keep working.",
        epilog="Only ports a computer publishes can be reached. When one is refused, its owner has "
        "to publish it under Port tunnels in the client. Port 8080 is in use in every cloud desktop: "
        "use --local for another. A tunnel between two computers that should stay is set on the "
        "computer that uses the port, not here.",
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="Computers that allow tunnels, what they publish, and open tunnels")
    opened = actions.add_parser("open", help="Make a computer's published port appear on 127.0.0.1 here")
    opened.add_argument("machine")
    opened.add_argument("port", type=int, help="The public port the computer publishes it under")
    opened.add_argument("--local", type=int, default=0, help="Port to use here; the same by default")
    share = actions.add_parser("share", help="Make a port of this desktop appear on a computer")
    share.add_argument("port", type=int)
    share.add_argument("machine")
    share.add_argument("--remote", type=int, default=0, help="Port to use there; the same by default")
    link = actions.add_parser("link", help="Make one computer's port appear on another computer")
    link.add_argument("machine")
    link.add_argument("port", type=int)
    link.add_argument("to")
    link.add_argument("--remote", type=int, default=0, help="Port to use there; the same by default")
    for item in (opened, share, link):
        item.add_argument("--udp", action="store_true", help="UDP instead of TCP")
    args = parser.parse_args(argv)
    worker = library()
    channel = Channel(path)
    request = dict(op=args.action, desktop_id=os.environ.get("DESKTOP_ID", "main"))
    if args.action != "list":
        request.update(
            proto="udp" if args.udp else "tcp",
            port=args.port,
            machine=args.machine,
            other=getattr(args, "local", 0) or getattr(args, "remote", 0),
            to=getattr(args, "to", None),
        )
    channel.send(worker.tunnel_frame(worker.TUNNEL_CONTROL, 0, request))

    def permits(proto, port):
        # This desktop listens for a tunnel it opened, and is reached only on
        # the one port it shared.
        if proto == "listen":
            return args.action == "open"
        return args.action == "share" and proto == request["proto"] and port == args.port

    end = worker.TunnelEnd(channel.send, permits)
    try:
        while True:
            frame = channel.receive()
            if frame is None:
                raise SystemExit(worker.desktop_notice() or "The server closed the connection.")
            message = end.feed(frame)
            if not isinstance(message, dict):
                continue
            if "error" in message:
                raise SystemExit(message["error"])
            if args.action == "list" and "machines" in message:
                if not message["machines"]:
                    out("No connected computer allows port tunnels.")
                for item in message["machines"]:
                    out(f"{item['name']}: publishes {item.get('offered') or ranges(item['ports'])}")
                for item in message.get("catalog", []):
                    if item["name"]:
                        shown = str(item["public"]) + ("/udp" if item["proto"] == "udp" else "")
                        out(f"  {item['machine']}:{shown} is {item['name']}")
                for item in message["tunnels"]:
                    out(
                        f"open: {item['source']}:{item['port']} -> {item['target']}:{item['local']} "
                        f"({item['proto']}, {item['connections']} in use, "
                        + ("kept by " if item.get("lasting") else "by ") + f"{item['by']})"
                    )
                return 0
            if "opened" in message:
                proto, port = message["proto"], message["port"]
                if args.action == "open":
                    out(f"Open: 127.0.0.1:{port} here reaches port {args.port} on {args.machine} ({proto}).")
                elif args.action == "share":
                    out(f"Open: 127.0.0.1:{port} on {args.machine} reaches port {args.port} here ({proto}).")
                else:
                    out(f"Open: 127.0.0.1:{port} on {args.to} reaches port {args.port} on {args.machine} ({proto}).")
                out("Stop this command to close the tunnel.")
                sys.stdout.flush()
            if "closed" in message:
                raise SystemExit("The tunnel was closed. " + str(message.get("reason", "")))
    except KeyboardInterrupt:
        return 0
    finally:
        end.close()
        channel.sock.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        raise SystemExit("Port tunnel failed. " + str(exc)) from None
