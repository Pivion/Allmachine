import os
import socket

desktop = os.environ.get("ALLMACHINE_ROLE") == "desktop"
ports = [8080] if desktop else [8790]
if not desktop and os.environ.get("LAN_IP"):
    ports.append(8791)
for port in ports:
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        pass
