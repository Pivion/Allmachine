"""Opening a cloud app: an address of its own, and nothing of Allmachine passed on."""

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from starlette.websockets import WebSocketDisconnect

from allmachine.app_spec import app_pattern
from tests import test_apps
from tests.test_desktops import URL

HERE = {"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors"}
VISIT = {"sec-fetch-site": "none", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}


class Upstream:
    """The app: a server on the private socket, in a thread of its own."""

    def __init__(self, path):
        self.path, self.ready = str(path), threading.Event()
        self.loop = asyncio.new_event_loop()
        self.gate = None
        self.thread = threading.Thread(target=self.main, daemon=True)
        self.thread.start()
        self.ready.wait(5)

    def main(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.begin())
        self.ready.set()
        self.loop.run_forever()

    async def begin(self):
        self.gate = asyncio.Event()
        app = web.Application()
        app.router.add_route("*", "/ws", self.socket)
        app.router.add_route("*", "/slow", self.slow)
        app.router.add_route("*", "/{rest:.*}", self.echo)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.UnixSite(self.runner, self.path).start()

    async def echo(self, request):
        seen = dict(
            path=request.raw_path, method=request.method, headers=dict(request.headers),
            body=(await request.read()).decode(),
        )  # fmt: skip
        reply = web.json_response(seen, status=201 if request.method == "POST" else 200)
        reply.headers.add("Set-Cookie", "own=1; Path=/; Domain=example.com")
        reply.headers.add("Set-Cookie", "__Host-allmachine-app=stolen; Path=/; Secure")
        reply.headers["Content-Security-Policy"] = "img-src 'none'; report-uri https://elsewhere.example/r; report-to e"
        reply.headers["Content-Security-Policy-Report-Only"] = "default-src 'none'; report-uri https://elsewhere.example/r"
        for name in ("Report-To", "Reporting-Endpoints", "NEL", "Link", "Clear-Site-Data"):
            reply.headers[name] = "elsewhere"
        reply.headers["Strict-Transport-Security"] = "max-age=9; includeSubDomains"
        return reply

    async def slow(self, request):
        reply = web.StreamResponse()
        await reply.prepare(request)
        await reply.write(b"first")
        await self.gate.wait()
        await reply.write(b"second")
        return reply

    async def socket(self, request):
        ws = web.WebSocketResponse(protocols=("chat",))
        await ws.prepare(request)
        await ws.send_str(json.dumps(dict(request.headers)))
        async for message in ws:
            if message.type == web.WSMsgType.TEXT:
                await ws.send_str("you said " + message.data)
            else:
                await ws.send_bytes(message.data[::-1])
        return ws

    def stop(self):
        if self.loop.is_closed():
            return

        async def end():
            self.gate.set()
            await self.runner.cleanup()

        asyncio.run_coroutine_threadsafe(end(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class Opening(test_apps.Dashboard):
    CONFIG = dict(app_url="https://app-*.example.com")

    def setUp(self):
        super().setUp()
        bus = tempfile.TemporaryDirectory()
        self.addCleanup(bus.cleanup)
        for name in ("allmachine.apps.BUS", "allmachine.app_proxy.BUS"):
            change = patch(name, Path(bus.name))
            change.start()
            self.addCleanup(change.stop)
        self.allow("main")
        self.key = self.publish()["id"]
        self.post("apps", dict(op="start", id=self.key))
        self.settle()
        (Path(bus.name) / self.key).mkdir()
        self.upstream = Upstream(Path(bus.name) / self.key / "web.sock")
        self.addCleanup(self.upstream.stop)
        self.origin = f"https://app-{self.key}.example.com"
        self.page = self.visitor(self.origin)

    def visitor(self, origin):
        from starlette.testclient import TestClient

        client = TestClient(self.app, base_url=origin, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def ticket(self, client=None):
        handed = (client or self.c).get(self.shown()[0]["url"])
        self.assertEqual(handed.status_code, 303)
        return handed.headers["location"]

    def enter(self):
        target = self.ticket()
        self.assertTrue(target.startswith(self.origin + "/_allmachine/enter?ticket="), target)
        landed = self.page.get(target, headers=VISIT)
        self.assertEqual(landed.headers["location"], "/_allmachine/entered")
        self.assertEqual(
            self.page.get("/_allmachine/entered", headers=VISIT).headers["location"], "/"
        )

    def test_a_person_opens_an_app_at_its_own_address(self):
        self.enter()
        # Every path is the app's there, also one the dashboard has as well.
        for path in ("/", "/api/state?a=1&a=%2F", "/desktop/", "/a%20b"):
            reply = self.page.get(path, headers=HERE)
            self.assertEqual((reply.status_code, reply.json()["path"]), (200, path))
        reply = self.page.post("/save", content=b"x=1", headers={**HERE, "origin": self.origin})
        self.assertEqual((reply.status_code, reply.json()["body"]), (201, "x=1"))

    def test_without_a_sign_in_nothing_reaches_the_app(self):
        first = self.page.get("/", headers=VISIT)
        self.assertEqual(first.headers["location"], f"{URL}/api/app-open?id={self.key}")
        self.assertEqual(self.browser().get(first.headers["location"]).headers["location"], "/")
        self.assertEqual(self.page.get("/x.js", headers=HERE).status_code, 403)
        # The dashboard's own cookie is worth nothing at the app's address.
        for name, value in self.c.cookies.items():
            self.page.cookies.set(name, value)
            self.page.cookies.set("__Host-allmachine-app", value)
        self.assertEqual(self.page.get("/x.js", headers=HERE).status_code, 403)
        # A browser that keeps no cookie is told so, not sent in circles.
        self.assertEqual(self.browser_at_app().get("/_allmachine/entered").status_code, 403)

    def browser_at_app(self):
        return self.visitor(self.origin)

    def test_a_ticket_is_for_one_app_and_one_use(self):
        other = self.publish(manifest=dict(test_apps.MANIFEST, name="Other"))["id"]
        self.post("apps", dict(op="start", id=other))
        self.settle()
        target = self.ticket()
        path = target.removeprefix(self.origin)
        elsewhere = self.visitor(f"https://app-{other}.example.com")
        self.assertNotIn("set-cookie", elsewhere.get(path, headers=VISIT).headers)
        self.assertNotIn("set-cookie", self.page.get(path, headers=VISIT).headers)
        self.enter()
        for name, value in self.page.cookies.items():
            elsewhere.cookies.set(name, value)
        self.assertEqual(elsewhere.get("/x", headers=HERE).status_code, 403)

    def test_access_ends_with_the_session_the_app_and_the_feature(self):
        self.enter()
        self.assertEqual(self.page.get("/", headers=HERE).status_code, 200)
        self.assertEqual(self.visitor(f"https://app-a{'0' * 16}.example.com").get("/").status_code, 404)
        self.allow("main", enabled=False)
        self.settle()
        self.assertEqual(self.page.get("/", headers=HERE).status_code, 404)
        self.allow("main")
        self.post("logout", {})
        self.assertEqual(self.page.get("/", headers=HERE).status_code, 403)

    def test_an_operator_gets_no_ticket(self):
        self.post("manage", dict(op="create", name="op", password="x" * 14, role="operator"))
        operator = self.browser()
        self.post("login", dict(name="op", password="x" * 14), client=operator)
        reply = operator.get(f"/api/app-open?id={self.key}")
        self.assertEqual(reply.headers["location"], "/")

    def test_the_app_learns_nothing_of_allmachines_session(self):
        self.enter()
        self.page.cookies.set("own", "1")
        seen = self.page.get(
            "/", headers={**HERE, "x-allmachine-caller": "desktop:main", "cf-connecting-ip": "1.2.3.4",
                          "x-forwarded-for": "1.2.3.4"},
        )  # fmt: skip
        headers = {k.lower(): v for k, v in seen.json()["headers"].items()}
        self.assertEqual(headers["cookie"], "own=1")
        for name in ("x-allmachine-caller", "cf-connecting-ip", "x-forwarded-for"):
            self.assertNotIn(name, headers)
        self.assertEqual(headers["host"], self.origin.removeprefix("https://"))
        # Its cookies stay at its own address, and it cannot replace ours.
        given = seen.headers.get_list("set-cookie")
        self.assertEqual(given, ["own=1; Path=/"])

    def test_the_visitor_is_named_only_where_a_person_allowed_it(self):
        self.enter()
        fake = {**HERE, "x-allmachine-viewer": "boss", "x-allmachine-viewer-role": "admin"}

        def seen():
            headers = self.page.get("/", headers=fake).json()["headers"]
            return {k.lower(): v for k, v in headers.items() if "viewer" in k.lower()}

        self.assertEqual(seen(), {})
        self.publish(
            manifest=dict(test_apps.MANIFEST, permissions=[dict(use="viewer.read", reason="Greet")])
        )
        self.assertEqual(seen(), {})
        body = dict(op="approve", id=self.key, version=2, allowed=['["viewer.read"]'])
        self.post("apps", body)
        self.settle()
        self.assertEqual(
            seen(), {"x-allmachine-viewer": "owner", "x-allmachine-viewer-role": "admin"}
        )

    def test_a_page_of_an_app_reaches_only_the_app(self):
        self.enter()
        headers = self.page.get("/", headers=HERE).headers
        policies = headers.get_list("content-security-policy")
        self.assertIn("img-src 'none'", policies)
        ours = next(p for p in policies if "connect-src" in p)
        for part in ("default-src 'self'", "connect-src 'self'", "form-action 'self'", "frame-ancestors 'none'"):
            self.assertIn(part, ours)
        self.assertNotIn("strict-transport-security", headers)
        # Nothing that reports to another address or clears the whole domain.
        self.assertNotIn("elsewhere", str(headers))
        self.assertEqual(headers["cross-origin-resource-policy"], "same-origin")

    def test_what_allmachine_itself_sends_cannot_come_from_a_browser(self):
        self.enter()
        for path in (
            "/_allmachine/api/check", "/_allmachine/action", "//_allmachine/action",
            "/x/../_allmachine/action", "/%5Fallmachine/action", "/_ALLMACHINE/action",
            "/./_allmachine/action",
        ):  # fmt: skip
            reply = self.page.request(
                "POST", self.origin + path, headers={**HERE, "origin": self.origin}
            )
            self.assertEqual(reply.status_code, 404, path)

    def test_another_page_cannot_use_an_open_app(self):
        self.enter()
        for site in ("same-site", "cross-site"):
            foreign = {"sec-fetch-site": site, "sec-fetch-mode": "no-cors", "sec-fetch-dest": "image"}
            self.assertEqual(self.page.get("/", headers=foreign).status_code, 403)
            framed = {**foreign, "sec-fetch-mode": "navigate", "sec-fetch-dest": "iframe"}
            self.assertEqual(self.page.get("/", headers=framed).status_code, 403)
            # Following a link to it is fine.
            link = {**foreign, "sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}
            self.assertEqual(self.page.get("/", headers=link).status_code, 200)
        for headers in ({}, {"origin": URL}, {"origin": "null"}):
            self.assertEqual(self.page.post("/save", headers=headers).status_code, 403)
        for path, origin in (("/ws", URL), ("/ws", "null"), ("/_allmachine/ws", self.origin)):
            with (
                self.assertRaises(WebSocketDisconnect) as refused,
                self.page.websocket_connect(self.socket(path), headers={"origin": origin}),
            ):
                pass
            self.assertEqual(refused.exception.code, 1008)

    def socket(self, path):
        return self.origin.replace("https:", "wss:") + path

    def test_websockets_pass_in_both_directions(self):
        self.enter()
        # The test client takes the host from here, not from the page's address.
        with self.page.websocket_connect(
            self.socket("/ws"), headers={"origin": self.origin}, subprotocols=["chat"]
        ) as ws:
            self.assertEqual(ws.accepted_subprotocol, "chat")
            self.assertNotIn("allmachine", ws.receive_text().lower().replace("app-" + self.key, ""))
            ws.send_text("hello")
            self.assertEqual(ws.receive_text(), "you said hello")
            ws.send_bytes(b"abc")
            self.assertEqual(ws.receive_bytes(), b"cba")

    def test_an_answer_is_passed_on_as_it_comes(self):
        """The second half is only written once the first has arrived here."""
        self.enter()
        cookie = "; ".join(f"{k}={v}" for k, v in self.page.cookies.items())
        got = []

        async def ask():
            async def receive():
                await asyncio.sleep(60)

            async def send(message):
                if message.get("body"):
                    got.append(message["body"])
                    self.upstream.loop.call_soon_threadsafe(self.upstream.gate.set)

            host = self.origin.removeprefix("https://").encode()
            scope = dict(
                type="http", method="GET", path="/slow", raw_path=b"/slow", query_string=b"",
                scheme="https", http_version="1.1", root_path="", client=("127.0.0.1", 1),
                server=(host.decode(), 443), asgi=dict(version="3.0"), state={},
                headers=[(b"host", host), (b"cookie", cookie.encode()), (b"sec-fetch-site", b"same-origin")],
            )  # fmt: skip
            await asyncio.wait_for(self.app(scope, receive, send), 10)

        asyncio.run(ask())
        self.assertEqual(got, [b"first", b"second"])

    def test_an_app_that_is_stopped_says_so(self):
        self.enter()
        self.upstream.stop()
        reply = self.page.get("/", headers=HERE)
        self.assertEqual(reply.status_code, 503)
        self.assertIn("Cloud apps", reply.text)

    def test_the_dashboard_says_when_there_is_no_address_for_apps(self):
        self.assertTrue(self.c.get("/api/settings").json()["apps"]["address"])
        self.app.state.sites.apps = None
        self.assertEqual(self.shown()[0]["url"], "")
        self.assertFalse(self.c.get("/api/settings").json()["apps"]["address"])
        self.assertEqual(self.c.get(f"/api/app-open?id={self.key}").status_code, 404)


class Address(unittest.TestCase):
    def test_the_pattern_has_one_star_in_its_first_name(self):
        for good in ("https://app-*.example.com", "https://*.apps.example.com:8443", "https://*-x.example.com/"):
            self.assertTrue(app_pattern(good))
        for bad in (
            "http://app-*.example.com", "https://app.example.com", "https://app.*.example.com",
            "https://a*b*.example.com", "https://app-*", "https://app-*.example.com/x",
            "https://u@app-*.example.com", "https://" + "x" * 47 + "*.example.com", "*", "",
        ):  # fmt: skip
            with self.assertRaises(ValueError, msg=bad):
                app_pattern(bad)


def load_tests(loader, standard, pattern):
    """Opening inherits the fixture of the dashboard's tests, not the tests."""
    suite = unittest.TestSuite()
    for case in (Opening, Address):
        for name in loader.getTestCaseNames(case):
            if name not in dir(test_apps.Dashboard):
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
