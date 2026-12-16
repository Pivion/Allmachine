import os
import socket

ports = [8080, 8790]
if os.environ.get("LAN_IP"):
    ports.append(8791)
for port in ports:
    with socket.create_connection(("127.0.0.1", port), timeout=2):
        pass
