"""Cloud desktops are streamed from their own address, one for all or one for each."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import graphics
from allmachine.accounts import Accounts, transaction
from allmachine.desktops import Desktops
from allmachine.server import create_app
from allmachine.sites import Sites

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


class Installation(unittest.TestCase):
    ADDRESS = DESK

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
        self.config = dict(
            url=URL,
            desktop_url=self.ADDRESS,
            lan_ip="192.168.1.5",
            lan_cert=dict(pem="x", fingerprint="x"),
            managed_desktops=True,
            graphics=gpu,
            storage={"local": str(base)},
        )
        self.start()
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

    def start(self):
        """The dashboard, new or started again: what it kept is in its database."""
        with (
            patch("allmachine.server.ManagedDesktops", return_value=self.d),
            patch.object(self.d, "start"),
        ):
            self.app = create_app(dict(self.config), self.path, setup_token="example-token")

    def restarted(self, client):
        """The same browser after a restart of the dashboard, with its cookies."""
        after = self.client(str(client.base_url))
        for cookie in client.cookies.jar:
            after.cookies.set(cookie.name, cookie.value)
        return after

    def client(self, url):
        client = TestClient(self.app, base_url=url, follow_redirects=False)
        self.addCleanup(client.close)
        return client

    def post(self, action, body, code=200, client=None):
        r = (client or self.c).post("/api/" + action, json=body, headers={"origin": URL})
        self.assertEqual(r.status_code, code, r.text[:130])
        return r

class DesktopAddress(Installation):
    def enter(self, dashboard, desk):
        """Open the desktop from the dashboard and follow the hand-over."""
        handed = dashboard.get(self.root)
        self.assertEqual(handed.status_code, 303)
        target = handed.headers["location"]
        self.assertTrue(target.startswith(DESK + "/enter?"), target)
        landed = desk.get(target)
        self.assertEqual(landed.status_code, 303)
        self.landed = landed.headers["location"]
        self.assertTrue(self.landed.startswith(self.root + "?_am="), self.landed)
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

    def test_an_open_desktop_outlives_a_restart_of_the_dashboard(self):
        desk = self.client(DESK)
        self.enter(self.c, desk)
        page = self.landed
        self.start()
        desk = self.restarted(desk)
        # The page loads itself again, at the address it was opened with.
        self.assertEqual(desk.get(page).status_code, 503)
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 503)
        # Signing out of the dashboard still ends it, also after the restart.
        self.c = self.restarted(self.c)
        self.post("logout", {})
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 403)

    def end_sessions(self):
        with transaction(self.path) as db:
            self.assertEqual(db.execute("UPDATE handed_sessions SET expires=0").rowcount, 1)

    def test_a_sign_in_that_ended_is_renewed_and_not_blamed_on_the_browser(self):
        desk = self.client(DESK)
        self.enter(self.c, desk)
        page = self.landed
        self.end_sessions()
        # Its cookie is there and only unknown now: the dashboard hands it over again.
        again = desk.get(page)
        self.assertEqual((again.status_code, again.headers.get("location")), (303, URL + self.root))
        self.enter(self.c, desk)
        self.assertEqual(desk.get(self.landed).status_code, 503)
        # An address from before this told them apart.
        self.end_sessions()
        self.assertEqual(desk.get(self.root + "?_am=1").status_code, 303)
        # A browser that keeps none, or still has an older one, is told so and not sent in circles.
        fresh = self.landed
        for name, value in ((None, None), ("__Host-allmachine-desktop", "older")):
            other = self.client(DESK)
            if name:
                other.cookies.set(name, value)
            self.assertIn("did not keep the sign-in", other.get(fresh).text)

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


class OwnAddresses(Installation):
    """DESKTOP_URL with a *: each desktop at an address of its own."""

    ADDRESS = "https://desk-*.example.com"

    def setUp(self):
        super().setUp()
        self.sites = self.app.state.sites
        self.other = self.post(
            "desktops", dict(op="create", name="Other", access="admin", options=dict(self.d.items[self.key]["options"]))
        ).json()["id"]

    def at(self, key):
        return self.client(f"https://desk-{key}.example.com")

    def root_of(self, key):
        return "/desktop/" if key == "main" else f"/desktop-{key}/"

    def enter(self, key, desk=None):
        handed = self.c.get(self.root_of(key))
        self.assertEqual(handed.status_code, 303)
        target = handed.headers["location"]
        self.assertTrue(target.startswith(f"https://desk-{key}.example.com/enter?"), target)
        desk = desk or self.at(key)
        landed = desk.get(target)
        self.assertTrue(landed.headers["location"].startswith(self.root_of(key) + "?_am="))
        return desk, target

    def test_each_desktop_opens_at_its_own_address(self):
        for key in ("main", self.key, self.other):
            desk, target = self.enter(key)
            # 503: the desktop is reached, and nothing is running here.
            self.assertEqual(desk.get(self.root_of(key) + "?_am=1").status_code, 503)
            self.assertEqual(desk.get("/").headers["location"], self.root_of(key))
            self.assertIn("__Host-allmachine-desktop", desk.cookies)
            # A ticket works once.
            self.assertNotIn("set-cookie", self.at(key).get(target).headers)
        # The dashboard's own address streams none of them.
        self.assertEqual(self.c.get(self.root + "assets/app.js").status_code, 404)
        with self.assertRaises(WebSocketDisconnect), self.c.websocket_connect(self.root + "ws", headers={"origin": URL}):
            pass

    def test_a_sign_in_is_good_for_one_desktop(self):
        desk, _ = self.enter(self.key)
        value = desk.cookies["__Host-allmachine-desktop"]
        # The other desktop is not at this address, though the person may open it.
        for path in (self.root_of(self.other), self.root_of(self.other) + "assets/app.js", "/desktop/", "/desktop"):
            self.assertEqual(desk.get(path).status_code, 404, path)
        with self.assertRaises(WebSocketDisconnect), desk.websocket_connect(
            self.root_of(self.other) + "ws", headers={"origin": f"https://desk-{self.key}.example.com"}
        ):
            pass
        # Nor is the cookie worth anything at the address of the other.
        other = self.at(self.other)
        other.cookies.set("__Host-allmachine-desktop", value)
        self.assertEqual(other.get(self.root_of(self.other) + "assets/app.js").status_code, 403)
        self.assertEqual(other.get(self.root_of(self.other)).headers["location"], URL + self.root_of(self.other))

    def test_each_sign_in_outlives_a_restart_for_its_own_desktop(self):
        desk, _ = self.enter(self.key)
        self.start()
        desk = self.restarted(desk)
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 503)
        other = self.at(self.other)
        other.cookies.set("__Host-allmachine-desktop", desk.cookies["__Host-allmachine-desktop"])
        self.assertEqual(other.get(self.root_of(self.other) + "assets/app.js").status_code, 403)

    def test_a_ticket_is_for_one_desktop(self):
        ticket = parse_qs(urlsplit(self.c.get(self.root).headers["location"]).query)["ticket"][0]
        other, root = self.at(self.other), self.root_of(self.other)
        self.assertEqual(other.get("/enter", params=dict(ticket=ticket, to=self.root)).status_code, 404)
        refused = other.get("/enter", params=dict(ticket=ticket, to=root))
        self.assertEqual(refused.headers["location"], URL + root)
        self.assertNotIn("set-cookie", refused.headers)

    def test_a_page_of_another_desktop_can_only_lead_to_it(self):
        desk, _ = self.enter(self.key)

        def asked(path, site, mode, dest):
            headers = {"sec-fetch-site": site, "sec-fetch-mode": mode, "sec-fetch-dest": dest}
            return desk.get(self.root + path, headers=headers).status_code

        self.assertEqual(asked("assets/app.js", "same-origin", "no-cors", "script"), 503)
        self.assertEqual(asked("", "same-site", "navigate", "document"), 503)
        for site in ("same-site", "cross-site"):
            self.assertEqual(asked("assets/app.js", site, "no-cors", "script"), 403)
            self.assertEqual(asked("", site, "cors", "empty"), 403)
            self.assertEqual(asked("", site, "navigate", "iframe"), 403)
        for origin in (URL, f"https://desk-{self.other}.example.com"):
            self.assertEqual(desk.post(self.root + "upload", headers={"origin": origin}).status_code, 403)
            with self.assertRaises(WebSocketDisconnect), desk.websocket_connect(self.root + "ws", headers={"origin": origin}):
                pass

    def test_it_serves_nothing_of_the_dashboard_and_ends_with_its_session(self):
        desk, _ = self.enter(self.key)
        for path in ("/app.js", "/api/state", "/api/settings", "/notes.html"):
            self.assertEqual(desk.get(path).status_code, 404, path)
        self.assertEqual(self.op.get(self.root).headers["location"], "/?desktop=" + self.key)
        self.post("logout", {})
        self.assertEqual(desk.get(self.root + "assets/app.js").status_code, 403)

    def test_only_names_of_desktops_are_answered(self):
        for host in ("desk-x", "desk-", "desk-dx", "desk-main.evil", "desk-main-desk-main"):
            self.assertEqual(self.client(f"https://{host}.example.com").get("/desktop/").status_code, 400, host)
        # One that has the form of an ID but does not exist gets nobody in.
        ghost = "d" + "0" * 16
        self.assertEqual(self.at(ghost).get(self.root_of(ghost)).headers["location"], URL + self.root_of(ghost))
        self.assertEqual(self.c.get(self.root_of(ghost)).headers["location"], "/?desktop=" + ghost)

    def test_the_network_address_is_shared_as_before(self):
        self.assertEqual(self.sites.desktop_for(self.sites.direct, self.key), self.sites.desk_direct)
        self.assertEqual(self.sites.desk_direct.desk, "")
        self.assertEqual(self.sites.desktop_for(self.sites.public, self.key).desk, self.key)
        self.assertEqual(self.sites.dashboard_for(self.sites.desk_site(self.key)).origin, URL)

    def test_the_dashboard_cannot_have_a_desktops_address(self):
        network = self.sites.network
        body = dict(section="network", values=dict(primary=URL, aliases=["https://desk-main.example.com"], lan_enabled=True, lan_http=True))
        with self.assertRaises(HTTPException) as refused:
            self.sites.save(body, self.sites.public)
        self.assertIn("cloud desktop", refused.exception.detail)
        self.assertEqual(self.sites.network, network)
        for public, desktops in (
            ("https://desk-main.example.com", self.ADDRESS), (URL, "https://*.*.example.com"),
            (URL, "http://desk-*.example.com"), (URL, "https://desk.*.example.com"), (URL, "https://desk-*.example.com/x"),
        ):
            with self.assertRaisesRegex(ValueError, "DESKTOP_URL", msg=desktops):
                Sites(public, None, self.path, desktop_url=desktops)


if __name__ == "__main__":
    unittest.main()
