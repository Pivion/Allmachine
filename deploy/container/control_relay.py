"""Carry this desktop's Allmachine control requests to the dashboard.

Runs as root beside the desktop session. It is of use only where an
administrator gave this desktop a control level or Proxmox permissions: the
dashboard connects to no other. The dashboard connects to a socket in this
desktop's private bridge folder; the desktop user's tool connects to a local
socket here. The relay passes one request line up and one reply line back.
It decides nothing: the dashboard checks every request against the level.
"""

import json
import os
import socket
import socketserver
import struct
import threading
from pathlib import Path

from allmachine.common import DEPLOYING, notice_active
from allmachine.desktop_spec import BRIDGE

LOCAL = Path("/run/allmachine-admin/admin.sock")
LIMIT = 4 * 1024 * 1024


class Relay:
    def __init__(
        self, upstream_path=None, local_path=LOCAL, uid=1000, gid=1000, dashboard=19001
    ):
        self.upstream_path = Path(upstream_path or BRIDGE / "control.sock")
        self.local_path = Path(local_path)
        self.uid, self.gid, self.dashboard = uid, gid, dashboard
        self.lock = threading.Lock()
        self.upstream = None

    def forward(self, line):
        """Send one request to the dashboard and return its reply line."""
        with self.lock:
            conn = self.upstream
            if conn is None:
                return None
            try:
                conn.sendall(line)
                reply = conn.makefile("rb").readline(LIMIT)
            except OSError:
                reply = b""
            if not reply.endswith(b"\n"):
                # The dashboard went away mid-request. It reconnects by itself.
                self.upstream = None
                conn.close()
                return None
            return reply

    def accept_dashboard(self, server):
        while True:
            conn, _ = server.accept()
            creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", creds)[1] != self.dashboard:
                conn.close()
                continue
            conn.settimeout(960)
            with self.lock:
                old, self.upstream = self.upstream, conn
            if old:
                old.close()

    def listen(self):
        """Open the socket the dashboard connects to."""
        self.upstream_path.unlink(missing_ok=True)
        upstream = socket.socket(socket.AF_UNIX)
        upstream.bind(str(self.upstream_path))
        self.upstream_path.chmod(0o600)
        os.chown(self.upstream_path, self.dashboard, self.dashboard)
        upstream.listen(4)
        threading.Thread(
            target=self.accept_dashboard, args=(upstream,), daemon=True
        ).start()

    def start(self):
        self.listen()
        relay = self

        class Client(socketserver.StreamRequestHandler):
            def handle(self):
                creds = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                if struct.unpack("3i", creds)[1] not in (0, relay.uid):
                    return
                line = self.rfile.readline(LIMIT)
                try:
                    json.loads(line)
                except ValueError:
                    line = b""
                reply = relay.forward(line) if line.endswith(b"\n") else None
                if reply is None:
                    deploying = notice_active(relay.upstream_path.parent / "deploying")
                    reply = (
                        json.dumps(
                            dict(
                                status=503,
                                deploying=deploying,
                                data=dict(
                                    error=DEPLOYING if deploying else "The dashboard is not connected to this desktop. An administrator has to give it a control level or Proxmox permissions first; right after that, try again in a few seconds."
                                ),
                            )
                        ).encode()
                        + b"\n"
                    )
                try:
                    self.wfile.write(reply)
                except OSError:
                    pass

        class Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True

        self.local_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        self.local_path.unlink(missing_ok=True)
        server = Server(str(self.local_path), Client)
        os.chown(self.local_path, -1, self.gid)
        self.local_path.chmod(0o660)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
