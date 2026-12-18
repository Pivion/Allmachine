"""Authenticate Selkies HTTP and WebSocket requests on the dashboard origin."""

import asyncio
import base64
from contextlib import suppress

import aiohttp
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse, RedirectResponse, Response

from .desktop_spec import BUS, valid_id


class Desktop:
    def __init__(self, accounts, sites, password, managed=None):
        self.managed = managed
        self.accounts = accounts
        self.sites = sites
        # The internal Selkies listener always expects the primary origin.
        auth = base64.b64encode(("ubuntu:" + password).encode()).decode()
        self.headers = {
            "Host": sites.public_host,
            "Authorization": "Basic " + auth,
            "Origin": sites.public.origin,
        }
        self.base = "http://127.0.0.1:8080"

    def target(self, conn):
        return conn.path_params.get("desk", "main")

    def connection(self, conn):
        if not self.managed:
            return dict(self.headers), None
        key = self.target(conn)
        if not valid_id(key):
            raise OSError("Unknown desktop")
        root = BUS / key
        secret = (root / "password").read_text()
        if not secret:
            raise OSError("Desktop starting")
        auth = base64.b64encode(("ubuntu:" + secret).encode()).decode()
        headers = dict(self.headers, Authorization="Basic " + auth)
        return headers, aiohttp.UnixConnector(path=str(root / "selkies.sock"))

    def allowed(self, conn):
        user = self.accounts.user(conn.cookies.get(conn.state.site.cookie, ""))
        if self.managed and (
            self.managed.pending == self.target(conn)
            or not self.managed.allowed(self.target(conn), user)
        ):
            return False
        return self.sites.resolve(conn) == conn.state.site and self.sites.permits(
            "desktop_access", user
        )

    async def http(self, request):
        key = self.target(request)
        if not valid_id(key) or ("desk" in request.path_params and key == "main"):
            return Response(status_code=404)
        root = "/desktop/" if key == "main" else "/desktop-" + key + "/"
        if (
            request.state.site == self.sites.lan
            and self.sites.direct
            and request.url.path in ("/desktop", root)
        ):
            return RedirectResponse(self.sites.direct.origin + root)
        if not await run_in_threadpool(self.allowed, request):
            return (
                RedirectResponse("/?desktop=" + ("1" if key == "main" else key))
                if request.url.path == root
                else Response(status_code=403)
            )
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("origin") != request.state.site.origin
        ):
            return Response(status_code=403)
        if request.url.path == "/desktop":
            return RedirectResponse("/desktop/")
        try:
            headers, connector = self.connection(request)
        except OSError:
            return PlainTextResponse(
                "Desktop offline. Start it in Settings → Desktops.", 503
            )
        for key in ("content-type", "accept", "range"):
            if key in request.headers:
                headers[key] = request.headers[key]
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=60), connector=connector
            ) as client:
                async with client.request(
                    request.method,
                    self.base + request.url.path,
                    params=request.query_params,
                    headers=headers,
                    data=request.stream() if request.method == "POST" else None,
                    allow_redirects=False,
                ) as response:
                    passed = {
                        k: v
                        for k, v in response.headers.items()
                        if k.lower()
                        in (
                            "content-type",
                            "content-disposition",
                            "cross-origin-opener-policy",
                            "cross-origin-embedder-policy",
                            "content-range",
                            "accept-ranges",
                            "content-security-policy",
                        )
                    }
                    return Response(
                        await response.read(),
                        status_code=response.status,
                        headers=passed,
                    )
        except (aiohttp.ClientError, TimeoutError, OSError):
            return PlainTextResponse("Desktop is starting. Refresh shortly.", 503)

    async def websocket(self, ws):
        ws.state.site = self.sites.resolve(ws)
        if (
            ws.state.site is None
            or ws.headers.get("origin") != ws.state.site.origin
            or not await run_in_threadpool(self.allowed, ws)
        ):
            await ws.close(code=1008)
            return
        try:
            headers, connector = self.connection(ws)
            async with aiohttp.ClientSession(connector=connector) as client:
                async with client.ws_connect(
                    self.base + ws.url.path,
                    params=ws.query_params,
                    headers=headers,
                    protocols=ws.scope["subprotocols"],
                    max_msg_size=32 * 1024 * 1024,
                ) as upstream:
                    await ws.accept(subprotocol=upstream.protocol)

                    async def send():
                        while True:
                            msg = await ws.receive()
                            if msg["type"] == "websocket.disconnect":
                                return
                            if msg.get("bytes") is not None:
                                await upstream.send_bytes(msg["bytes"])
                            else:
                                await upstream.send_str(msg["text"])

                    async def receive():
                        async for msg in upstream:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                await ws.send_text(msg.data)
                            elif msg.type == aiohttp.WSMsgType.BINARY:
                                await ws.send_bytes(msg.data)
                            else:
                                return

                    async def revalidate():
                        while True:
                            await asyncio.sleep(5)
                            if not await run_in_threadpool(self.allowed, ws):
                                return

                    tasks = [
                        asyncio.create_task(f()) for f in (send, receive, revalidate)
                    ]
                    try:
                        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
        except (aiohttp.ClientError, TimeoutError, OSError):
            pass
        finally:
            with suppress(RuntimeError, OSError):
                await ws.close()
