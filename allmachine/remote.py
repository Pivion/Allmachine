"""Pair a registered machine's outbound screen connection with one dashboard user."""

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass

from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketDisconnect

from . import registry
from .common import label


@dataclass
class Screen:
    host: object
    viewer: object = None
    viewing: bool = False


async def close(ws):
    if ws:
        with suppress(RuntimeError, OSError, WebSocketDisconnect):
            await ws.close(code=1000)


async def relay(ws, receive, authorized):
    async def watch():
        while True:
            await asyncio.sleep(3)
            if not await authorized():
                return

    async def read():
        while True:
            data = (await ws.receive()).get("bytes")
            if not data or len(data) > 1024 * 1024:
                return
            await receive(data)

    tasks = [asyncio.create_task(fn()) for fn in (read, watch)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class Desktops:
    def __init__(self, accounts, sites, queue, permission="remote_access"):
        self.permission = permission
        self.accounts = accounts
        self.sites = sites
        self.queue = queue
        self.online = {}

    def site(self, ws):
        site = self.sites.resolve(ws)
        if site and site.secure and ws.headers.getlist("origin") == [site.origin]:
            return site
        return None

    async def host(self, ws):
        site = self.site(ws)
        if not site or self.sites.general[self.permission] == "off":
            await ws.close(code=1008)
            return
        await ws.accept()
        machine = None
        screen = Screen(ws)
        try:
            frame = await asyncio.wait_for(ws.receive(), timeout=8)
            payload = frame.get("text") or ""
            if len(payload) > 4096:
                return
            hello = json.loads(payload)
            if not isinstance(hello, dict) or not label(hello.get("machine")):
                return
            machine = hello["machine"]
            key = hello.get("key")
            if not isinstance(key, str) or machine in self.online:
                return

            async def allowed():
                return (
                    self.sites.general[self.permission] != "off"
                    and self.site(ws) == site
                    and registry.authorized(
                        self.queue.machines.get(machine), "Bearer " + key
                    )
                )

            if not await allowed():
                return
            await ws.send_text("ready")
            self.online[machine] = screen

            async def transfer(data):
                if not screen.viewer:
                    raise ValueError()
                await screen.viewer.send_bytes(data)

            await relay(ws, transfer, allowed)
        except (ValueError, RecursionError, WebSocketDisconnect, OSError, TimeoutError):
            pass
        finally:
            if self.online.get(machine) is screen:
                self.online.pop(machine)
                await close(screen.viewer)
            await close(ws)

    async def view(self, ws):
        site = self.site(ws)
        machine = ws.path_params["machine"]

        async def allowed():
            if not site or self.site(ws) != site:
                return False
            user = await run_in_threadpool(
                self.accounts.user, ws.cookies.get(site.cookie, "")
            )
            return self.sites.permits(self.permission, user)

        if not await allowed():
            await ws.close(code=1008)
            return
        screen = self.online.get(machine)
        if not screen or screen.viewing:
            await ws.close(code=1008)
            return
        screen.viewing = True
        try:
            await ws.accept()
            screen.viewer = ws
            await screen.host.send_text("start")
            await relay(ws, screen.host.send_bytes, allowed)
        except (RuntimeError, WebSocketDisconnect, OSError):
            pass
        finally:
            # End this connection pair completely before permitting another viewer.
            await close(screen.host)
            await close(ws)
