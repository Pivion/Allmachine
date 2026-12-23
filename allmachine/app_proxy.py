"""Open cloud apps, each at an address of its own.

The whole address belongs to the app, except what is below /_allmachine/. An
app is code nobody has reviewed, and its pages run in the browser of someone
who is signed in here. So the app never sees the session it is opened with,
its pages can reach the app and nothing else, and no other page can reach the
app through that browser.
"""

import asyncio
import posixpath
from contextlib import suppress
from functools import partial
from urllib.parse import quote, urlencode

import aiohttp
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import (
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.websockets import WebSocket
from yarl import URL

from .desktop_spec import BUS
from .stream import BridgeConnector, Handover, while_allowed

OWN = "/_allmachine"
RECHECK = 5  # seconds between two looks whether access still stands
HOP = frozenset(
    "connection keep-alive proxy-authenticate proxy-authorization proxy-connection "
    "te trailer transfer-encoding upgrade".split()
)
# Who visits from where is the proxies' knowledge, not the app's.
PRIVATE = ("x-allmachine-", "cf-", "cdn-", "x-forwarded-", "x-real-ip", "forwarded", "true-client-ip")
REPLACED = frozenset(
    "strict-transport-security alt-svc referrer-policy x-frame-options "
    "cross-origin-resource-policy x-content-type-options "
    # These reach beyond the app's own address: they clear what the browser keeps
    # for the whole domain, or have it report or fetch from anywhere.
    "clear-site-data content-security-policy-report-only "
    "report-to reporting-endpoints nel link".split()
)
# The app's container has no network, and its pages do not get one either:
# nothing is loaded from, sent to or framed by any other address.
POLICY = (
    "default-src 'self' data: blob: 'unsafe-inline' 'unsafe-eval'; connect-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
)


def reserved(path):
    """Whether an app might take this path for one of Allmachine's own."""
    plain = posixpath.normpath("/" + path.lstrip("/")).lower()
    return plain == OWN or plain.startswith(OWN + "/")


def own_cookie(name):
    return name.strip().lower().removeprefix("__host-").startswith("allmachine")


def onward(conn, site, viewer=None):
    """The headers of a browser as the app gets them."""
    result = []
    for name, value in conn.headers.items():
        if name in HOP or name in ("host", "cookie") or name.startswith(PRIVATE):
            continue
        if name.startswith("sec-websocket-"):
            continue
        result.append((name, value))
    cookies = [
        part.strip()
        for line in conn.headers.getlist("cookie")
        for part in line.split(";")
        if part.strip() and not own_cookie(part.split("=")[0])
    ]
    if cookies:
        result.append(("cookie", "; ".join(cookies)))
    result.append(("host", site.origin.split("://")[1]))
    result.append(("x-forwarded-proto", "https"))
    if viewer:
        # What a browser sent under these names was left out above.
        result.append(("x-allmachine-viewer", quote(viewer["name"])))
        result.append(("x-allmachine-viewer-role", viewer["role"]))
    return result


def back(headers):
    """The headers of an app's answer as the browser gets them."""
    result = []
    for name, value in headers.items():
        name = name.lower()
        if name in HOP or name in REPLACED:
            continue
        if name == "content-security-policy":
            # An app may be stricter with its own pages, but not have them report elsewhere.
            value = ", ".join(
                "; ".join(
                    part.strip()
                    for part in policy.split(";")
                    if part.strip() and not part.strip().lower().startswith("report-")
                )
                for policy in value.split(",")
            )
        if name == "set-cookie":
            if own_cookie(value.split("=")[0]):
                continue
            # A cookie for the whole domain would reach the other sites on it.
            value = "; ".join(
                part.strip()
                for part in value.split(";")
                if not part.strip().lower().startswith("domain")
            )
        result.append((name.encode("latin-1"), value.encode("utf-8", "surrogateescape")))
    return [
        *result,
        (b"content-security-policy", POLICY.encode()),
        # Not no-referrer: forms would then be sent without their origin.
        (b"referrer-policy", b"same-origin"),
        (b"x-frame-options", b"DENY"),
        (b"x-content-type-options", b"nosniff"),
        (b"cross-origin-resource-policy", b"same-origin"),
    ]


class AppProxy(Handover):
    def __init__(self, accounts, sites, apps):
        super().__init__(accounts)
        self.sites, self.apps = sites, apps

    def link(self, session, key):
        """Where the dashboard sends a browser that may open this app."""
        ticket = self.issue(session, key)
        return self.sites.app_site(key).origin + OWN + "/enter?" + urlencode(dict(ticket=ticket))

    def allowed(self, conn, site):
        user = self.holder(conn.cookies.get(site.cookie, ""), site.app)
        return self.apps.opens(site.app, user)

    def viewer(self, conn, site):
        """Who has the app open, where a person let it know."""
        if self.apps.holds(site.app, "viewer.read"):
            return self.holder(conn.cookies.get(site.cookie, ""), site.app)
        return None

    async def __call__(self, scope, receive, send, site):
        if scope["type"] == "websocket":
            await self.websocket(WebSocket(scope, receive, send), site)
        else:
            request = Request(scope, receive, send)
            await (await self.http(request, site))(scope, receive, send)

    async def http(self, request, site):
        path = request.url.path
        if not self.apps.exists(site.app):
            return PlainTextResponse("There is no app at this address.", 404)
        if path == OWN + "/enter" and request.method == "GET":
            return await run_in_threadpool(self.enter, request, site)
        granted = await run_in_threadpool(self.allowed, request, site)
        if path == OWN + "/entered" and request.method == "GET":
            if granted:
                return RedirectResponse("/", 303)
            # Just signed in and still not recognised. Stop, not in circles.
            return PlainTextResponse(
                "The browser did not keep the sign-in for this app's address. Allow cookies for it, then open the app from the dashboard again.",
                403,
            )
        if reserved(path):
            return Response(status_code=404)
        visit = (
            request.method == "GET"
            and request.headers.get("sec-fetch-mode", "navigate") == "navigate"
            and request.headers.get("sec-fetch-dest", "document") == "document"
        )
        if not visit and request.headers.get("sec-fetch-site", "same-origin") not in (
            "same-origin",
            "none",
        ):
            # Another page, using the sign-in of whoever has it open.
            return Response(status_code=403)
        if (
            request.method not in ("GET", "HEAD")
            and request.headers.get("origin") != site.origin
        ):
            return Response(status_code=403)
        if not granted:
            if not visit:
                return Response(status_code=403)
            home = self.sites.dashboard_for(site).origin
            return RedirectResponse(home + "/api/app-open?" + urlencode(dict(id=site.app)), 303)
        return await self.forward(request, site)

    def enter(self, request, site):
        lifetime = self.sites.general["session_hours"] * 3600
        value = self.redeem(request.query_params.get("ticket", ""), lifetime, site.app)
        response = RedirectResponse(OWN + "/entered" if value else "/", 303)
        if value:
            response.set_cookie(
                site.cookie,
                value,
                max_age=lifetime,
                httponly=True,
                secure=site.secure,
                # Strict would be left out when following a link from another
                # site. What other pages may do is checked above.
                samesite="lax",
            )
        return response

    def client(self, site):
        return aiohttp.ClientSession(
            connector=BridgeConnector(BUS / site.app / "web.sock"),
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
            auto_decompress=False,
            skip_auto_headers=("User-Agent", "Accept", "Accept-Encoding", "Content-Type"),
            cookie_jar=aiohttp.DummyCookieJar(),
        )

    @staticmethod
    def address(conn):
        raw = conn.scope.get("raw_path") or conn.scope["path"].encode()
        query = conn.scope["query_string"]
        path = raw.split(b"?")[0] + (b"?" + query if query else b"")
        return URL("http://app" + path.decode("latin-1"), encoded=True)

    async def forward(self, request, site):
        client = self.client(site)
        has_body = request.method not in ("GET", "HEAD") or "content-length" in request.headers
        try:
            answer = await client.request(
                request.method,
                self.address(request),
                headers=onward(request, site, await run_in_threadpool(self.viewer, request, site)),
                data=request.stream() if has_body else None,
                allow_redirects=False,
            )
        except (aiohttp.ClientError, TimeoutError, OSError):
            await client.close()
            return PlainTextResponse(
                "This app is not running. Start it in the dashboard: Home, Cloud apps.", 503
            )
        except BaseException:
            await client.close()
            raise

        async def body():
            """As it comes, and no longer than access stands."""
            allowed = partial(self.allowed, request, site)
            try:
                async for chunk in while_allowed(answer.content, allowed, RECHECK):
                    yield chunk
            except (aiohttp.ClientError, OSError):
                pass
            finally:
                answer.close()
                await client.close()

        response = StreamingResponse(body(), answer.status)
        response.raw_headers = back(answer.headers)
        return response

    async def websocket(self, ws, site):
        if (
            reserved(ws.url.path)
            or ws.headers.get("origin") != site.origin
            or not self.apps.exists(site.app)
            or not await run_in_threadpool(self.allowed, ws, site)
        ):
            await ws.close(code=1008)
            return
        try:
            async with self.client(site) as client, client.ws_connect(
                self.address(ws),
                headers=onward(ws, site, await run_in_threadpool(self.viewer, ws, site)),
                protocols=ws.scope["subprotocols"],
                max_msg_size=32 * 1024 * 1024,
            ) as upstream:
                await ws.accept(subprotocol=upstream.protocol)

                async def send():
                    while True:
                        message = await ws.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        if message.get("bytes") is not None:
                            await upstream.send_bytes(message["bytes"])
                        else:
                            await upstream.send_str(message["text"])

                async def receive():
                    async for message in upstream:
                        if message.type == aiohttp.WSMsgType.TEXT:
                            await ws.send_text(message.data)
                        elif message.type == aiohttp.WSMsgType.BINARY:
                            await ws.send_bytes(message.data)
                        else:
                            return

                async def recheck():
                    while await run_in_threadpool(self.allowed, ws, site):
                        await asyncio.sleep(RECHECK)

                tasks = [asyncio.create_task(part()) for part in (send, receive, recheck)]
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
