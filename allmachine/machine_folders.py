"""Live, explicitly published client folders. The server never receives a host path."""

import asyncio
import hashlib
import json
import re
import secrets
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.websockets import WebSocketDisconnect

from . import registry
from .client import mount_info
from .common import label

SOCKET = Path("/run/allmachine-folders.sock")
ROOT = Path("/opt/allmachine/machine-folders")

CLOSED = (
    OSError,
    RuntimeError,
    TimeoutError,
    ValueError,
    WebSocketDisconnect,
    EOFError,
)


@dataclass
class Publication:
    machine: str
    registration: str
    name: str
    identity: str
    desktop: bool
    projects: tuple = ()
    mounted: bool = False
    socket: object = None
    stopped: asyncio.Event = field(default_factory=asyncio.Event)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connections: int = 0

    @property
    def title(self):
        return f"{self.name} · {self.machine}"

    def location(self):
        return dict(
            kind="machine",
            name=self.title,
            folder=self.name,
            machine=self.machine,
            share=self.identity,
            available=True,
            filesystem="sshfs",
            count=len(self.projects),
            desktop=self.desktop,
            mounted=self.mounted,
        )


async def while_connected(*operations):
    tasks = [asyncio.create_task(operation) for operation in operations]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def forward(source, destination):
    while True:
        data = (await source.receive()).get("bytes")
        if not data or len(data) > 65536:
            return
        await destination.send_bytes(data)


class Publications:
    def __init__(self, shares, machines):
        self.shares = shares
        self.machines = machines
        self.online = {}
        self.waiting = {}

    def desktop_enabled(self):
        return SOCKET.is_socket()

    async def desktop_mount(self, pub):
        # The socket is private to the dashboard uid. Only a fixed mount name
        # and a passive SFTP stream cross into the desktop's mount namespace.
        async def open_folder(reader, source):
            while data := await reader.read(65536):
                await source.send_bytes(data)

        async def respond(writer, source):
            while True:
                data = (await source.receive()).get("bytes")
                if not data or len(data) > 65536:
                    return
                writer.write(data)
                await writer.drain()

        async def monitor():
            for _ in range(60):
                if mount_info(ROOT / pub.title) == ("fuse.sshfs", "allmachine"):
                    pub.mounted = True
                    await pub.stopped.wait()
                    return
                await asyncio.sleep(0.2)

        while not pub.stopped.is_set():
            try:
                async with self.channel(pub) as source:
                    reader, writer = await asyncio.open_unix_connection(str(SOCKET))
                    try:
                        writer.write((pub.title + "\n").encode())
                        await writer.drain()
                        await while_connected(
                            open_folder(reader, source),
                            respond(writer, source),
                            monitor(),
                        )
                    finally:
                        pub.mounted = False
                        writer.close()
                        await writer.wait_closed()
            except CLOSED:
                pass
            await asyncio.sleep(4)

    def registered(self, pub):
        info = self.machines.get(pub.machine)
        return bool(
            info
            and not info.get("expires")
            and (info.get("key_hash") or registry.key_hash(info.get("token", "")))
            == pub.registration
        )

    def listings(self, desktop=False):
        reserved = {item["name"] for item in self.shares.storage.locations}
        return [
            pub
            for pub in tuple(self.online.values())
            if pub.title not in reserved
            and (not desktop or pub.desktop)
            and self.registered(pub)
            and not pub.stopped.is_set()
        ]

    def grant(self, user, body):
        machine = body.get("machine")
        key = body.get("key")
        if (
            not label(machine)
            or machine == "vm"
            or not isinstance(key, str)
            or not registry.authorized(self.machines.get(machine), "Bearer " + key)
        ):
            raise HTTPException(403, "Check this PC’s registration in Machines.")
        if self.machines[machine].get("expires"):
            raise HTTPException(403, "A temporary machine shares no folders.")
        name, nonce = body.get("name"), body.get("id")
        desktop = body.get("desktop") is True
        if desktop and not self.desktop_enabled():
            raise HTTPException(
                409, "Enable machine folder mounts on the server first."
            )
        if desktop and not self.shares.sites.permits("desktop_access", user):
            raise HTTPException(403, "This account does not have desktop access.")
        if (
            not label(name)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", machine)
            or len(name) > 72
            or len(name.encode()) > 160
            or not isinstance(nonce, str)
            or not re.fullmatch("[a-f0-9]{32}", nonce)
        ):
            raise HTTPException(400, "Use a short folder name and a valid machine ID.")
        registration = registry.key_hash(key)
        identity = hashlib.sha256(
            json.dumps(
                ["machine", registration, machine, user["name"], name, nonce]
            ).encode()
        ).hexdigest()
        pub = Publication(machine, registration, name, identity, desktop)
        if pub.title in {item["name"] for item in self.shares.storage.locations}:
            raise HTTPException(
                409, "Choose another name. A server folder already uses that name."
            )
        if any(
            other.title == pub.title and other.identity != identity
            for other in self.listings()
        ):
            raise HTTPException(
                409, "This machine is already sharing a folder with that name."
            )
        return pub

    async def publish(self, ws, pub, allowed):
        if len(self.online) >= 24 or any(
            p.title == pub.title and p.identity != pub.identity for p in self.listings()
        ):
            return
        old = self.online.get(pub.identity)
        if old:
            old.stopped.set()
        pub.socket = ws
        self.online[pub.identity] = pub

        async def watch():
            while True:
                await asyncio.sleep(2)
                if not await allowed():
                    return

        async def receive():
            while True:
                packet = await ws.receive_text()
                if len(packet) > 65536:
                    return
                names = json.loads(packet)
                if (
                    not isinstance(names, list)
                    or len(names) > 1024
                    or not all(map(label, names))
                ):
                    return
                pub.projects = tuple(dict.fromkeys(names))

        try:
            await ws.send_text("ready")
            jobs = [receive(), watch(), pub.stopped.wait()]
            if pub.desktop:
                jobs.append(self.desktop_mount(pub))
            await while_connected(*jobs)
        finally:
            pub.stopped.set()
            if self.online.get(pub.identity) is pub:
                self.online.pop(pub.identity)

    @asynccontextmanager
    async def channel(self, pub):
        if pub.connections >= 8 or pub.stopped.is_set():
            raise ValueError("Folder offline or busy")
        key = secrets.token_urlsafe(32)
        connected = asyncio.get_running_loop().create_future()
        finished = asyncio.Event()
        pub.connections += 1
        self.waiting[key] = (pub, connected, finished)
        try:
            async with pub.send_lock:
                await asyncio.wait_for(pub.socket.send_text(key), 5)
            yield await asyncio.wait_for(connected, 10)
        finally:
            pub.connections -= 1
            self.waiting.pop(key, None)
            finished.set()

    async def stream(self, ws):
        site = self.shares.sites.resolve(ws)
        try:
            if (
                not site
                or not site.secure
                or ws.headers.getlist("origin") != [site.origin]
            ):
                return
            await ws.accept()
            key = await asyncio.wait_for(ws.receive_text(), 6)
            item = self.waiting.pop(key, None) if len(key) <= 64 else None
            if not item:
                return
            pub, connected, finished = item
            if (
                pub.stopped.is_set()
                or connected.done()
                or self.shares.sites.resolve(pub.socket) != site
            ):
                return
            connected.set_result(ws)
            await finished.wait()
        except CLOSED:
            pass
        finally:
            with suppress(*CLOSED):
                await ws.close()

    async def relay(self, pub, ws, allowed):
        async def check():
            while True:
                await asyncio.sleep(2)
                if not await allowed():
                    return

        async with self.channel(pub) as provider:
            await ws.send_text("ready")
            await while_connected(
                forward(ws, provider),
                forward(provider, ws),
                check(),
                pub.stopped.wait(),
            )
