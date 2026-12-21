import os
import socket
from pathlib import Path

role = os.environ.get("ALLMACHINE_ROLE", "")
manager = Path("/config/run/control/manager.sock")
if role not in ("desktop", "dashboard") and Path("/config").is_dir() and Path(
    "/var/run/docker.sock"
).is_socket():
    # The manager of a single-container installation has no network.
    if not manager.is_socket():
        raise SystemExit(1)
else:
    desktop = role == "desktop"
    ports = [8080] if desktop else [8790]
    if not desktop and os.environ.get("LAN_IP"):
        ports.append(8791)
    for port in ports:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
