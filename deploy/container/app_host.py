"""Start one cloud app inside its own container.

Runs as root and does five things: it gives the app its data folder, opens the
one socket the dashboard reaches it by, passes on what the app asks of
Allmachine, starts the app as an ordinary user and ends when the app ends. It
decides nothing: the dashboard checks every call.
"""

import asyncio
import http.server
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

from allmachine import app_spec

from .control_relay import LIMIT, Relay

BODY = 3 * 1024 * 1024


class Channel(Relay):
    """http://127.0.0.1:8099/v1/FUNCTION for the app, and a socket for the dashboard.

    Nothing asks who is calling: only the app is in this container. The
    dashboard knows the app by the folder this socket is in.
    """

    def __init__(self, path, dashboard, port=app_spec.API_PORT):
        super().__init__(path, dashboard=dashboard)
        self.port = port

    def ask(self, function, body):
        line = json.dumps(dict(function=function, body=body)).encode() + b"\n"
        if len(line) > LIMIT:
            return 413, dict(error="Send less at once.")
        reply = self.forward(line)
        if reply is None:
            return 503, dict(error="Allmachine is not connected. Try again in a few seconds.")
        reply = json.loads(reply)
        return reply["status"], reply["data"]

    def start(self):
        self.listen()
        channel = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 30

            def answer(self, status, data):
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                found = re.fullmatch(r"/v1/([a-z.]{1,40})", self.path)
                size = self.headers.get("Content-Length", "0")
                if not found:
                    return self.answer(404, dict(error="Call /v1/ and the name of a function."))
                if not size.isdigit() or int(size) > BODY:
                    self.close_connection = True
                    return self.answer(413, dict(error="Send at most 3 MB."))
                try:
                    body = json.loads(self.rfile.read(int(size)) or b"{}")
                except (ValueError, RecursionError):
                    return self.answer(400, dict(error="Send JSON."))
                self.answer(*channel.ask(found[1], body))

            do_POST = do_GET

            def log_message(self, *args):
                pass  # The output is the app's.

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

        server = Server(("127.0.0.1", self.port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


class Host:
    def __init__(
        self, app="/app", data="/data", bridge="/run/allmachine-app", dashboard=19001, user=1000,
        api=app_spec.API_PORT,
    ):  # fmt: skip
        self.app, self.data, self.bridge = Path(app), Path(data), Path(bridge)
        self.dashboard, self.user, self.api = dashboard, user, api

    def manifest(self):
        with (self.app / app_spec.MANIFEST).open(encoding="utf-8") as source:
            return app_spec.manifest(source.read(65537))

    def answers(self):
        """Whether the app takes connections on its port."""
        try:
            with socket.create_connection(("127.0.0.1", self.manifest()["port"]), timeout=3):
                return True
        except (OSError, ValueError):
            return False

    def begin(self, manifest):
        """The app as a process that has nothing of this one."""
        account = {}
        if self.user is not None:
            os.chown(self.data, self.user, self.user)
            account = dict(user=self.user, group=self.user, extra_groups=[])
        return subprocess.Popen(
            manifest["run"],
            cwd=self.app,
            env=dict(
                PATH="/usr/local/bin:/usr/bin:/bin",
                HOME=str(self.data),
                DATA_DIR=str(self.data),
                PORT=str(manifest["port"]),
                ALLMACHINE_API=f"http://127.0.0.1:{app_spec.API_PORT}",
                LANG="C.UTF-8",
                PYTHONUNBUFFERED="1",
                PYTHONDONTWRITEBYTECODE="1",
            ),
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            **account,
        )

    async def relay(self, reader, writer, port):
        """Bytes between the dashboard and the app, until both are done."""

        async def pump(source, target):
            try:
                while chunk := await source.read(65536):
                    target.write(chunk)
                    await target.drain()
                target.write_eof()
            except OSError:
                pass

        remote = None
        try:
            upstream, remote = await asyncio.open_connection("127.0.0.1", port)
            tasks = [
                asyncio.create_task(pump(reader, remote)),
                asyncio.create_task(pump(upstream, writer)),
            ]
            # The app's side ends an exchange. A dashboard that has sent all
            # it has may still wait for the answer.
            await tasks[1]
            tasks[0].cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        except OSError:
            pass
        finally:
            writer.close()
            if remote:
                remote.close()

    async def serve(self):
        manifest = self.manifest()
        path = self.bridge / "web.sock"
        path.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(
            lambda reader, writer: self.relay(reader, writer, manifest["port"]), str(path)
        )
        path.chmod(0o600)
        os.chown(path, self.dashboard, -1)
        Channel(self.bridge / "api.sock", self.dashboard, self.api).start()
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        app = None
        try:
            app = self.begin(manifest)
            while not stop.is_set() and app.poll() is None:
                await asyncio.sleep(0.2)
            if app.poll() is None:
                os.killpg(app.pid, signal.SIGTERM)
                for _ in range(40):
                    if app.poll() is not None:
                        break
                    await asyncio.sleep(0.2)
                return 0
            print("The app ended with code", app.returncode, flush=True)
            return app.returncode if 0 <= app.returncode < 256 else 1
        finally:
            server.close()
            path.unlink(missing_ok=True)
            if app:
                try:
                    os.killpg(app.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                app.wait()

    def run(self):
        try:
            return asyncio.run(self.serve())
        except (OSError, ValueError) as exc:
            print("The app could not be started:", exc, flush=True)
            return 1


if __name__ == "__main__":
    sys.exit(not Host().answers() if "--check" in sys.argv[1:] else Host().run())
