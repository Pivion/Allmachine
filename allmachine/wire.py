"""WebSocket connections that this server opens to other systems."""

import threading

from websockets.sync.client import ClientConnection, connect


class Connection(ClientConnection):
    """Writes its opening request before anything is read.

    Over TLS on a fast network the reader otherwise takes the session tickets
    at the moment the request is written, and about one connection in two
    hundred never gets its answer. folder_connection() in client.py does the
    same for the clients.
    """

    def __init__(self, *args, **kwargs):
        self.asked = threading.Event()
        super().__init__(*args, **kwargs)

    def send_data(self):
        try:
            super().send_data()
        finally:
            self.asked.set()

    def recv_events(self):
        self.asked.wait(8)
        super().recv_events()


def dial(uri, **options):
    return connect(uri, create_connection=Connection, open_timeout=10, close_timeout=2, **options)
