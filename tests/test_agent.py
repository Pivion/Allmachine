import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import client, worker
from allmachine.server import create_app

URL = "https://work.example.org"
ORIGIN = {"origin": URL}
KEY = "a" * 42
DESKTOP = "wss://work.example.org/api/remote/client"
HOST = "wss://work.example.org/api/screen"


class AgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "Parent" / "Project").mkdir(parents=True)
        self.app = create_app(
            dict(
                url=URL,
                storage={"local": str(self.root / "Parent")},
                machines={"client": dict(name="Desktop", token=KEY)},
            ),
            self.root / "db.sqlite",
            setup_token="bootstrap",
        )
        self.q = self.app.state.queue
        self.c = self.enterContext(TestClient(self.app, base_url=URL))
        self.c.post(
            "/api/setup",
            headers=ORIGIN,
            json=dict(name="owner", password="test-only-password", token="bootstrap"),
        ).raise_for_status()
        self.c.post(
            "/api/storage",
            headers=ORIGIN,
            json=dict(op="add", storage=dict(name="Projects", kind="local")),
        ).raise_for_status()
        self.body = dict(
            action="run",
            machine="client",
            project="Project",
            argv=[sys.executable, "-c", "print('allmachine-ok')"],
        )

    def request(self, **kwargs):
        return self.q.agents.request(self.q, kwargs)

    def offer(self, session=None):
        return self.q.tick(
            dict(
                machine="client",
                projects={"Project": []},
                mounted=True,
                work_session=session,
            ),
            "Bearer " + KEY,
        )

    def test_scoped_context_and_policy(self):
        self.offer()
        data = self.request(action="context")
        self.assertEqual(data["project_locations"], {"Project": "Projects"})
        self.assertNotIn(KEY, str(data))
        self.assertEqual(self.request(action="list")["machines"], [])
        with self.assertRaises(HTTPException):
            self.request(**self.body)
        self.offer("a" * 34)
        self.assertEqual(self.request(action="list")["machines"][0]["id"], "client")
        self.q.sites.general["command_access"] = "admin"
        with self.assertRaises(HTTPException):
            self.request(**self.body)
        self.q.sites.general["agent_context"] = False
        with self.assertRaises(HTTPException):
            self.request(action="context")

    def test_agents_read_what_a_machine_is_for(self):
        from allmachine import registry

        self.offer("a" * 34)
        self.assertEqual(self.request(action="list")["machines"][0]["description"], "")
        registry.manage(self.q, dict(op="update", id="client", name="Client", description="Has the graphics card."))
        self.assertEqual(self.request(action="list")["machines"][0]["description"], "Has the graphics card.")
        # Also of one that is offline or takes no work: it may be worth asking for.
        self.offer()
        seen = {m["id"]: m for m in self.request(action="context")["machines"]}
        self.assertEqual((seen["client"]["work"], seen["client"]["description"]), (False, "Has the graphics card."))

    def test_session_and_approval(self):
        self.offer("a" * 34)
        given = self.request(**self.body)
        self.assertEqual(self.offer("b" * 34), {})
        self.assertEqual(
            self.request(action="status", id=given["id"])["status"], "unavailable"
        )
        self.assertFalse(
            worker.run_job({}, dict(work_session="a" * 34, argv=["true"]), [])
        )
        self.assertEqual(
            self.c.post("/api/jobs", headers=ORIGIN, json=self.body).status_code, 404
        )
        self.request(**self.body)
        self.q.sites.general["agent_commands"] = False
        self.assertEqual(self.offer("b" * 34), {})

    def test_new_project_auto_mount_and_handoff(self):
        session = "m" * 40
        identity = self.c.get("/api/client-info").json()["locations"][0]["share"]

        def poll(shares, report=None):
            return self.q.tick(
                dict(
                    machine="client",
                    mounted=False,
                    monitoring=True,
                    projects={},
                    work_session=session,
                    shares=shares,
                    report=report,
                ),
                "Bearer " + KEY,
            )

        poll([identity])
        self.c.post(
            "/api/work-target", json={"machine": "client"}, headers=ORIGIN
        ).raise_for_status()
        self.assertEqual(self.request(action="context")["preferred_machine"], "client")
        self.assertIsNone(
            self.request(action="context", desktop_id="d" + "a" * 16)[
                "preferred_machine"
            ]
        )
        game = self.root / "Parent" / "Brand New"
        game.mkdir()
        args = dict(
            self.body,
            project="Brand New",
            argv=[
                sys.executable,
                "-c",
                "from pathlib import Path;Path('frame.txt').write_text('rendered')",
            ],
        )
        submitted = self.request(**args)
        payload = poll([identity])["job"]
        self.assertIn(
            "Brand New", self.request(action="list")["machines"][0]["on_demand"]
        )
        with patch("allmachine.worker.projects", return_value={"Brand New": game}):
            calls = []

            def resolve(token):
                calls.append(token)
                return dict(root=self.root / "Parent")

            self.assertTrue(
                worker.run_job(
                    dict(
                        work_session=session,
                        available_shares=lambda: [identity],
                        mount_share=resolve,
                    ),
                    payload,
                    [],
                )
            )
        self.assertEqual(calls, [identity])
        self.assertEqual((game / "frame.txt").read_text(), "rendered")
        poll([identity], dict(id=submitted["id"], status="success", log="done"))
        self.request(**args)
        self.assertEqual(poll([]), {})
        self.offer("x" * 40)
        self.assertIsNone(self.request(action="context")["preferred_machine"])

    def cancel(self, job_id, client=None, code=200):
        result = (client or self.c).post(
            "/api/cancel-job", json=dict(id=job_id), headers=ORIGIN
        )
        self.assertEqual(result.status_code, code, result.text)
        if code == 200:
            return result.json()

    def test_dashboard_cancel_queued_and_access(self):
        session = "x" * 40
        self.offer(session)
        job = self.request(**self.body)["id"]
        guest = self.enterContext(TestClient(self.app, base_url=URL))
        self.cancel(job, guest, 401)
        for role in ["viewer", "operator"]:
            creds = dict(name="qa-" + role, password="example-password")
            self.c.post(
                "/api/manage",
                headers=ORIGIN,
                json=dict(op="create", role=role, **creds),
            ).raise_for_status()
            guest.post("/api/login", headers=ORIGIN, json=creds).raise_for_status()
            if role == "viewer":
                self.assertFalse(guest.get("/api/state").json()["can_cancel_jobs"])
                self.cancel(job, guest, 403)
                guest.post("/api/logout", headers=ORIGIN, json={}).raise_for_status()
        for policy in ["command_access", "desktop_access"]:
            with patch.dict(self.q.sites.general, {policy: "admin"}):
                self.cancel(job, guest, 403)
        self.assertTrue(guest.get("/api/state").json()["can_cancel_jobs"])
        self.assertEqual(
            self.c.post("/api/cancel-job", json={"id": job}).status_code, 403
        )
        self.assertEqual(
            self.c.post(
                "/api/cancel-job", headers=ORIGIN, json=dict(id=job, argv=["true"])
            ).status_code,
            400,
        )
        for bad in [True, -3, 0, "1", None, 2**63]:
            self.cancel(bad, code=400)
        self.cancel(job + 100, code=404)
        self.assertIn(job, self.q.agents.pending)
        self.assertEqual(self.cancel(job, guest)["status"], "interrupted")
        self.assertNotIn(job, self.q.agents.pending)
        self.assertEqual(self.offer(session), {})
        self.assertEqual(self.cancel(job)["status"], "interrupted")
        self.assertEqual(self.q.snapshot()["jobs"][0]["cancellation"], "canceled")
        self.request(**self.body)

    def test_dashboard_cancel_survives_restart_and_waits_for_worker(self):
        from allmachine.agent import AgentJobs

        session = "m" * 40
        self.offer(session)
        job = self.request(**self.body)["id"]
        self.offer(session)
        self.assertEqual(self.cancel(job)["status"], "stopping")
        self.q.agents = AgentJobs(self.q.path)
        self.assertEqual(self.q.snapshot()["jobs"][0]["cancellation"], "requested")

        def report(status):
            return self.q.tick(
                dict(
                    machine="client",
                    mounted=True,
                    projects={},
                    report=dict(id=job, status=status, log="tail"),
                ),
                "Bearer " + KEY,
            )

        self.assertEqual(report("running"), {"stop_job": job})
        self.assertEqual(self.cancel(job)["status"], "stopping")
        self.assertEqual(self.q.snapshot()["jobs"][0]["status"], "running")
        self.assertEqual(report("failed"), {})
        final = self.q.snapshot()["jobs"][0]
        self.assertEqual(
            (final["status"], final["cancellation"], final["log"]),
            ("interrupted", "canceled", "tail"),
        )
        self.assertEqual(report("running"), {})

    def test_dashboard_cancel_race_and_history_limit(self):
        from allmachine.accounts import transaction

        session = "r" * 40
        self.offer(session)
        job = self.request(**self.body)["id"]
        self.offer(session)
        with transaction(self.q.path) as db:
            for _ in range(6):
                db.execute(
                    "INSERT INTO jobs(machine,project,task,status) VALUES ('client','Other','Build','success')"
                )
        self.q.sites.general["history_limit"] = 5
        self.assertIn(job, [j["id"] for j in self.q.snapshot()["jobs"]])
        self.cancel(job + 1, code=404)
        self.cancel(job)
        self.q.tick(
            dict(
                machine="client",
                mounted=True,
                projects={},
                report=dict(id=job, status="success", log="secret job output"),
            ),
            "Bearer " + KEY,
        )
        self.assertEqual(self.cancel(job), {"id": job, "status": "success"})
        self.assertEqual(self.request(action="status", id=job)["status"], "success")
        self.assertEqual(len(self.q.snapshot()["jobs"]), 5)

    def test_stop_running_agent_job(self):
        self.offer("x" * 40)
        job = self.request(**self.body)
        self.offer("x" * 40)
        self.assertEqual(
            self.request(action="stop", id=job["id"])["status"], "stopping"
        )
        report = dict(id=job["id"], status="running", log="")
        response = self.q.tick(
            dict(machine="client", mounted=True, projects={}, report=report),
            "Bearer " + KEY,
        )
        self.assertEqual(response["stop_job"], job["id"])
        self.q.tick(
            dict(
                machine="client",
                mounted=True,
                projects={},
                report=dict(report, status="failed"),
            ),
            "Bearer " + KEY,
        )
        self.assertEqual(
            self.request(action="status", id=job["id"])["status"], "interrupted"
        )

    def test_worker_result(self):
        self.offer("e" * 40)
        job = self.request(**self.body)
        payload = self.offer("e" * 40)["job"]
        self.assertNotIn("allmachine-ok", str(self.request(action="context")))
        logs = []
        codes = []
        with patch(
            "allmachine.worker.projects",
            return_value={"Project": self.root / "Parent" / "Project"},
        ):
            self.assertTrue(
                worker.run_job(
                    dict(work_session="e" * 40), payload, logs, exit_codes=codes
                )
            )
        self.assertEqual(codes, [0])
        self.assertEqual(logs, [b"allmachine-ok\n"])
        self.q.tick(
            dict(
                machine="client",
                mounted=True,
                projects={"Project": []},
                work_session="e" * 40,
                report=dict(
                    id=job["id"], status="success", log="allmachine-ok", exit_code=0
                ),
            ),
            "Bearer " + KEY,
        )
        res = self.request(action="status", id=job["id"])
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["log"], "allmachine-ok")
        self.assertNotIn("allmachine-ok", str(self.request(action="context")))

    def test_worker_home_without_mount(self):
        stop = threading.Event()
        self.addCleanup(stop.set)
        config = dict(url=URL, machine="client", token=KEY, agent_work=True)

        def local_tick(url, token, body, cert):
            return self.q.tick(body, "Bearer " + token)

        with patch("allmachine.worker.tick", side_effect=local_tick):
            thread = threading.Thread(
                target=worker.serve, args=(config,), kwargs={"stop": stop}, daemon=True
            )
            thread.start()
            try:
                for _ in range(50):
                    if self.request(action="list")["machines"]:
                        break
                    time.sleep(0.05)
                job = self.request(**{**self.body, "project": ""})
                for _ in range(100):
                    res = self.request(action="status", id=job["id"])
                    if res["status"] == "success":
                        break
                    time.sleep(0.1)
                self.assertEqual(res["log"], "allmachine-ok\n")
            finally:
                stop.set()
                thread.join(3)
            self.assertEqual(self.request(action="list")["machines"], [])

    def test_only_viewer_accepts_novnc_image_tiles(self):
        def policy(url):
            response = self.c.get(url)
            self.assertEqual(response.status_code, 200)
            return response.headers["Content-Security-Policy"]

        dashboard = policy("/")
        self.assertIn("default-src 'self'", dashboard)
        self.assertNotIn("data:", dashboard)
        self.assertEqual(
            policy("/remote.html?machine=client"), dashboard + "; img-src 'self' data:"
        )
        for url in ("/remote.js", "/api/state", "/index.html"):
            self.assertEqual(policy(url), dashboard)

    def test_desktop_relay(self):
        with self.c.websocket_connect(HOST, headers=ORIGIN) as host:
            host.send_json(dict(machine="client", key=KEY))
            self.assertEqual(host.receive_text(), "ready")
            state = self.c.get("/api/state").json()
            self.assertEqual(
                next(m for m in state["machines"] if m["id"] == "client")["remote"],
                "ready",
            )
            with (
                self.assertRaises(WebSocketDisconnect),
                self.c.websocket_connect(
                    DESKTOP, headers={"origin": "https://other.invalid"}
                ),
            ):
                pass
            with self.c.websocket_connect(DESKTOP, headers=ORIGIN) as view:
                self.assertEqual(host.receive_text(), "start")
                host.send_bytes(b"RFB 003.008\n")
                self.assertEqual(view.receive_bytes(), b"RFB 003.008\n")
                view.send_bytes(b"hello")
                self.assertEqual(host.receive_bytes(), b"hello")
                with (
                    self.assertRaises(WebSocketDisconnect),
                    self.c.websocket_connect(DESKTOP, headers=ORIGIN),
                ):
                    pass
                self.c.post("/api/logout", headers=ORIGIN, json={}).raise_for_status()
                with self.assertRaises(WebSocketDisconnect):
                    view.receive_bytes()
                with self.assertRaises(WebSocketDisconnect):
                    host.receive_bytes()
                # Complete the host close handshake before TestClient cancels
                # its ASGI task on context exit, as a real client would.
                host.close(1000)
                for _ in range(100):
                    if "client" not in self.q.screens:
                        break
                    time.sleep(0.01)
                self.assertNotIn("client", self.q.screens)

    def let_go(self, host):
        """Finish as a real client would, before TestClient cancels the server's task."""
        host.close(1000)
        for _ in range(200):
            if "client" not in self.q.screens:
                return
            time.sleep(0.01)
        self.fail("The screen is still registered.")

    def test_a_blocked_desktop_is_told_beside_the_pictures(self):
        with self.c.websocket_connect(HOST, headers=ORIGIN) as host:
            host.send_json(dict(machine="client", key=KEY, notices=True))
            self.assertEqual(host.receive_text(), "ready")
            with self.c.websocket_connect(DESKTOP, headers=ORIGIN) as view:
                self.assertEqual((host.receive_text(), host.receive_text()), ("start", "notices"))
                for text in ("input-window", "input-free", "input-prompt"):
                    host.send_text(text)
                    self.assertEqual(view.receive_text(), text)
                host.send_bytes(b"picture")
                self.assertEqual(view.receive_bytes(), b"picture")
                view.send_text("show-desktop")
                self.assertEqual(host.receive_text(), "show-desktop")
                # Nothing else goes through, in either direction.
                view.send_text("notices")
                with self.assertRaises(WebSocketDisconnect):
                    host.receive_text()
                self.let_go(host)

    def test_only_known_notices_come_from_a_computer(self):
        import asyncio
        import json
        from types import SimpleNamespace
        from unittest.mock import patch

        from allmachine import registry
        from allmachine.remote import Desktops

        class Side:
            def __init__(self, *frames):
                self.frames, self.sent, self.closed = list(frames), [], False

            async def accept(self):
                pass

            async def receive(self):
                return self.frames.pop(0)

            async def send_text(self, text):
                self.sent.append(text)

            send_bytes = send_text

            async def close(self, code):
                self.closed = True

        def told(*frames, notices=True):
            """What reaches the viewer of what a computer sends."""
            viewer = Side()
            desktops = Desktops(None, SimpleNamespace(general={"remote_access": "on"}), SimpleNamespace(machines={"pc": {}}))
            hello = dict(machine="pc", key="k", notices=notices)
            host, first = Side(dict(text=json.dumps(hello)), *frames), Side.receive

            async def receive():
                if "pc" in desktops.online:  # The greeting is over.
                    desktops.online["pc"].viewer = viewer
                return await first(host)

            host.receive = receive
            with patch.object(desktops, "site", return_value="site"), patch.object(registry, "authorized", return_value=True):
                asyncio.run(asyncio.wait_for(desktops.host(host), 5))
            self.assertTrue(viewer.closed)
            return viewer.sent

        picture, free, end = dict(bytes=b"picture"), dict(text="input-free"), dict(type="websocket.disconnect")
        self.assertEqual(told(free, picture, end), ["input-free", b"picture"])
        # Anything else ends the session, and so does a text from a client that announced none.
        for bad in ("<b>input-window</b>", "show-desktop", "x" * 5000):
            self.assertEqual(told(picture, dict(text=bad), picture), [b"picture"])
        self.assertEqual(told(picture, free, picture, notices=False), [b"picture"])

    def test_a_client_without_notices_is_sent_none(self):
        with self.c.websocket_connect(HOST, headers=ORIGIN) as host:
            host.send_json(dict(machine="client", key=KEY))
            host.receive_text()
            with self.c.websocket_connect(DESKTOP, headers=ORIGIN) as view:
                self.assertEqual(host.receive_text(), "start")
                view.send_text("show-desktop")
                view.send_bytes(b"key")
                self.assertEqual(host.receive_bytes(), b"key")
                view.close(1000)
                self.let_go(host)

    def test_screen_never_listens_on_tcp(self):
        argv = client.screen_command("w0vncserver", self.root / "display")
        self.assertNotIn("-SendCutText=0", argv)
        self.assertEqual(argv[argv.index("-rfbport") + 1], "-1")
        self.assertEqual(argv[argv.index("-rfbunixmode") + 1], "0600")
        with self.c.websocket_connect(HOST, headers=ORIGIN) as host:
            host.send_json(dict(machine="client", key="invalid"))
            with self.assertRaises(WebSocketDisconnect):
                host.receive_text()
