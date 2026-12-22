"""Port tunnels end to end: real sockets on both ends, through the real broker.

Two registered computers are stood in for by the client's own tunnel end fed
from a stand-in WebSocket; the cloud desktop side is the real command over a
real Unix socket.
"""

import asyncio
import importlib.util
import json
import os
import socket
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.websockets import WebSocketDisconnect

from allmachine import tunnels, worker

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tunnel_tool", ROOT / "deploy/container/tunnel.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

SITE = types.SimpleNamespace(secure=True, origin="https://server.test")


class Sites:
    def __init__(self):
        self.general = dict(
            tunnel_access="admin", agent_commands=True,
            desktop_access="operator", command_access="operator",
        )

    def resolve(self, ws):
        return SITE


class Socket:
    """What the broker sees of a computer's WebSocket."""

    def __init__(self):
        self.headers = types.SimpleNamespace(getlist=lambda name: [SITE.origin])
        self.inbox = asyncio.Queue()
        self.sent = []
        self.frames = None
        self.closed = False

    async def accept(self):
        pass

    async def receive(self):
        item = await self.inbox.get()
        if item is None:
            raise WebSocketDisconnect()
        return item

    async def send_text(self, text):
        self.sent.append(text)

    async def send_bytes(self, data):
        # What a client's connection to the server accepts in one message.
        assert len(data) <= 65536, len(data)
        self.frames(data)

    async def close(self, code=1000):
        self.closed = True


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def echo_tcp(prefix=b""):
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return

            def talk(conn=conn):
                with conn:
                    while data := conn.recv(65536):
                        conn.sendall(prefix + data)

            threading.Thread(target=talk, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return server


def echo_udp():
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                data, peer = server.recvfrom(65535)
            except OSError:
                return
            server.sendto(b"echo:" + data, peer)

    threading.Thread(target=serve, daemon=True).start()
    return server


class PortTunnels(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "tunnel.sock"
        self.sites = Sites()
        self.broker = tunnels.Tunnels(self.sites, types.SimpleNamespace(machines={}))
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_loop)
        patcher = patch.object(tunnels.registry, "authorized", lambda record, auth: auth == "Bearer key")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run_async(tunnels.listen(self.broker, self.path, os.getuid(), os.getgid()))
        self.commands = []

    def stop_loop(self):
        async def cancel():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        self.run_async(cancel())
        self.loop.call_soon_threadsafe(self.loop.stop)
        thread.join(5) if (thread := self.thread) else None
        self.loop.close()

    def run_async(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def computer(self, name, ports="", key="key"):
        """A registered computer with the client's tunnel end."""
        ranges = worker.tunnel_ports(ports)
        ws = Socket()

        def to_server(frame):
            self.loop.call_soon_threadsafe(ws.inbox.put_nowait, dict(bytes=frame))

        end = worker.TunnelEnd(
            to_server, lambda proto, port: proto == "listen" or worker.tunnel_permits(ranges, port)
        )
        ws.frames = end.feed
        self.loop.call_soon_threadsafe(
            ws.inbox.put_nowait, dict(text=json.dumps(dict(machine=name, key=key, ports=ranges)))
        )
        asyncio.run_coroutine_threadsafe(self.broker.machine(ws), self.loop)
        self.wait(lambda: ws.sent == ["ready"] or ws.closed)
        self.addCleanup(end.close)
        return ws, end

    def wait(self, check, seconds=5):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if check():
                return True
            time.sleep(0.02)
        return False

    def command(self, *argv):
        """The desktop's command in a thread. Returns what it printed and how it ended."""
        lines, result = [], {}

        def run():
            try:
                result["code"] = tool.main(list(argv), str(self.path), lines.append)
            except SystemExit as exc:
                result["code"] = exc.code
            except OSError as exc:
                result["code"] = str(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.commands.append(thread)
        return lines, result

    def opened(self, lines, result):
        self.assertTrue(self.wait(lambda: len(lines) >= 2 or result), (lines, result))
        self.assertFalse(result, result)
        return lines[0]

    def test_a_computers_port_is_reached_from_the_desktop(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, local = server.getsockname()[1], free_port()
        self.computer("alpha", str(port))
        lines, result = self.command("open", "alpha", str(port), "--local", str(local))
        self.assertIn(f"127.0.0.1:{local} here reaches port {port} on alpha", self.opened(lines, result))
        big = os.urandom(3 * 1024 * 1024)  # more than one window, both ways
        with socket.create_connection(("127.0.0.1", local), 5) as conn:
            conn.settimeout(20)
            threading.Thread(target=conn.sendall, args=(big,), daemon=True).start()
            got = bytearray()
            while len(got) < len(big):
                got += conn.recv(65536)
        self.assertEqual(bytes(got), big)
        # A second connection, and the end of one is passed on in both directions.
        with socket.create_connection(("127.0.0.1", local), 5) as conn:
            conn.settimeout(5)
            conn.sendall(b"again")
            self.assertEqual(conn.recv(100), b"again")
            conn.shutdown(socket.SHUT_WR)
            self.assertEqual(conn.recv(100), b"")
        listed, done = self.command("list")
        self.assertTrue(self.wait(lambda: "code" in done))
        self.assertIn(f"alpha: ports {port}", listed)
        self.assertTrue(any(line.startswith(f"open: alpha:{port} -> main:{local}") for line in listed), listed)

    def test_only_the_ports_the_computer_allows_can_be_reached(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        ws, end = self.computer("alpha", "1000-1010")
        lines, result = self.command("open", "alpha", str(port), "--local", str(free_port()))
        self.assertTrue(self.wait(lambda: result))
        self.assertIn(f"Port {port} is not allowed on alpha. Allowed there: 1000-1010.", str(result["code"]))
        # A server that asked anyway is refused by the computer itself.
        refused = []
        end.send_frame = refused.append
        end.feed(worker.tunnel_frame(worker.TUNNEL_OPEN, 2, dict(proto="tcp", port=port)))
        self.assertEqual(worker.tunnel_parse(refused[0])[:2], (worker.TUNNEL_CLOSE, 2))
        self.assertEqual(end.streams, {})

    def test_a_computer_must_be_registered_and_tunnels_switched_on(self):
        ws, _ = self.computer("alpha", "80", key="wrong")
        self.assertEqual(ws.sent, [])
        self.assertNotIn(("machine", "alpha"), self.broker.links)
        lines, result = self.command("open", "alpha", "80")
        self.assertTrue(self.wait(lambda: result))
        self.assertIn("alpha is not connected", str(result["code"]))
        self.sites.general["tunnel_access"] = "off"
        lines, result = self.command("list")
        self.assertTrue(self.wait(lambda: result))
        self.assertIn("switched off", str(result["code"]))
        ws, _ = self.computer("beta", "80")
        self.assertTrue(ws.closed)

    def test_a_desktop_port_is_offered_to_a_computer_and_ends_with_the_command(self):
        server = echo_tcp(b"desktop:")
        self.addCleanup(server.close)
        port, remote = server.getsockname()[1], free_port()
        self.computer("alpha")  # allows tunnels, names no ports of its own
        lines, result = self.command("share", str(port), "alpha", "--remote", str(remote))
        self.assertIn(f"127.0.0.1:{remote} on alpha reaches port {port} here", self.opened(lines, result))
        with socket.create_connection(("127.0.0.1", remote), 5) as conn:
            conn.settimeout(5)
            conn.sendall(b"hello")
            self.assertEqual(conn.recv(100), b"desktop:hello")
        # A large answer from a server that closes when it is done, like a download.
        big = os.urandom(5 * 1024 * 1024)
        source = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(source.close)

        def download():
            conn, _ = source.accept()
            with conn:
                conn.recv(100)
                conn.sendall(big)

        threading.Thread(target=download, daemon=True).start()
        again = free_port()
        more, state = self.command("share", str(source.getsockname()[1]), "alpha", "--remote", str(again))
        self.opened(more, state)
        with socket.create_connection(("127.0.0.1", again), 5) as conn:
            conn.settimeout(20)
            conn.sendall(b"GET")
            got = bytearray()
            while data := conn.recv(65536):
                got += data
        self.assertEqual(bytes(got), big)
        self.assertFalse(state, state)
        # Closed from the dashboard: the command ends and the computer stops listening.
        tunnel = next(t for t in self.broker.describe()["tunnels"] if t["local"] == remote)
        self.assertEqual((tunnel["source"], tunnel["target"], tunnel["local"]), ("main", "alpha", remote))
        self.assertTrue(self.run_async(self.broker.close(tunnel["id"])))
        self.assertTrue(self.wait(lambda: result))
        self.assertIn("Closed from the dashboard", str(result["code"]))

        def gone():
            try:
                socket.create_connection(("127.0.0.1", remote), 1).close()
                return False
            except OSError:
                return True

        self.assertTrue(self.wait(gone))

    def test_two_computers_are_joined_and_datagrams_pass(self):
        server = echo_udp()
        self.addCleanup(server.close)
        port, remote = server.getsockname()[1], free_port(socket.SOCK_DGRAM)
        self.computer("alpha", str(port))
        beta, _ = self.computer("beta")
        lines, result = self.command("link", "alpha", str(port), "beta", "--remote", str(remote), "--udp")
        self.assertIn(f"127.0.0.1:{remote} on beta reaches port {port} on alpha (udp)", self.opened(lines, result))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(5)
            for word in (b"one", b"two"):
                sock.sendto(word, ("127.0.0.1", remote))
                self.assertEqual(sock.recv(100), b"echo:" + word)
        # The computer that listens disconnects: the tunnel is gone with it.
        self.loop.call_soon_threadsafe(beta.inbox.put_nowait, None)
        self.assertTrue(self.wait(lambda: result))
        self.assertIn("beta disconnected", str(result["code"]))
        self.assertEqual(self.broker.describe()["tunnels"], [])

    def test_a_port_in_use_is_reported(self):
        busy = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(busy.close)
        self.computer("alpha", "80")
        lines, result = self.command("open", "alpha", "80", "--local", str(busy.getsockname()[1]))
        self.assertTrue(self.wait(lambda: result))
        self.assertIn("is in use on this computer", str(result["code"]))
        self.assertEqual(self.broker.tunnels, {})

    def test_port_lists_are_read_strictly(self):
        self.assertEqual(worker.tunnel_ports("8000-8100, 3000 5432"), [[3000, 3000], [5432, 5432], [8000, 8100]])
        self.assertEqual(worker.tunnel_ports(""), [])
        for bad in ("0", "70000", "90-80", "abc", "80-", "-80", "1.5"):
            with self.assertRaises(ValueError, msg=bad):
                worker.tunnel_ports(bad)
        self.assertFalse(worker.tunnel_permits([[80, 90]], "80"))
        self.assertFalse(worker.tunnel_permits([[80, 90]], True))


if __name__ == "__main__":
    unittest.main()
