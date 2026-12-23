#!/usr/bin/python3 -I
"""Send the user a message, from a cloud desktop that was allowed to.

The request goes over this desktop's own channel to the dashboard, which holds
the token of the Gotify server and decides whether this desktop may.
"""

import argparse
import json
import socket

SOCKET = "/run/allmachine-admin/admin.sock"


def main():
    parser = argparse.ArgumentParser(
        prog="allmachine notify",
        description="Send the user a message on their phone, through Gotify. For what they wait for "
        "or have to decide, such as the end of long work. An administrator allows it for each desktop.",
    )
    parser.add_argument("text", help="Up to 1000 characters of plain text")
    parser.add_argument("--title", default="", help="One line, up to 80 characters")
    parser.add_argument("--priority", choices=("low", "normal", "high"), default="normal")
    args = parser.parse_args()
    body = dict(text=args.text, title=args.title, priority=args.priority)
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(30)
            conn.connect(SOCKET)
            conn.sendall(json.dumps(dict(op="notify", body=body)).encode() + b"\n")
            reply = json.loads(conn.makefile("rb").readline(65536))
    except (OSError, ValueError):
        raise SystemExit("The dashboard did not answer.") from None
    data = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(data, dict) or reply.get("status") != 200:
        raise SystemExit(str((data or {}).get("error") or "The message was not sent.")[:500])
    print(f"Sent. {data['left']} more within this hour.")


if __name__ == "__main__":
    main()
