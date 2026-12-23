"""Authenticate Selkies HTTP and WebSocket requests.

Where the installation has a separate address for cloud desktops, they are
only ever streamed from there. A page that comes from inside a desktop then
runs with that address's origin, not the dashboard's, so it cannot use the
session of whoever opened it. The dashboard hands the browser over with a
single-use ticket, and the desktop address keeps its own cookie. Where each
desktop has an address of its own, both are good for that desktop only, so a
page from one desktop cannot reach another either.
"""

import asyncio
import base64
import secrets
import sqlite3
import threading
import time
from contextlib import closing, suppress
from functools import partial
from urllib.parse import urlencode

import aiohttp
from starlette.concurrency import run_in_threadpool
from starlette.responses import (
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)

from .accounts import digest, transaction
from .desktop_spec import BUS, bridge_socket, read_small, valid_id

TICKET_SECONDS = 60
ENTERED = "_am"


async def while_allowed(content, allowed, every=5):
    """What arrives, no longer than access stands, however much or little it is."""
    reading, checked = None, time.monotonic()
    try:
        while True:
            reading = reading or asyncio.ensure_future(content.readany())
            left = checked + every - time.monotonic()
            done, _ = await asyncio.wait([reading], timeout=max(0, left))
            if time.monotonic() - checked >= every:
                if not await run_in_threadpool(allowed):
                    return
                checked = time.monotonic()
            if done:
                chunk, reading = reading.result(), None
                if not chunk:
                    return
                yield chunk
    finally:
        if reading:
            reading.cancel()


class BridgeConnector(aiohttp.UnixConnector):
    """Connects to a socket in a bridge folder without following a link."""

    def __init__(self, path):
        super().__init__(path=str(path))
        self.bridge = path
        self.opening = asyncio.Lock()

    async def _create_connection(self, *args):
        async with self.opening:
            with bridge_socket(self.bridge) as self._path:
                return await super()._create_connection(*args)


class Handover:
    """Single-use tickets that take a signed-in browser to another address.

    place says what a ticket and the session it becomes are good for.
    """

    def __init__(self, accounts):
        self.accounts = accounts
        # Tickets are worth a minute and live in memory. The sessions they become
        # are kept, or every restart of the dashboard would end what is open.
        self.lock = threading.Lock()
        self.tickets = {}
        with transaction(accounts.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS handed_sessions("
                "token BLOB PRIMARY KEY, session BLOB, place TEXT, expires INT)"
            )

    def issue(self, session, place=""):
        """A single-use ticket for the browser that holds this dashboard session."""
        now = time.monotonic()
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.tickets = {k: v for k, v in self.tickets.items() if v[0] > now}
            self.tickets[digest(token)] = (now + TICKET_SECONDS, digest(session), place)
        return token

    def redeem(self, token, lifetime, place=""):
        """Exchange a ticket for a session at the other address. Returns its cookie value."""
        with self.lock:
            entry = self.tickets.pop(digest(token), None) if token else None
            if not entry or entry[0] <= time.monotonic() or entry[2] != place:
                return None
        value = secrets.token_urlsafe(32)
        with transaction(self.accounts.path) as db:
            db.execute("DELETE FROM handed_sessions WHERE expires<=?", (time.time(),))
            # Tied to the dashboard session: signing out there ends it here.
            db.execute(
                "INSERT INTO handed_sessions VALUES(?,?,?,?)",
                (digest(value), entry[1], place, int(time.time() + lifetime)),
            )
        return value

    def holder(self, cookie, place=""):
        """Whose dashboard session this cookie stands for, if it still does."""
        if not cookie:
            return None
        with closing(sqlite3.connect(self.accounts.path, timeout=5)) as db:
            entry = db.execute(
                "SELECT session FROM handed_sessions WHERE token=? AND place=? AND expires>?",
                (digest(cookie), place, time.time()),
            ).fetchone()
        return self.accounts.session_user(entry[0]) if entry else None


def mark(cookie):
    """Stands in the address after signing in, to tell whether the browser kept this cookie."""
    return digest(cookie).hex()[:16]


class Desktop(Handover):
    def __init__(self, accounts, sites, password, managed=None):
        super().__init__(accounts)
        self.managed = managed
        self.sites = sites
        # The internal Selkies listener always expects the primary origin.
        auth = base64.b64encode(("ubuntu:" + password).encode()).decode()
        self.headers = {
            "Host": sites.public_host,
            "Authorization": "Basic " + auth,
            "Origin": sites.public.origin,
        }
        self.base = "http://127.0.0.1:8080"

    def user(self, conn):
        site = conn.state.site
        cookie = conn.cookies.get(site.cookie, "")
        if not site.desktop:
            return self.accounts.user(cookie)
        return self.holder(cookie, site.desk)

    def target(self, conn):
        return conn.path_params.get("desk", "main")

    def connection(self, conn):
        if not self.managed:
            return dict(self.headers), None
        key = self.target(conn)
        if not valid_id(key):
            raise OSError("Unknown desktop")
        root = BUS / key
        secret = read_small(root / "password", 256)
        if not secret:
            raise OSError("Desktop starting")
        auth = base64.b64encode(("ubuntu:" + secret).encode()).decode()
        headers = dict(self.headers, Authorization="Basic " + auth)
        return headers, BridgeConnector(root / "selkies.sock")

    def allowed(self, conn):
        user = self.user(conn)
        if conn.state.site.desk not in ("", self.target(conn)):
            return False
        if self.managed and (
            self.managed.pending == self.target(conn)
            or not self.managed.allowed(self.target(conn), user)
        ):
            return False
        return self.sites.resolve(conn) == conn.state.site and self.sites.permits(
            "desktop_access", user
        )

    async def enter(self, request):
        """On the desktop address: take a ticket, set the cookie, open the desktop."""
        site = request.state.site
        to = request.query_params.get("to", "")
        key = "main" if to == "/desktop/" else to[len("/desktop-") : -1]
        if (
            not site.desktop
            or not (to == "/desktop/" or to.startswith("/desktop-") and to.endswith("/"))
            or not valid_id(key)
            or site.desk not in ("", key)
        ):
            return Response(status_code=404)
        lifetime = self.sites.general["session_hours"] * 3600
        value = await run_in_threadpool(
            self.redeem, request.query_params.get("ticket", ""), lifetime, site.desk
        )
        if not value:
            # Used or expired. The dashboard issues another if still signed in.
            return RedirectResponse(self.sites.dashboard_for(site).origin + to, 303)
        response = RedirectResponse(to + "?" + ENTERED + "=" + mark(value), 303)
        response.set_cookie(
            site.cookie,
            value,
            max_age=lifetime,
            httponly=True,
            secure=site.secure,
            samesite="strict",
        )
        return response

    async def http(self, request):
        key = self.target(request)
        if not valid_id(key) or ("desk" in request.path_params and key == "main"):
            return Response(status_code=404)
        root = "/desktop/" if key == "main" else "/desktop-" + key + "/"
        site = request.state.site
        if site.desk not in ("", key):
            # This address belongs to another desktop.
            return Response(status_code=404)
        if site.desk and request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
            # Another page asks, with the sign-in of whoever has the desktop
            # open. It may lead there, as the dashboard does, and nothing else.
            if request.headers.get("sec-fetch-mode") != "navigate" or request.headers.get("sec-fetch-dest") != "document":
                return Response(status_code=403)
        away = None if site.desktop else self.sites.desktop_for(site, key)
        if (
            request.state.site == self.sites.lan
            and self.sites.direct
            and request.url.path in ("/desktop", root)
        ):
            return RedirectResponse(self.sites.direct.origin + root)
        if away and (
            request.method not in ("GET", "HEAD")
            or request.url.path not in ("/desktop", root)
        ):
            # Desktops are not streamed from the dashboard's own address.
            return Response(status_code=404)
        if not await run_in_threadpool(self.allowed, request):
            if request.url.path != root:
                return Response(status_code=403)
            if not site.desktop:
                return RedirectResponse("/?desktop=" + ("1" if key == "main" else key))
            entered, cookie = request.query_params.get(ENTERED), request.cookies.get(site.cookie, "")
            # The mark stays in the address while the desktop is open. With the cookie
            # it was made for, the sign-in only ended since: get another. (Addresses
            # opened before the mark was one have a 1.)
            if entered and not (cookie and entered in (mark(cookie), "1")):
                # Just signed in here and still not recognised: the browser
                # did not keep the cookie. Stop instead of going in circles.
                return PlainTextResponse(
                    "The browser did not keep the sign-in for the cloud desktop address. Allow cookies for it, then open the desktop from the dashboard again.",
                    403,
                )
            return RedirectResponse(self.sites.dashboard_for(site).origin + root, 303)
        if away:
            # Signed in on the dashboard: hand the browser to the desktop address.
            ticket = self.issue(request.cookies.get(site.cookie, ""), away.desk)
            return RedirectResponse(
                away.origin + "/enter?" + urlencode(dict(ticket=ticket, to=root)), 303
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
                "Desktop offline. Start it in Home → Cloud desktops.", 503
            )
        for key in ("content-type", "accept", "range"):
            if key in request.headers:
                headers[key] = request.headers[key]
        client = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=60),
            connector=connector,
        )
        try:
            answer = await client.request(
                request.method,
                self.base + request.url.path,
                params=[
                    (k, v) for k, v in request.query_params.multi_items() if k != ENTERED
                ],
                headers=headers,
                data=request.stream() if request.method == "POST" else None,
                allow_redirects=False,
            )
        except (aiohttp.ClientError, TimeoutError, OSError):
            await client.close()
            return PlainTextResponse("Desktop is starting. Refresh shortly.", 503)
        except BaseException:
            await client.close()
            raise
        passed = {
            k: v
            for k, v in answer.headers.items()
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

        # So that one that breaks off is not taken for complete. What was
        # compressed is unpacked here and has another length.
        if "content-length" in answer.headers and "content-encoding" not in answer.headers:
            passed["content-length"] = answer.headers["content-length"]

        async def body():
            """As it comes: a program in the desktop decides how much there is."""
            try:
                async for chunk in while_allowed(answer.content, partial(self.allowed, request)):
                    yield chunk
            finally:
                answer.close()
                await client.close()

        return StreamingResponse(body(), answer.status, headers=passed)

    async def websocket(self, ws):
        ws.state.site = self.sites.resolve(ws)
        if (
            ws.state.site is None
            # With a separate desktop address, only that address streams.
            or (not ws.state.site.desktop and self.sites.desktop_for(ws.state.site, self.target(ws)))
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
