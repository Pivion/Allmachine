"""Port tunnels between registered computers and cloud desktops.

One end of a tunnel listens on 127.0.0.1 of its computer, the other connects
to a port on 127.0.0.1 of its own. Every end keeps one connection to this
server: a registered computer its own outbound WebSocket, a cloud desktop the
socket of the `allmachine tunnel` command that opened the tunnel. The server
only passes frames between two ends of a tunnel it knows.

A computer publishes ports: each is one of its own ports and the public port
others know it by. What is published is enforced on the computer itself, which
refuses every other port; the server checks the same list first, to answer
with a reason. The settings live on the computer. The dashboard changes them
only by asking a computer that allows remote configuration, and that computer
checks the permission again itself.

A tunnel opened by a command in a cloud desktop lives as long as that command.
A computer can also take a published port for as long as its settings say so:
the server then keeps that tunnel up whenever both computers are connected.
Nothing about tunnels is stored on the server.
"""

import asyncio
import json
import os
import socket
import struct
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from starlette.websockets import WebSocketDisconnect

from . import agent, registry
from .common import label
from .worker import (
    TUNNEL_CLOSE,
    TUNNEL_CONTROL,
    TUNNEL_DATA,
    TUNNEL_EOF,
    TUNNEL_OPEN,
    tunnel_config,
    tunnel_frame,
    tunnel_parse,
    tunnel_permits,
)

SOCKET = Path("/opt/allmachine/workspace/tunnel.sock")
# Seconds until a port that could not be taken is tried again: soon at first, then less often.
RETRY, RETRY_AT_MOST = 3, 30
FRAME = 1024 * 1024
TUNNELS = 64
STREAMS = 256
# What may wait for one end: frames, bytes, and frames when a datagram is dropped.
FRAMES, HELD, DATAGRAMS = 8192, 64 * 1024 * 1024, 512
STALLED = 20  # seconds an end may take nothing at all


@dataclass(eq=False)
class Link:
    kind: str
    name: str
    ports: list = field(default_factory=list)
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    held: int = 0  # bytes in queue
    streams: dict = field(default_factory=dict)
    waiting: dict = field(default_factory=dict)
    next: int = 2
    alive: bool = True
    # A computer's own settings as it reported them; None from a client of
    # the first version, which only names ports.
    settings: dict | None = None
    remote: bool = False
    states: dict = field(default_factory=dict)
    told: tuple | None = None  # the catalog and uses it was last sent

    @property
    def key(self):
        return self.kind, self.name


@dataclass(eq=False)
class Tunnel:
    id: str
    proto: str
    serve: Link
    port: int
    listen: Link
    local: int
    holder: Link
    by: str
    state: str = "starting"
    created: float = field(default_factory=time.time)
    # For a tunnel a computer's settings ask for: (computer, source, public, proto).
    key: tuple | None = None


class Refused(ValueError):
    pass


class Silent(Refused):
    """A computer that was asked and did not answer."""


def ranges_text(ranges):
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges) or "none"


def valid_ranges(value):
    if not isinstance(value, list) or len(value) > 64:
        return []
    good = []
    for item in value:
        if (
            isinstance(item, list)
            and len(item) == 2
            and all(type(n) is int for n in item)
            and 1 <= item[0] <= item[1] <= 65535
        ):
            good.append(item)
    return good


def published(link):
    """What a computer offers: public port, protocol, name."""
    if link.settings is None:
        return [dict(public=a, proto="tcp", name="") for a, b in link.ports if a == b]
    return link.settings["publish"] if link.settings["enabled"] else []


def offers(link, public, proto):
    if link.settings is None:
        return tunnel_permits(link.ports, public)
    return any(p["public"] == public and p["proto"] == proto for p in published(link))


def offered(link):
    return ", ".join(
        str(p["public"]) + ("/udp" if p["proto"] == "udp" else "") for p in published(link)
    ) or (ranges_text(link.ports) if link.settings is None else "none")


class Tunnels:
    def __init__(self, sites, queue):
        self.sites = sites
        self.queue = queue
        self.links = {}
        self.tunnels = {}
        self.count = 0
        self.dirty = False
        self.task = None
        self.again = None  # the timer for ports that could not be taken
        self.pause = RETRY
        self.withdrawing = set()  # tasks: only a reference keeps one running

    def enabled(self):
        return self.sites.general["tunnel_access"] != "off"

    # Sending. Each end has a queue of its own, so one that stopped reading holds
    # up nobody else: what may be on its way in a stream is limited by its window,
    # and an end that takes nothing for a while is disconnected.

    async def send(self, link, frame, datagram=False):
        if datagram and link.queue.qsize() >= DATAGRAMS:
            return
        until = time.monotonic() + STALLED
        # More than a sender that keeps to the windows brings about.
        while link.alive and (link.queue.qsize() >= FRAMES or link.held > HELD):
            if time.monotonic() > until:
                await self.drop(link)
                return
            await asyncio.sleep(0.02)
        if link.alive:
            link.held += len(frame)
            link.queue.put_nowait(frame)

    async def write(self, link, transport):
        while True:
            frame = await link.queue.get()
            if frame is None:
                return
            await asyncio.wait_for(transport(frame), STALLED)
            link.held -= len(frame)

    async def tell(self, link, **message):
        await self.send(link, tunnel_frame(TUNNEL_CONTROL, 0, message))

    # Ends of tunnels.

    def site(self, ws):
        site = self.sites.resolve(ws)
        if site and site.secure and ws.headers.getlist("origin") == [site.origin]:
            return site
        return None

    async def machine(self, ws):
        """A registered computer's connection, held open while it allows tunnels."""
        site = self.site(ws)
        if not site or not self.enabled():
            await ws.close(code=1008)
            return
        await ws.accept()
        link = None
        try:
            hello = json.loads((await asyncio.wait_for(ws.receive(), 8)).get("text") or "")
            if not isinstance(hello, dict) or not label(hello.get("machine")):
                return
            name, key = hello["machine"], hello.get("key")
            if not isinstance(key, str) or ("machine", name) in self.links:
                return

            def allowed():
                info = self.queue.machines.get(name)
                return (
                    self.enabled()
                    and self.site(ws) == site
                    and registry.authorized(info, "Bearer " + key)
                    # A temporary machine reaches no other computer, whatever its client asks.
                    and not (info or {}).get("expires")
                )

            if not allowed():
                return
            link = Link("machine", name, valid_ranges(hello.get("ports")))
            if "settings" in hello:
                link.settings = tunnel_config(hello["settings"])
                link.remote = hello.get("remote") is True
            self.links[link.key] = link
            await ws.send_text("ready")
            self.changed()

            async def watch():
                while allowed():
                    await asyncio.sleep(3)

            async def read():
                while True:
                    data = (await ws.receive()).get("bytes")
                    if not data or len(data) > FRAME:
                        return
                    await self.receive(link, data)

            await self.run(link, ws.send_bytes, read, watch)
        except (ValueError, RecursionError, WebSocketDisconnect, OSError, TimeoutError, RuntimeError):
            pass
        finally:
            if link:
                await self.drop(link)
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                await ws.close(code=1000)

    async def desktop(self, reader, writer, uid=1000):
        """One `allmachine tunnel` command in a cloud desktop."""
        link = None
        try:
            sock = writer.get_extra_info("socket")
            peer = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if peer[1] != uid:
                return

            async def frame():
                size = int.from_bytes(await reader.readexactly(4), "big")
                if not 5 <= size <= FRAME:
                    raise ValueError("Invalid frame.")
                return await reader.readexactly(size)

            async def transport(data):
                writer.write(len(data).to_bytes(4, "big") + data)
                await writer.drain()

            kind, _, content = tunnel_parse(await asyncio.wait_for(frame(), 8))
            request = json.loads(content) if kind == TUNNEL_CONTROL else None
            if not isinstance(request, dict):
                return
            desktop = request.get("desktop_id")
            if not label(desktop):
                return
            if not self.enabled() or not agent.permitted(self.sites):
                await transport(tunnel_frame(TUNNEL_CONTROL, 0, dict(error="Port tunnels are switched off on this server.")))
                return
            if request.get("op") == "list":
                await transport(tunnel_frame(TUNNEL_CONTROL, 0, self.describe()))
                return
            self.count += 1
            link = Link("desktop", f"{desktop}#{self.count}")
            self.links[link.key] = link

            async def read():
                while True:
                    await self.receive(link, await frame())

            async def begin():
                try:
                    tunnel = await self.create(link, request)
                    await self.tell(link, opened=tunnel.id, port=tunnel.local, proto=tunnel.proto)
                except Refused as exc:
                    await self.tell(link, error=str(exc))
                    await asyncio.sleep(0.2)
                    return
                await asyncio.Event().wait()

            await self.run(link, transport, read, begin)
        except (ValueError, RecursionError, OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            if link:
                await self.drop(link)
            writer.close()

    async def run(self, link, transport, *jobs):
        tasks = [asyncio.create_task(self.write(link, transport))]
        tasks += [asyncio.create_task(job()) for job in jobs]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def drop(self, link):
        if not link.alive:
            return
        link.alive = False
        if self.links.get(link.key) is link:
            del self.links[link.key]
        for waiter in link.waiting.values():
            if not waiter.done():
                waiter.set_exception(Refused("The computer disconnected."))
        for peer, peer_sid, *_ in list(link.streams.values()):
            peer.streams.pop(peer_sid, None)
            await self.send(peer, tunnel_frame(TUNNEL_CLOSE, peer_sid, b"The other end disconnected."))
        link.streams.clear()
        for tunnel in list(self.tunnels.values()):
            if link in (tunnel.serve, tunnel.listen, tunnel.holder):
                await self.end(tunnel, f"{link.name.split('#')[0]} disconnected.")
        link.queue.put_nowait(None)
        if link.kind == "machine":
            self.changed()

    # Tunnels.

    def machine_link(self, name):
        link = self.links.get(("machine", name)) if label(name) else None
        if not link:
            raise Refused(f"{name} is not connected, or port tunnels are not allowed on it.")
        return link

    async def create(self, holder, request):
        """A tunnel for a command in a cloud desktop."""
        op, proto = request.get("op"), request.get("proto")
        port, other = request.get("port"), request.get("other", 0)
        if proto not in ("tcp", "udp") or type(port) is not int or not 1 <= port <= 65535:
            raise Refused("Choose tcp or udp and a port from 1 to 65535.")
        if type(other) is not int or not 0 <= other <= 65535:
            raise Refused("Choose a port from 1 to 65535.")
        if op == "open":  # a computer's port, here
            serve, listen = self.machine_link(request.get("machine")), holder
        elif op == "share":  # a port of this desktop, on a computer
            serve, listen = holder, self.machine_link(request.get("machine"))
        elif op == "link":  # a computer's port, on another computer
            serve, listen = self.machine_link(request.get("machine")), self.machine_link(request.get("to"))
            if serve is listen:
                raise Refused("Choose two different computers.")
        else:
            raise Refused("Unknown request.")
        return await self.establish(serve, listen, holder, proto, port, other or port)

    async def establish(self, serve, listen, holder, proto, port, local, key=None):
        if serve.kind == "machine" and not offers(serve, port, proto):
            raise Refused(
                f"Port {port} is not published on {serve.name}. Published there: {offered(serve)}."
            )
        if len(self.tunnels) >= TUNNELS:
            raise Refused("Too many tunnels are open.")
        tunnel = Tunnel(
            os.urandom(6).hex(), proto, serve, port, listen, local, holder,
            holder.name.split("#")[0], key=key,
        )
        self.tunnels[tunnel.id] = tunnel
        waiter = listen.waiting[tunnel.id] = asyncio.get_running_loop().create_future()
        try:
            await self.tell(listen, listen=tunnel.id, proto=proto, port=tunnel.local)
            tunnel.local = await asyncio.wait_for(waiter, 10)
        except (TimeoutError, Refused) as exc:
            await self.end(tunnel, "")
            where = "here" if listen is holder and holder.kind == "desktop" else "on " + listen.name
            if isinstance(exc, Refused):
                raise Refused(f"Could not listen {where}. {exc}") from None
            raise Silent(f"Could not listen {where}. No answer.") from None
        finally:
            listen.waiting.pop(tunnel.id, None)
        tunnel.state = "open"
        return tunnel

    # Tunnels that computers' settings ask for.

    def changed(self):
        """Something about the computers changed: bring the lasting tunnels in line."""
        self.pause = RETRY
        if self.again:
            self.again.cancel()  # It is looked at now, and soon again if that fails.
            self.again = None
        self.look()

    def look(self):
        self.dirty = True
        if not self.task or self.task.done():
            self.task = asyncio.get_running_loop().create_task(self.settle())

    async def settle(self):
        while self.dirty:
            self.dirty = False
            with suppress(OSError, ValueError, RuntimeError):
                await self.reconcile()

    def retry(self):
        """A port that was busy is free at some point, and nobody says when."""
        if self.again is None:

            def now():
                self.again = None
                self.look()

            self.again = asyncio.get_running_loop().call_later(self.pause, now)
            self.pause = min(2 * self.pause, RETRY_AT_MOST)

    def wanted(self):
        """What the settings of the connected computers ask for."""
        wanted = {}
        for link in list(self.links.values()):
            if link.kind == "machine" and link.settings and link.settings["enabled"]:
                for use in link.settings["use"]:
                    wanted[(link.name, use["machine"], use["public"], use["proto"])] = (link, use)
        return wanted

    async def withdraw(self):
        """End what is no longer published or asked for, each without waiting for the others."""
        wanted, over = self.wanted(), []
        for tunnel in list(self.tunnels.values()):
            if tunnel.key is None:
                continue
            link, use = wanted.get(tunnel.key, (None, None))
            if (
                link is not tunnel.listen
                or use["local"] != tunnel.local
                or not tunnel.serve.alive
                or not offers(tunnel.serve, tunnel.port, tunnel.proto)
            ):
                over.append(self.end(tunnel, ""))
        await asyncio.gather(*over)

    async def reconcile(self):
        await self.withdraw()
        machines = [link for link in list(self.links.values()) if link.kind == "machine"]
        wanted = self.wanted()
        have = {tunnel.key for tunnel in self.tunnels.values() if tunnel.key}
        for link in machines:
            link.states = {k: v for k, v in link.states.items() if (link.name, *k) in wanted}
        silent, failed = set(), False
        for key, (link, use) in wanted.items():
            if not link.alive:
                continue
            if key in have:
                link.states[key[1:]] = ("open", "")
                continue
            source = self.links.get(("machine", use["machine"]))
            if not self.enabled():
                link.states[key[1:]] = ("waiting", "Port tunnels are switched off on the server.")
            elif source is link:
                link.states[key[1:]] = ("failed", "That is this computer's own port.")
            elif not source or not offers(source, use["public"], use["proto"]):
                link.states[key[1:]] = ("waiting", "Not published right now.")
            elif link.name in silent:
                # One that does not answer holds up everybody else only once.
                link.states[key[1:]] = ("failed", f"Could not listen on {link.name}. No answer.")
            else:
                try:
                    await self.establish(
                        source, link, link, use["proto"], use["public"], use["local"], key
                    )
                    link.states[key[1:]] = ("open", "")
                except Refused as exc:
                    link.states[key[1:]] = ("failed", str(exc))
                    failed = True
                    if isinstance(exc, Silent):
                        silent.add(link.name)
        if failed:
            self.retry()
        catalog = self.catalog()
        for link in machines:
            if link.alive and link.settings is not None:
                news = ([item for item in catalog if item["machine"] != link.name], self.uses(link))
                # Only what is new: a client draws its page again for each.
                if news != link.told:
                    link.told = news
                    await self.tell(link, catalog=news[0], uses=news[1])

    def catalog(self):
        return [
            dict(machine=link.name, public=p["public"], proto=p["proto"], name=p["name"])
            for link in self.links.values()
            if link.kind == "machine"
            for p in published(link)
        ]

    def uses(self, link):
        result = []
        for use in link.settings["use"] if link.settings else []:
            state, error = link.states.get(
                (use["machine"], use["public"], use["proto"]), ("waiting", "")
            )
            result.append(dict(use, state=state, error=error))
        return result

    async def configure(self, name, settings):
        """Change a computer's settings from the dashboard, where it allows that."""
        link = self.links.get(("machine", name)) if label(name) else None
        if not link or link.settings is None:
            raise Refused("That computer is not connected, or its client is too old for this.")
        if not link.remote:
            raise Refused("That computer does not allow configuration from the dashboard.")
        try:
            settings = tunnel_config(settings)
        except ValueError as exc:
            raise Refused(str(exc)) from None
        waiter = link.waiting["configure"] = asyncio.get_running_loop().create_future()
        try:
            await self.tell(link, configure=settings)
            await asyncio.wait_for(waiter, 8)
        except TimeoutError:
            raise Refused("The computer did not answer.") from None
        finally:
            link.waiting.pop("configure", None)
        return self.describe()

    async def end(self, tunnel, reason):
        if self.tunnels.pop(tunnel.id, None) is None:
            return
        # Nothing passes from here on, whoever is slow to hear of it.
        streams = [
            (link, sid)
            for link in (tunnel.listen, tunnel.serve)
            for sid, entry in list(link.streams.items())
            if entry[3] is tunnel
        ]
        for link, sid in streams:
            link.streams.pop(sid, None)
        closed = b"The tunnel was closed."
        await asyncio.gather(
            self.tell(tunnel.listen, unlisten=tunnel.id),
            *(self.send(link, tunnel_frame(TUNNEL_CLOSE, sid, closed)) for link, sid in streams),
        )
        if reason:
            await self.tell(tunnel.holder, closed=tunnel.id, reason=reason)

    async def close(self, tunnel_id):
        tunnel = self.tunnels.get(tunnel_id)
        # A tunnel from a computer's settings would only come straight back:
        # it is ended by changing those settings.
        if not tunnel or tunnel.key:
            return False
        await self.end(tunnel, "Closed from the dashboard.")
        return True

    def describe(self):
        return dict(
            machines=[
                dict(
                    name=link.name,
                    ports=link.ports,
                    offered=offered(link),
                    known=link.settings is not None,
                    enabled=bool(link.settings and link.settings["enabled"]) or link.settings is None,
                    remote=link.remote,
                    publish=link.settings["publish"] if link.settings else [],
                    use=self.uses(link),
                )
                for link in self.links.values()
                if link.kind == "machine"
            ],
            catalog=self.catalog(),
            tunnels=[
                dict(
                    id=t.id,
                    proto=t.proto,
                    source=t.serve.name.split("#")[0],
                    source_kind=t.serve.kind,
                    port=t.port,
                    target=t.listen.name.split("#")[0],
                    target_kind=t.listen.kind,
                    local=t.local,
                    by=t.by,
                    lasting=t.key is not None,
                    connections=sum(1 for e in t.listen.streams.values() if e[3] is t),
                    created=int(t.created),
                )
                for t in self.tunnels.values()
                if t.state == "open"
            ],
        )

    # Frames.

    async def receive(self, link, frame):
        kind, sid, content = tunnel_parse(frame)
        if kind == TUNNEL_CONTROL:
            message = json.loads(content)
            if not isinstance(message, dict):
                raise ValueError("Invalid message.")
            for name, good in (("listening", True), ("failed", False)):
                waiter = link.waiting.get(message.get(name))
                if waiter and not waiter.done():
                    if good and type(message.get("port")) is int:
                        waiter.set_result(message["port"])
                    else:
                        waiter.set_exception(Refused(str(message.get("error") or "Refused.")[:200]))
            if link.kind == "machine" and "ports" in message:
                link.ports = valid_ranges(message["ports"])
            if link.kind == "machine" and ("settings" in message or "refused" in message):
                waiter = link.waiting.get("configure")
                if "settings" in message:
                    link.settings = tunnel_config(message["settings"])
                    link.remote = message.get("remote") is True
                    # At once, and not after a round that may wait for somebody. Nor
                    # does this computer wait for those that used its ports.
                    task = asyncio.create_task(self.withdraw())
                    self.withdrawing.add(task)
                    task.add_done_callback(self.withdrawing.discard)
                    self.changed()
                if waiter and not waiter.done():
                    if "refused" in message:
                        waiter.set_exception(Refused(str(message["refused"])[:200]))
                    else:
                        waiter.set_result(True)
            return
        if kind == TUNNEL_OPEN:
            await self.open(link, sid, json.loads(content))
            return
        entry = link.streams.get(sid)
        if not entry:
            return
        peer, peer_sid, proto, _, ended = entry
        if kind == TUNNEL_CLOSE:
            link.streams.pop(sid, None)
            peer.streams.pop(peer_sid, None)
        elif kind == TUNNEL_EOF:
            ended.add(link)
            if len(ended) == 2:
                link.streams.pop(sid, None)
                peer.streams.pop(peer_sid, None)
        await self.send(
            peer,
            bytes([kind]) + peer_sid.to_bytes(4, "big") + content,
            datagram=proto == "udp" and kind == TUNNEL_DATA,
        )

    async def open(self, link, sid, request):
        async def refuse(reason):
            await self.send(link, tunnel_frame(TUNNEL_CLOSE, sid, reason.encode()))

        tunnel = self.tunnels.get(request.get("tunnel")) if isinstance(request, dict) else None
        if not tunnel or tunnel.state != "open" or tunnel.listen is not link:
            return await refuse("The tunnel is closed.")
        # Streams an end opens are odd; the even ones are the server's.
        if sid % 2 != 1 or sid in link.streams:
            raise ValueError("Invalid stream.")
        serve = tunnel.serve
        if not serve.alive or len(serve.streams) >= STREAMS or len(link.streams) >= STREAMS:
            return await refuse("Too many connections.")
        if serve.kind == "machine" and not offers(serve, tunnel.port, tunnel.proto):
            return await refuse("That port is no longer published on the computer.")
        peer_sid, serve.next = serve.next, serve.next + 2
        ended = set()
        link.streams[sid] = (serve, peer_sid, tunnel.proto, tunnel, ended)
        serve.streams[peer_sid] = (link, sid, tunnel.proto, tunnel, ended)
        await self.send(
            serve, tunnel_frame(TUNNEL_OPEN, peer_sid, dict(proto=tunnel.proto, port=tunnel.port))
        )
        return None


async def listen(tunnels, path=SOCKET, uid=1000, gid=1000):
    async def client(reader, writer):
        await tunnels.desktop(reader, writer, uid)

    path.unlink(missing_ok=True)
    listener = await asyncio.start_unix_server(client, path=str(path))
    os.chown(path, -1, gid)
    path.chmod(0o660)
    return listener


