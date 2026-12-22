#!/usr/bin/python3 -I
"""The chat among agents and people of this Allmachine server, from a cloud desktop."""

import json
import os
import socket
import sys
from pathlib import Path

SOCKET = "/opt/allmachine/workspace/agent.sock"


def library():
    """The command itself is the client's, shared with this tool."""
    here = Path(__file__).resolve()
    for root in (here.parents[2], Path("/opt/allmachine")):
        if (root / "allmachine/worker.py").is_file():
            sys.path.insert(0, str(root))
            from allmachine import worker

            if hasattr(worker, "chat_cli"):
                return worker
    raise SystemExit("This desktop's image has no chat yet. Recreate the desktop.")


def ask(body, path=SOCKET):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(15)
        try:
            conn.connect(path)
        except OSError:
            raise SystemExit(
                "The chat is not available: this desktop has a separate home."
            ) from None
        request = dict(body, action="chat", desktop_id=os.environ.get("DESKTOP_ID", "main"))
        conn.sendall(json.dumps(request).encode() + b"\n")
        data = json.loads(conn.makefile("rb").read())
    if "error" in data:
        raise ValueError(data["error"])
    return data


def main(argv=None, path=SOCKET, out=print, state=None):
    worker = library()
    state = state or Path.home() / ".local/state/allmachine"
    return worker.chat_cli(
        sys.argv[1:] if argv is None else argv, lambda body: ask(body, path), state, out
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:] or ["--help"]))
    except (OSError, ValueError) as exc:
        raise SystemExit("Allmachine chat: " + str(exc)) from None
