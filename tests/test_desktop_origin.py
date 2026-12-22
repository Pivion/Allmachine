"""Cloud desktops are streamed from their own address, apart from the dashboard."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import graphics
from allmachine.accounts import Accounts
from allmachine.desktops import Desktops
from allmachine.server import create_app

URL = "https://desk.example.com"
DESK = "https://desk.example.com:8443"
NODE = "/dev/dri/renderD128"
OPTIONS = dict(
    software=False,
    control="off",
    gpu="",
    workspace=True,
    apps=[],
    packages=[],
)


class DesktopAddress(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.path = base / "state.sqlite"
        gpu = graphics.Graphics(
            base / "gpu", dict(node=NODE, render=True, encode=True), [NODE], lambda: None
        )
        running = {}

        def fake(request):
            if request["op"] == "list":
                return dict(running)
            if request["op"] == "abilities":
                return dict(update=False, deploy=False)
            running[request["id"]] = dict(state="running", health="healthy", outdated=False)
            return {}

        Accounts(self.path, setup_token="example-token")
        self.d = Desktops(self.path, gpu, fake)
        with (
            patch("allmachine.server.ManagedDesktops", return_value=self.d),
            patch.object(self.d, "start"),
        ):
            self.app = create_app(
                dict(
                    url=URL,
                    desktop_url=DESK,
                    managed_desktops=True,
                    graphics=gpu,
                    storage={"local": str(base)},
                ),
                self.path,
                setup_token="example-token",
            )
        self.c = self.client(URL)
        creds = dict(name="owner", password="test-only-temp-password")
        self.post("setup", dict(**creds, token="example-token"))
        self.post(
            "manage",
            dict(op="create", name="operator", password=creds["password"], role="operator"),
        )
        self.op = self.client(URL)
        self.post("login", dict(creds, name="operator"), client=self.op)
        options = dict(self.d.items["main"]["options"]) if "main" in self.d.items else OPTIONS
        self.key = self.post(
            "desktops", dict(op="create", name="QA", access="admin", options=options)
        ).json()["id"]
        self.root = "/desktop-" + self.key + "/"

    def client(self, url):
        client = TestClient(self.app, base_url=url, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def post(self, action, body, code=200, client=None):
        r = (client or self.c).post("/api/" + action, json=body, headers={"origin": URL})
        self.assertEqual(r.status_code, code, r.text[:130])
        return r

    def enter(self, dashboard, desk):
        """Open the desktop from the dashboard and follow the hand-over."""
        handed = dashboard.get(self.root)
        self.assertEqual(handed.status_code, 303)
        target = handed.headers["location"]
        self.assertTrue(target.startswith(DESK + "/enter?"), target)
        landed = desk.get(target)
        self.assertEqual(landed.status_code, 303)
        self.assertEqual(landed.headers["location"], self.root + "?_am=1")
        return target

    def test_desktops_are_streamed_only_from_their_own_address(self):
        desk = self.client(DESK)
        # The dashboard address no longer serves anything from a desktop.
        self.assertEqual(self.c.get(self.root + "assets/app.js").status_code, 404)
        self.assertEqual(
            self.c.post(self.root + "upload", headers={"origin": URL}).status_code, 404
        )
        with (
            self.assertRaises(WebSocketDisconnect),
            self.c.websocket_connect(self.root + "ws", headers={"origin": URL}),
        ):
            pass
        target = self.enter(self.c, desk)
        # Signed in there: the desktop is reached (503: nothing is running here).
        self.assertEqual(desk.get(self.root + "?_am=1").status_code, 503)
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 503)
        # A ticket works once. A second use is sent back to the dashboard.
        again = self.client(DESK).get(target)
        self.assertEqual(again.headers["location"], URL + self.root)
        self.assertNotIn("set-cookie", again.headers)

    def test_the_desktop_address_serves_nothing_of_the_dashboard(self):
        desk = self.client(DESK)
        self.enter(self.c, desk)
        for path in ("/", "/app.js", "/api/state", "/api/settings", "/terminal.html"):
            self.assertEqual(desk.get(path).status_code, 404, path)
        for origin in (DESK, URL):
            self.assertEqual(
                desk.post("/api/login", json={}, headers={"origin": origin}).status_code,
                404,
            )
        for path in ("/api/terminal/vm", "/api/remote/vm", "/api/share"):
            with (
                self.assertRaises(WebSocketDisconnect),
                desk.websocket_connect(path, headers={"origin": DESK}),
            ):
                pass
        # A page there cannot post to the dashboard either: its origin is refused.
        self.post("desktops", dict(op="stop", id=self.key))
        refused = self.c.post(
            "/api/desktops", json=dict(op="start", id=self.key), headers={"origin": DESK}
        )
        self.assertEqual(refused.status_code, 403)

    def test_the_dashboard_cookie_is_worth_nothing_there(self):
        # Cookies ignore ports, so the browser sends the dashboard's along.
        desk = self.client(DESK)
        for name, value in self.c.cookies.items():
            desk.cookies.set(name, value)
        self.assertTrue(desk.cookies)
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 403)
        self.assertEqual(desk.get(self.root).headers["location"], URL + self.root)
        # And a browser that drops the new cookie is told so, not sent in circles.
        self.assertEqual(desk.get(self.root + "?_am=1").status_code, 403)

    def test_access_follows_the_dashboard_session(self):
        desk = self.client(DESK)
        # No access to the desktop, no ticket.
        self.assertEqual(self.op.get(self.root).headers["location"], "/?desktop=" + self.key)
        ticket = parse_qs(urlsplit(self.c.get(self.root).headers["location"]).query)
        self.assertEqual(ticket["to"], [self.root])
        self.enter(self.c, desk)
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 503)
        with (
            self.assertRaises(WebSocketDisconnect),
            desk.websocket_connect(self.root + "ws", headers={"origin": URL}),
        ):
            pass
        # Signing out of the dashboard ends the desktop address's session too.
        self.post("logout", {})
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 403)

    def test_the_client_is_told_each_desktop_by_name(self):
        mine = self.c.get("/api/client-info").json()["desktops"]
        self.assertIn(dict(name="QA", url=self.root), mine)
        theirs = self.op.get("/api/client-info").json()["desktops"]
        self.assertNotIn("QA", [d["name"] for d in theirs])
        self.assertEqual(
            [d["url"] for d in theirs],
            ["/desktop/"] if self.d.items["main"]["access"] == "shared" else [],
        )

    def test_programs_state_their_protocol_and_are_told_when_it_does_not_fit(self):
        from allmachine import release
        from allmachine.common import PROTOCOL, PROTOCOL_HEADER

        def info(value, path="/api/client-info"):
            headers = {} if value is None else {PROTOCOL_HEADER: str(value)}
            return self.c.get(path, headers=headers)

        # A browser, and a client from before the number existed, send none.
        self.assertEqual(info(None).status_code, 200)
        answer = info(PROTOCOL)
        self.assertEqual(
            answer.json()["protocol"],
            dict(current=PROTOCOL, minimum=release.PROTOCOL_MINIMUM),
        )
        newer = info(PROTOCOL + 1)
        self.assertEqual(newer.status_code, 426)
        self.assertIn("Update the server", newer.json()["error"])
        self.assertEqual(info("one").status_code, 426)
        with patch.object(release, "PROTOCOL_MINIMUM", PROTOCOL + 1), patch(
            "allmachine.server.PROTOCOL_MINIMUM", PROTOCOL + 1
        ):
            old = info(PROTOCOL)
            self.assertEqual(old.status_code, 426)
            self.assertIn("Update the client", old.json()["error"])
            # It can still ask for the update that would fix that.
            self.assertNotEqual(info(PROTOCOL, "/api/launcher-version").status_code, 426)
            with (
                self.assertRaises(WebSocketDisconnect),
                self.c.websocket_connect(
                    "/api/screen", headers={PROTOCOL_HEADER: str(PROTOCOL), "origin": URL}
                ),
            ):
                pass

    def test_enter_only_leads_to_a_desktop(self):
        desk = self.client(DESK)
        for to in ("/", "//evil.example/", "https://evil.example/", "/desktop-../", "/api/state"):
            self.assertEqual(desk.get("/enter", params=dict(ticket="x", to=to)).status_code, 404)
        # On the dashboard address it does not exist.
        self.assertEqual(self.c.get("/enter", params=dict(ticket="x", to="/desktop/")).status_code, 404)


if __name__ == "__main__":
    unittest.main()
