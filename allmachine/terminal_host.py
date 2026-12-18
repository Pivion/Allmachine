"""Run one Terminado session on an inherited socket, with no listener."""

import asyncio
import os
import pwd
import socket
import sys


async def serve_terminal(fd):
    from terminado import TermSocket, UniqueTermManager
    from tornado.httpserver import HTTPServer
    from tornado.iostream import IOStream
    from tornado.web import Application

    stream = socket.socket(fileno=fd)
    if stream.family != socket.AF_UNIX or os.geteuid() == 0:
        raise ValueError("A local socket and a non-root account are required.")
    account = pwd.getpwuid(os.getuid())
    manager = UniqueTermManager(
        shell_command=[account.pw_shell or "/bin/sh", "-l"], max_terminals=1
    )
    finished = asyncio.Event()

    class Session(TermSocket):
        def on_close(self):
            try:
                super().on_close()
            finally:
                finished.set()

    app = Application(
        [("/terminal", Session, {"term_manager": manager})],
        websocket_max_message_size=65536,
    )
    server = HTTPServer(app)
    try:
        server.handle_stream(IOStream(stream), ("127.0.0.1", 0))
        await finished.wait()
    finally:
        server.stop()
        await manager.shutdown()


if __name__ == "__main__":
    asyncio.run(serve_terminal(int(sys.argv[1])))
