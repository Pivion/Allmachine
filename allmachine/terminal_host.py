"""Run one Terminado session on an inherited socket, with no listener.

On Linux the socket arrives as an open file descriptor, named on the command
line. Windows cannot hand one over that way: there the parent shares the
socket with this process and sends the handle's description on standard
input, and the command line says "share" in place of a number.
"""

import asyncio
import os
import socket
import sys

WINDOWS = os.name == "nt"


def inherited(argument):
    """The one connected socket this process was started to serve."""
    if WINDOWS:
        data = sys.stdin.buffer.read(4096)
        return socket.fromshare(data)
    stream = socket.socket(fileno=int(argument))
    if stream.family != socket.AF_UNIX or os.geteuid() == 0:
        raise ValueError("A local socket and a non-root account are required.")
    return stream


def shell():
    """What a person at this computer would get in a terminal."""
    if WINDOWS:
        return ["powershell.exe", "-NoLogo"]
    import pwd

    return [pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh", "-l"]


async def serve_terminal(argument):
    from terminado import TermSocket, UniqueTermManager
    from tornado.httpserver import HTTPServer
    from tornado.iostream import IOStream
    from tornado.web import Application

    stream = inherited(argument)
    manager = UniqueTermManager(shell_command=shell(), max_terminals=1)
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
        if WINDOWS:
            # Ending this process does not end the shell it started. Take the
            # whole tree down, this process last.
            import subprocess

            subprocess.run(
                ["taskkill", "/PID", str(os.getpid()), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        await manager.shutdown()


if __name__ == "__main__":
    asyncio.run(serve_terminal(sys.argv[1]))
