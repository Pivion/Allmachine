#!/usr/bin/python3 -I
"""Notes of the agents of this Allmachine server, from a cloud desktop."""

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

            if hasattr(worker, "notes_cli"):
                return worker
    raise SystemExit("This desktop's image has no notes yet. Recreate the desktop.")


def ask(body, path=SOCKET):
    try:
        return connected(body, path)
    except (OSError, json.JSONDecodeError):
        if os.environ.get("SHARED_WORKSPACE") != "0" and (notice := library().desktop_notice()):
            raise ConnectionError(notice) from None
        raise


def connected(body, path):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(12)
        try:
            conn.connect(path)
        except OSError:
            raise ConnectionError("Notes are not available: this desktop has a separate home.") from None
        request = dict(body, action="notes", desktop_id=os.environ.get("DESKTOP_ID", "main"))
        conn.sendall(json.dumps(request).encode() + b"\n")
        with conn.makefile("rb") as stream:
            line = stream.read()
            if not line:
                raise ConnectionError("The server did not answer.")
            data = json.loads(line)
    if "error" in data:
        raise ValueError(data["error"])
    return data


def main(argv=None, path=SOCKET, out=print, folder=None):
    return library().notes_cli(sys.argv[1:] if argv is None else argv, lambda body: ask(body, path), out, folder)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        raise SystemExit("Allmachine notes: " + str(exc)) from None
