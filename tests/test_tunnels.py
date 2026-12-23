"""Port tunnels end to end: real sockets on both ends, through the real broker.

Two registered computers are stood in for by the client's own tunnel end fed
from a stand-in WebSocket; the cloud desktop side is the real command over a
real Unix socket.
"""

import asyncio
import importlib.util
import json
import os
import queue
import socket
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.websockets import WebSocketDisconnect

from allmachine import client, tunnels, worker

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
        self.wire = None
        self.deaf = False  # as when the other side stopped reading

    async def accept(self):
        pass

    async def receive(self):
        item = await self.inbox.get()
        if item is None:
            raise WebSocketDisconnect()
        return item

    async def send_text(self, text):
        self.sent.append(text)
        if self.wire:
            self.wire.inbox.put(text)

    async def send_bytes(self, data):
        # What a client's connection to the server accepts in one message.
        assert len(data) <= 65536, len(data)
        if self.deaf:
            await asyncio.sleep(60)
        self.frames(data)

    async def close(self, code=1000):
        self.closed = True
        if self.wire:
            self.wire.inbox.put(None)


class Wire:
    """What the real client sees of the same connection."""

    def __init__(self, loop, ws):
        self.loop, self.ws, self.inbox = loop, ws, queue.Queue()
        ws.wire, ws.frames = self, self.inbox.put

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.loop.call_soon_threadsafe(self.ws.inbox.put_nowait, None)

    def send(self, data):
        item = dict(text=data) if isinstance(data, str) else dict(bytes=data)
        self.loop.call_soon_threadsafe(self.ws.inbox.put_nowait, item)

    def recv(self, timeout=None):
        try:
            item = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError() from None
        if item is None:
            raise ConnectionError("closed")
        return item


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
        self.sockets = {}  # of the computers that run the client's code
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

    def client(self, name, settings, remote=False):
        """A registered computer running the client's real tunnel code."""
        folder = Path(self.folder.name) / name
        folder.mkdir(exist_ok=True)
        seen = dict(status=[], settings=[], notes=[])
        share = client.TunnelShare(
            worker.tunnel_config(settings),
            folder,
            seen["settings"].append,
            lambda catalog, uses: seen["status"].append((catalog, uses)),
        )
        machine = dict(
            server=SITE.origin, machine=name, token="key",
            managed=dict(grants=dict(remote_config=remote)),
        )

        def connect(origin, pem, endpoint):
            ws = self.sockets[name] = Socket()
            wire = Wire(self.loop, ws)
            asyncio.run_coroutine_threadsafe(self.broker.machine(ws), self.loop)
            return wire

        def serve():
            with patch.object(client, "folder_connection", connect), patch.object(
                client, "websocket_client", lambda: True
            ):
                share.serve(machine, None, seen["notes"].append)

        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(share.stop)
        self.assertTrue(self.wait(lambda: ("machine", name) in self.broker.links), seen)
        return share, seen, folder

    def answers(self, port, word=b"ping", expect=None):
        try:
            with socket.create_connection(("127.0.0.1", port), 2) as conn:
                conn.settimeout(3)
                conn.sendall(word)
                return conn.recv(100) == (expect or word)
        except OSError:
            return False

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
        self.assertIn(f"alpha: publishes {port}", listed)
        self.assertTrue(any(line.startswith(f"open: alpha:{port} -> main:{local}") for line in listed), listed)

    def test_only_the_ports_the_computer_allows_can_be_reached(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        ws, end = self.computer("alpha", "1000-1010")
        lines, result = self.command("open", "alpha", str(port), "--local", str(free_port()))
        self.assertTrue(self.wait(lambda: result))
        self.assertIn(f"Port {port} is not published on alpha. Published there: 1000-1010.", str(result["code"]))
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

    def test_a_temporary_machine_has_no_tunnels_whatever_its_client_asks(self):
        # Its own client never asks. The key alone must not be enough either.
        self.broker.queue.machines["guest"] = dict(name="Guest", expires=int(time.time()) + 3600)
        ws, _ = self.computer("guest", "80")
        self.assertEqual((ws.sent, ws.closed), ([], True))
        self.assertNotIn(("machine", "guest"), self.broker.links)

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

    def test_a_published_port_is_known_by_its_public_port(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public, local = server.getsockname()[1], 18000 + os.getpid() % 1000, free_port()
        self.client("alpha", dict(enabled=True, publish=[dict(port=port, public=public, name="web")]))
        lines, result = self.command("open", "alpha", str(public), "--local", str(local))
        self.assertIn(f"127.0.0.1:{local} here reaches port {public} on alpha", self.opened(lines, result))
        self.assertTrue(self.answers(local))
        # The port behind it is the computer's own business.
        if port != public:
            lines, result = self.command("open", "alpha", str(port), "--local", str(free_port()))
            self.assertTrue(self.wait(lambda: result))
            self.assertIn(f"Port {port} is not published on alpha. Published there: {public}.", str(result["code"]))
        listed, done = self.command("list")
        self.assertTrue(self.wait(lambda: "code" in done))
        self.assertIn(f"alpha: publishes {public}", listed)
        self.assertIn(f"  alpha:{public} is web", listed)

    def test_a_computer_takes_a_published_port_for_as_long_as_its_settings_say(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public, local = server.getsockname()[1], 19000 + os.getpid() % 1000, free_port()
        use = dict(machine="alpha", public=public, local=local)
        # The taking computer is there first: it waits for the port to be published.
        beta, seen, _ = self.client("beta", dict(enabled=True, use=[use]))
        self.assertTrue(self.wait(lambda: beta.uses and beta.uses[0]["state"] == "waiting"), beta.uses)
        self.assertFalse(self.answers(local))
        alpha, _, _ = self.client("alpha", dict(enabled=True, publish=[dict(port=port, public=public)]))
        self.assertTrue(self.wait(lambda: self.answers(local)))
        self.assertTrue(self.wait(lambda: beta.uses[0]["state"] == "open"), beta.uses)
        self.assertEqual(beta.catalog, [dict(machine="alpha", public=public, proto="tcp", name="")])
        self.assertIn("1 of 1 used ports open", beta.summary())
        tunnel = self.broker.describe()["tunnels"][0]
        self.assertTrue(tunnel["lasting"])
        # Not closed from the dashboard: it would only come back.
        self.assertFalse(self.run_async(self.broker.close(tunnel["id"])))
        # No longer published: gone on the taking computer, and back when published again.
        alpha.update(worker.tunnel_config(dict(enabled=True)))
        self.assertTrue(self.wait(lambda: not self.answers(local)))
        self.assertTrue(self.wait(lambda: beta.uses[0]["state"] == "waiting"))
        alpha.update(worker.tunnel_config(dict(enabled=True, publish=[dict(port=port, public=public)])))
        self.assertTrue(self.wait(lambda: self.answers(local)))
        # Unticked on the taking computer: gone for good.
        beta.update(worker.tunnel_config(dict(enabled=True)))
        self.assertTrue(self.wait(lambda: not self.answers(local)))
        self.assertTrue(self.wait(lambda: self.broker.describe()["tunnels"] == []))

    def test_a_local_port_that_was_busy_is_taken_once_it_is_free(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public = server.getsockname()[1], 21000 + os.getpid() % 1000
        # Below the ports that systems give out by themselves, so nobody takes it meanwhile.
        busy = socket.create_server(("127.0.0.1", 23000 + os.getpid() % 1000))
        self.addCleanup(busy.close)
        local = busy.getsockname()[1]
        self.client("alpha", dict(enabled=True, publish=[dict(port=port, public=public)]))
        beta, _, _ = self.client("beta", dict(enabled=True, use=[dict(machine="alpha", public=public, local=local)]))
        self.assertTrue(self.wait(lambda: beta.uses and beta.uses[0]["state"] == "failed"), beta.uses)
        self.assertIn("in use", beta.uses[0]["error"])
        busy.close()  # Nobody changes a setting: it comes back by itself.
        self.assertTrue(self.wait(lambda: self.answers(local), tunnels.RETRY + 4))
        self.assertTrue(self.wait(lambda: beta.uses[0]["state"] == "open"))
        self.assertIsNone(self.broker.again)  # Nothing is left to try.

    def test_trying_again_leaves_everybody_else_in_peace(self):
        """Two ports of a computer that never answers, and one that has nothing to do with it."""
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public = server.getsockname()[1], 22000 + os.getpid() % 1000
        alpha, seen, _ = self.client("alpha", dict(enabled=True, publish=[dict(port=port, public=public)]))
        mute = Socket()
        mute.frames = lambda frame: None
        uses = [dict(machine="alpha", public=public, proto="tcp", local=free_port()) for _ in range(2)]
        uses[1]["proto"] = "udp"
        publish = [dict(port=port, public=public, proto=proto) for proto in ("tcp", "udp")]
        real, asked = asyncio.wait_for, []

        def soon(waiter, seconds):
            if seconds == 10:
                asked.append(time.monotonic())
                seconds = 0.2
            return real(waiter, seconds)

        with patch.object(tunnels.asyncio, "wait_for", soon), patch.object(tunnels, "RETRY", 0.1), patch.object(tunnels, "RETRY_AT_MOST", 0.4):
            alpha.update(worker.tunnel_config(dict(enabled=True, publish=publish)))
            settings = worker.tunnel_config(dict(enabled=True, use=uses))
            hello = dict(machine="mute", key="key", ports=[], settings=settings)
            self.loop.call_soon_threadsafe(mute.inbox.put_nowait, dict(text=json.dumps(hello)))
            asyncio.run_coroutine_threadsafe(self.broker.machine(mute), self.loop)
            self.assertTrue(self.wait(lambda: len(asked) >= 2))
            told = len(seen["status"])
            self.assertTrue(self.wait(lambda: len(asked) >= 5))
            # Asked once in each round and not once for each port, and less often each time.
            link = self.broker.links[("machine", "mute")]
            self.assertTrue(self.wait(lambda: {state for state, _ in link.states.values()} == {"failed"}))
            self.assertEqual(self.broker.pause, 0.4)
            # Nothing changed for the other computer, so it was told nothing.
            self.assertEqual(len(seen["status"]), told)
        self.loop.call_soon_threadsafe(mute.inbox.put_nowait, None)
        self.assertTrue(self.wait(lambda: ("machine", "mute") not in self.broker.links))

    def test_a_withdrawn_port_is_closed_without_waiting_for_anybody(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public, local = server.getsockname()[1], 24000 + os.getpid() % 1000, 25000 + os.getpid() % 1000
        publish = [dict(port=port, public=public)]
        alpha, _, _ = self.client("alpha", dict(enabled=True, publish=publish))
        self.client("beta", dict(enabled=True, use=[dict(machine="alpha", public=public, local=local)]))
        self.assertTrue(self.wait(lambda: self.answers(local)))
        # A third computer is asked for a port and says nothing. That takes ten seconds.
        mute = Socket()
        mute.frames = lambda frame: None
        settings = worker.tunnel_config(dict(enabled=True, use=[dict(machine="alpha", public=public, local=26000)]))
        hello = dict(machine="mute", key="key", ports=[], settings=settings)
        self.loop.call_soon_threadsafe(mute.inbox.put_nowait, dict(text=json.dumps(hello)))
        asyncio.run_coroutine_threadsafe(self.broker.machine(mute), self.loop)
        self.assertTrue(self.wait(lambda: ("machine", "mute") in self.broker.links and self.broker.links[("machine", "mute")].waiting))
        with socket.create_connection(("127.0.0.1", local), 2) as open_before:
            open_before.settimeout(3)
            open_before.sendall(b"ping")
            self.assertEqual(open_before.recv(100), b"ping")
            began = time.monotonic()
            alpha.update(worker.tunnel_config(dict(enabled=True)))
            self.assertEqual(open_before.recv(100), b"")
            self.assertLess(time.monotonic() - began, 3)
        self.loop.call_soon_threadsafe(mute.inbox.put_nowait, None)

    def test_a_port_is_free_as_soon_as_it_is_given_up(self):
        def free(kind, port):
            try:
                with socket.socket(socket.AF_INET, kind) as sock:
                    sock.bind(("127.0.0.1", port))
                    return True
            except OSError:
                return False

        for proto, kind in (("tcp", socket.SOCK_STREAM), ("udp", socket.SOCK_DGRAM)):
            for how in ("unlisten", "close"):
                with self.subTest(proto=proto, how=how):
                    end = worker.TunnelEnd(lambda frame: None, lambda proto, port: True)
                    self.addCleanup(end.close)
                    port = end.listen("t", proto, 31000 + os.getpid() % 700)
                    time.sleep(0.1)  # Its thread waits for somebody to connect. Nobody does.
                    if how == "close":
                        end.close()
                    else:
                        end.control(dict(unlisten="t"))
                    self.assertTrue(self.wait(lambda p=port, k=kind: free(k, p), 1))

    def test_a_port_withdrawn_and_published_again_comes_back(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public, local = server.getsockname()[1], 26100 + os.getpid() % 800, 27000 + os.getpid() % 900
        publish = worker.tunnel_config(dict(enabled=True, publish=[dict(port=port, public=public)]))
        alpha, _, _ = self.client("alpha", publish)
        beta, _, _ = self.client("beta", dict(enabled=True, use=[dict(machine="alpha", public=public, local=local)]))
        for _ in range(3):
            self.assertTrue(self.wait(lambda: beta.uses and beta.uses[0]["state"] == "open"), beta.uses)
            alpha.update(worker.tunnel_config(dict(enabled=True)))
            self.assertTrue(self.wait(lambda: beta.uses[0]["state"] == "waiting"), beta.uses)
            alpha.update(publish)  # Nobody connected in between.
        self.assertTrue(self.wait(lambda: beta.uses[0]["state"] == "open", 2), beta.uses)
        self.assertTrue(self.answers(local))

    def test_a_computer_that_stopped_reading_holds_up_nobody_who_withdraws(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public = server.getsockname()[1], 28000 + os.getpid() % 900
        publish = [dict(port=port, public=public)]
        alpha, _, _ = self.client("alpha", dict(enabled=True, publish=publish), remote=True)
        locals_ = {name: 29000 + place * 1000 + os.getpid() % 900 for place, name in enumerate(("beta", "gamma"))}
        for name, local in locals_.items():
            self.client(name, dict(enabled=True, use=[dict(machine="alpha", public=public, local=local)]))
        for local in locals_.values():
            self.assertTrue(self.wait(lambda p=local: self.answers(p)))

        self.sockets["beta"].deaf = True
        # More is on its way to it than one queue for all could hold.
        link = self.broker.links[("machine", "beta")]

        async def pile():
            for _ in range(2):  # One is taken off at once, and then no more.
                while link.queue.qsize() < 600 and not link.queue.full():
                    link.queue.put_nowait(b"")
                await asyncio.sleep(0.05)

        self.run_async(pile())
        with socket.create_connection(("127.0.0.1", locals_["gamma"]), 2) as before:
            before.settimeout(3)
            before.sendall(b"ping")
            self.assertEqual(before.recv(100), b"ping")
            began = time.monotonic()
            # Changed from the dashboard: the answer comes, and gamma's connection ends.
            self.run_async(self.broker.configure("alpha", dict(enabled=True)))
            self.assertEqual(before.recv(100), b"")
            self.assertLess(time.monotonic() - began, 3)

    def test_a_computer_that_stopped_reading_is_disconnected(self):
        with patch.object(tunnels, "STALLED", 0.5):
            self.client("alpha", dict(enabled=True))
            link = self.broker.links[("machine", "alpha")]
            self.sockets["alpha"].deaf = True
            self.run_async(self.broker.tell(link, catalog=[], uses=[]))
            self.assertTrue(self.wait(lambda: not link.alive))

            # And before that no more is kept for it than fits.
            async def pile():
                full = tunnels.Link("machine", "full")
                self.broker.links[full.key] = full
                for _ in range(3):
                    await self.broker.send(full, b"x" * 50)
                return full

            with patch.object(tunnels, "HELD", 60):
                full = self.run_async(pile())
            self.assertEqual((full.alive, full.held), (False, 100))

    def test_any_number_of_computers_use_the_same_published_port(self):
        server = echo_tcp(b"server:")
        self.addCleanup(server.close)
        port, public = server.getsockname()[1], 24100 + os.getpid() % 800
        publish = worker.tunnel_config(dict(enabled=True, publish=[dict(port=port, public=public)]))
        first = 31700 + os.getpid() % 350 * 3
        # The same number on two of them, as on two real computers, cannot be shown on one.
        users = {name: first + place for place, name in enumerate(("laptop", "tower", "console"))}
        shares = {}
        for name, local in users.items():
            use = dict(machine="nas", public=public, local=local)
            shares[name], _, _ = self.client(name, dict(enabled=True, use=[use]))
        nas, _, _ = self.client("nas", publish)

        def works(*names):
            return all(self.answers(users[name], b"hi", b"server:hi") for name in names)

        self.assertTrue(self.wait(lambda: works(*users)))
        with socket.create_connection(("127.0.0.1", users["laptop"]), 2) as one, socket.create_connection(
            ("127.0.0.1", users["tower"]), 2
        ) as two:
            for conn in (one, two, one, two):  # At the same time, and each its own.
                conn.settimeout(3)
                conn.sendall(b"hi")
                self.assertEqual(conn.recv(100), b"server:hi")
        # One that does not want it any more takes it from nobody else.
        shares["tower"].update(worker.tunnel_config(dict(enabled=True)))
        self.assertTrue(self.wait(lambda: not works("tower")))
        self.assertTrue(works("laptop", "console"))
        # Nobody forgets it while the computer that publishes it is away.
        nas.stop()
        self.assertTrue(self.wait(lambda: ("machine", "nas") not in self.broker.links))
        self.assertTrue(self.wait(lambda: shares["laptop"].uses[0]["state"] == "waiting"))
        self.client("nas", publish)
        self.assertTrue(self.wait(lambda: works("laptop", "console")))

    def test_settings_changed_while_connecting_are_told(self):
        publish = worker.tunnel_config(dict(enabled=True, publish=[dict(port=80)]))
        share = client.TunnelShare(worker.tunnel_config(dict(enabled=True)), Path(self.folder.name))
        self.addCleanup(share.stop)
        real = Socket.accept

        async def accept(ws):
            await real(ws)
            await asyncio.sleep(0.2)
            share.update(publish)  # After the client said its settings, before it hears "ready".

        def connect(origin, pem, endpoint):
            ws = Socket()
            wire = Wire(self.loop, ws)
            asyncio.run_coroutine_threadsafe(self.broker.machine(ws), self.loop)
            return wire

        machine = dict(server=SITE.origin, machine="alpha", token="key")
        with patch.object(Socket, "accept", accept), patch.object(client, "folder_connection", connect), patch.object(
            client, "websocket_client", lambda: True
        ):
            threading.Thread(target=share.serve, args=(machine, None, lambda text: None), daemon=True).start()
            self.assertTrue(self.wait(lambda: ("machine", "alpha") in self.broker.links))
            link = self.broker.links[("machine", "alpha")]
            self.assertTrue(self.wait(lambda: link.settings == publish, 3), link.settings)

    def test_something_new_is_looked_at_before_the_next_try(self):
        async def look():
            self.broker.pause = tunnels.RETRY_AT_MOST
            self.broker.retry()
            late = self.broker.again
            self.broker.changed()
            return late.cancelled(), self.broker.again, self.broker.pause

        self.assertEqual(self.run_async(look()), (True, None, tunnels.RETRY))

    def test_the_dashboard_changes_settings_only_where_the_computer_allows_it(self):
        server = echo_tcp()
        self.addCleanup(server.close)
        port, public, local = server.getsockname()[1], 20000 + os.getpid() % 1000, free_port()
        alpha, _, alpha_folder = self.client("alpha", dict(enabled=True, publish=[dict(port=port, public=public)]))
        beta, seen, folder = self.client("beta", dict(enabled=False), remote=True)
        wanted = dict(enabled=True, use=[dict(machine="alpha", public=public, local=local)])
        with self.assertRaises(tunnels.Refused) as refused:
            self.run_async(self.broker.configure("alpha", wanted))
        self.assertIn("does not allow configuration", str(refused.exception))
        self.assertFalse((alpha_folder / "tunnels.json").exists())
        # A server that asked anyway is refused by the computer itself.
        alpha.message(dict(configure=wanted)) if alpha.send else None
        self.assertEqual(alpha.settings["use"], [])
        with self.assertRaises(tunnels.Refused):
            self.run_async(self.broker.configure("beta", dict(enabled=True, publish=[dict(port=0)])))
        described = self.run_async(self.broker.configure("beta", wanted))
        self.assertEqual(json.loads((folder / "tunnels.json").read_text())["use"][0]["local"], local)
        self.assertEqual(seen["settings"][-1]["enabled"], True)
        machine = next(m for m in described["machines"] if m["name"] == "beta")
        self.assertTrue(machine["remote"] and machine["enabled"])
        self.assertTrue(self.wait(lambda: self.answers(local)))

    def test_withdrawing_remote_configuration_counts_at_once(self):
        beta, seen, folder = self.client("beta", dict(enabled=True), remote=True)
        self.assertTrue(self.wait(lambda: beta.send))
        wanted = dict(enabled=True, publish=[dict(port=22)])
        machine = dict(server=SITE.origin, machine="beta", token="key", managed=dict(grants=dict(remote_config=False)))
        self.assertTrue(beta.follow(machine))
        # The computer refuses by itself, whatever the server still believes.
        with patch.object(beta, "send") as send:
            beta.message(dict(configure=wanted))
        self.assertIn(b"not allowed on this computer", send.call_args[0][0])
        self.assertEqual((beta.settings["publish"], (folder / "tunnels.json").exists()), ([], False))
        self.assertTrue(self.wait(lambda: not self.broker.links[("machine", "beta")].remote))
        with self.assertRaises(tunnels.Refused):
            self.run_async(self.broker.configure("beta", wanted))
        # Another key or server is another registration: this session is over.
        self.assertFalse(beta.follow(dict(machine, token="other")))
        self.assertFalse(beta.follow({}))

    def test_a_far_end_that_ignores_the_window_cannot_fill_memory(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        end = worker.TunnelEnd(lambda frame: None, lambda proto, port: True)
        self.addCleanup(end.close)
        stream = end.streams[2] = worker._TunnelStream("tcp")
        stream.sock = ours  # Nobody takes anything off.
        frame = worker.tunnel_frame(worker.TUNNEL_DATA, 2, b"x" * worker.TUNNEL_CHUNK)
        allowed = worker.TUNNEL_WINDOW_SIZE // worker.TUNNEL_CHUNK
        for _ in range(allowed):
            end.feed(frame)
        self.assertIn(2, end.streams)  # A sender that keeps to the window is never cut off.
        # Frames that hold nothing are not kept either, nor is what follows the end.
        kept = len(stream.inbox)
        for content in (b"", b""):
            end.feed(worker.tunnel_frame(worker.TUNNEL_DATA, 2, content))
        self.assertEqual(len(stream.inbox), kept)
        end.feed(frame)
        self.assertNotIn(2, end.streams)
        done = end.streams[4] = worker._TunnelStream("tcp")
        for kind in (worker.TUNNEL_EOF, worker.TUNNEL_EOF, worker.TUNNEL_DATA):
            end.feed(worker.tunnel_frame(kind, 4, b"x" if kind == worker.TUNNEL_DATA else b""))
        self.assertEqual(list(done.inbox), [None])

    def test_settings_are_read_strictly(self):
        config = worker.tunnel_config
        self.assertEqual(config(dict(enabled=1)), dict(enabled=False, publish=[], use=[]))
        # Settings of the first version: a list of ports.
        old = config(dict(enabled=True, ports="8080, 9000-9001"))
        self.assertEqual([p["public"] for p in old["publish"]], [8080, 9000, 9001])
        for bad in (
            dict(publish=[dict(port=0)]),
            dict(publish=[dict(port=80, public=70000)]),
            dict(publish=[dict(port=80, proto="icmp")]),
            dict(publish=[dict(port=80), dict(port=81, public=80)]),
            dict(publish=[dict(port=80, name="x" * 41)]),
            dict(use=[dict(machine="../x", public=80)]),
            dict(use=[dict(machine="a", public=80, local=0)]),
            dict(publish="80"),
            [],
        ):
            with self.assertRaises(ValueError, msg=bad):
                config(bad)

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
