"""The manager's part of cloud apps, against a stand-in for Docker."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from allmachine import app_spec
from deploy.container.app_control import APP, AppControl
from deploy.container.manager import DESK, OWNER, Controller

KEY = "a" + "1" * 16
OTHER = "a" + "2" * 16


class Docker:
    """Containers and volumes as far as the manager uses them."""

    def __init__(self):
        self.containers, self.volumes, self.calls = {}, {}, []
        self.archives, self.count = {}, 0
        self.health = "healthy"  # of whatever is started

    def find(self, ref):
        return next(
            (c for c in self.containers.values() if ref in (c["Id"], c["Name"])), None
        )

    def engine(self, method, path, body=None, *, missing=False):
        url = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        self.calls.append((method, url.path))
        if parts[0] == "volumes":
            if parts[1:] == ["create"]:
                self.volumes[body["Name"]] = body
                return body
            if len(parts) == 1:
                return dict(Volumes=list(self.volumes.values()))
            if parts[1] not in self.volumes:
                if missing:
                    return None
                raise RuntimeError("Docker returned 404.")
            if method == "DELETE":
                return self.volumes.pop(parts[1])
            return self.volumes[parts[1]]
        if parts[1:] == ["create"]:
            if self.find(query["name"]):
                raise RuntimeError("Docker returned 409.")
            self.count += 1
            key = f"c{self.count}"
            self.containers[key] = dict(
                Id=key, Name=query["name"], State="created", spec=body, Health="starting"
            )
            return dict(Id=key)
        if parts[1:] == ["json"] and len(parts) == 2:
            wanted = json.loads(query["filters"])["label"]
            return [
                dict(
                    Id=c["Id"], Names=["/" + c["Name"]], State=c["State"],
                    Labels=c["spec"]["Labels"], ImageID=c["spec"]["Image"],
                    Status=f"Up ({c['Health']})",
                )
                for c in self.containers.values()
                if all(f"{k}={v}" in wanted for k, v in [(OWNER, c["spec"]["Labels"][OWNER])])
            ]
        item = self.find(parts[1])
        if item is None:
            if missing:
                return None
            raise RuntimeError("Docker returned 404.")
        if method == "DELETE":
            return self.containers.pop(item["Id"])
        if parts[2] == "json":
            return dict(
                State=dict(
                    Running=item["State"] == "running",
                    Restarting=False,
                    Health=dict(Status=item["Health"]),
                ),
                RestartCount=0,
            )
        if parts[2] == "rename":
            item["Name"] = query["name"]
        elif parts[2] == "start":
            item.update(State="running", Health=self.health)
        elif parts[2] == "stop":
            item["State"] = "exited"
        return {}

    def transfer(self, method, path, body=None, size=0):
        parts = urlsplit(path).path.strip("/").split("/")
        self.calls.append((method, "/" + "/".join(parts)))
        if parts[2] == "archive":
            self.archives[parts[1]] = body.read(size)
            return b""
        text = b"line one\nline \x1b[31mtwo\n"
        return b"\x01\0\0\0" + len(text).to_bytes(4, "big") + text


class Manager(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.docker = Docker()
        self.c = AppControl(
            "sample", "sha256:one", "/data/run/desktops", Path(tmp.name),
            self.docker.engine, self.docker.transfer, owner=os.getuid(), wait=2, pause=0,
        )  # fmt: skip

    def ask(self, op, key=KEY, data=None, **more):
        request = dict(op="app-" + op, **more)
        if key:
            request["id"] = key
        if data is not None:
            request["size"] = len(data)
        return self.c.perform(request, io.BytesIO(data or b""))

    def install(self, version=1, key=KEY):
        self.ask("install", key, b"archive", version=version)

    def running(self):
        return {c["Name"]: c for c in self.docker.containers.values()}

    def test_an_app_gets_nothing_but_its_code_and_its_data(self):
        self.install()
        self.ask("start", version=1)
        spec = self.running()["sample-app-" + KEY]["spec"]
        host = spec["HostConfig"]
        self.assertEqual(host["NetworkMode"], "none")
        self.assertTrue(host["ReadonlyRootfs"])
        self.assertEqual(host["CapDrop"], ["ALL"])
        self.assertLessEqual(set(host["CapAdd"]), {"CHOWN", "SETUID", "SETGID", "KILL"})
        self.assertEqual(host["SecurityOpt"], ["no-new-privileges:true"])
        for key in ("Privileged", "Devices", "PortBindings", "Binds"):
            self.assertFalse(host.get(key), key)
        self.assertEqual(host["PidsLimit"], 256)
        self.assertEqual(host["NanoCpus"], 500_000_000)
        self.assertEqual(host["Memory"], 512 * 1024**2)
        self.assertEqual(host["MemorySwap"], host["Memory"])
        mounts = {m["Target"]: m for m in host["Mounts"]}
        self.assertEqual(set(mounts), {"/app", "/data", "/run/allmachine-app"})
        self.assertTrue(mounts["/app"]["ReadOnly"])
        self.assertEqual(mounts["/run/allmachine-app"]["Source"], "/data/run/desktops/" + KEY)
        self.assertEqual(spec["Image"], "sha256:one")

    def test_the_bus_of_the_two_service_layout_is_a_volume(self):
        self.c.bus = "sample_bus"
        self.install()
        self.ask("start", version=1)
        mounts = self.running()["sample-app-" + KEY]["spec"]["HostConfig"]["Mounts"]
        self.assertEqual(mounts[-1]["VolumeOptions"]["Subpath"], KEY)

    def test_code_goes_into_a_volume_through_a_container_that_never_runs(self):
        self.install()
        self.assertEqual(list(self.docker.archives.values()), [b"archive"])
        self.assertEqual(self.docker.containers, {})
        self.assertIn(f"sample_app-{KEY}-v1", self.docker.volumes)
        self.assertNotIn(("POST", "/containers/c1/start"), self.docker.calls)

    def test_a_failed_installation_leaves_nothing_behind(self):
        def broken(*args, **kwargs):
            raise RuntimeError("Docker returned 500.")

        self.c.transfer = broken
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual((self.docker.containers, self.docker.volumes), ({}, {}))

    def test_a_new_version_replaces_the_old_one_and_keeps_the_data(self):
        self.install()
        self.ask("start", version=1)
        self.install(2)
        self.ask("start", version=2)
        running = self.running()
        self.assertEqual(list(running), ["sample-app-" + KEY])
        mounts = running["sample-app-" + KEY]["spec"]["HostConfig"]["Mounts"]
        self.assertEqual(
            [m["Source"] for m in mounts[:2]],
            [f"sample_app-{KEY}-v2", f"sample_app-{KEY}-data"],
        )
        self.assertEqual(self.ask("list", None)[KEY]["version"], 2)

    def test_a_version_that_does_not_answer_gives_way_to_the_old_one(self):
        self.install()
        self.ask("start", version=1)
        self.install(2)
        self.docker.health = "starting"
        with self.assertRaisesRegex(RuntimeError, "port"):
            self.ask("start", version=2)
        self.assertEqual(self.ask("list", None)[KEY]["version"], 1)
        self.assertEqual(self.ask("list", None)[KEY]["state"], "running")
        # What it said before it was taken away can still be read.
        self.assertIn("line one", self.ask("logs")["failed"])

    def test_stop_and_start_keep_the_container(self):
        self.install()
        self.ask("start", version=1)
        before = self.docker.count
        self.ask("stop")
        self.assertEqual(self.ask("list", None)[KEY]["state"], "exited")
        self.ask("start", version=1)
        self.assertEqual(self.docker.count, before)
        self.assertEqual(self.ask("list", None)[KEY]["state"], "running")

    def test_a_new_image_recreates_the_container_at_the_next_start(self):
        self.install()
        self.ask("start", version=1)
        self.c.image = "sha256:two"
        self.assertTrue(self.ask("list", None)[KEY]["outdated"])
        self.ask("start", version=1)
        self.assertFalse(self.ask("list", None)[KEY]["outdated"])

    def test_old_versions_go_and_the_data_stays(self):
        for version in (1, 2, 3):
            self.install(version)
        self.ask("prune", keep=[2, 3])
        self.assertEqual(
            sorted(self.docker.volumes), [f"sample_app-{KEY}-v2", f"sample_app-{KEY}-v3"]
        )
        self.ask("start", version=3)
        self.ask("prune", keep=[3])
        self.assertIn(f"sample_app-{KEY}-data", self.docker.volumes)

    def test_removing_an_app_takes_only_what_is_its_own(self):
        for key in (KEY, OTHER):
            self.install(key=key)
            self.ask("start", key, version=1)
        self.docker.volumes["foreign"] = dict(Name="foreign", Labels={APP: KEY, OWNER: "else"})
        self.ask("remove")
        self.assertEqual(list(self.running()), ["sample-app-" + OTHER])
        self.assertEqual(
            sorted(self.docker.volumes),
            ["foreign", f"sample_app-{OTHER}-data", f"sample_app-{OTHER}-v1"],
        )

    def test_a_volume_of_another_installation_is_never_used(self):
        self.docker.volumes[f"sample_app-{KEY}-data"] = dict(
            Name=f"sample_app-{KEY}-data", Driver="local", Labels={}
        )
        self.install()
        with self.assertRaisesRegex(ValueError, "another"):
            self.ask("start", version=1)

    def test_output_is_plain_text_of_limited_length(self):
        self.install()
        self.ask("start", version=1)
        self.assertEqual(self.ask("logs")["text"], "line one\nline [31mtwo\n")

    def test_requests_carry_nothing_else(self):
        for request in (
            dict(op="app-start", id=KEY),
            dict(op="app-start", id="../x", version=1),
            dict(op="app-start", id="main", version=1),
            dict(op="app-start", id=KEY, version="1"),
            dict(op="app-start", id=KEY, version=True),
            dict(op="app-start", id=KEY, version=0),
            dict(op="app-start", id=KEY, version=1, image="x"),
            dict(op="app-start", id=KEY, version=7),
            dict(op="app-exec", id=KEY),
            dict(op="app-install", id=KEY, version=1, size=0),
            dict(op="app-install", id=KEY, version=1, size=app_spec.UNPACKED * 2),
            dict(op="app-prune", id=KEY, keep="1"),
        ):
            with self.assertRaises(ValueError, msg=request):
                self.c.perform(request, io.BytesIO(b"x"))
        self.assertEqual(self.docker.containers, {})

    def test_desktops_and_apps_do_not_see_each_other(self):
        self.install()
        self.ask("start", version=1)
        controller = Controller.__new__(Controller)
        controller.project, controller.image, controller.apps = "sample", "x", self.c
        from unittest.mock import patch

        self.docker.engine(
            "POST", "/containers/create?name=sample-desktop-main",
            dict(Image="x", Labels={OWNER: "sample", DESK: "main"}),
        )  # fmt: skip
        with patch("deploy.container.manager.engine", self.docker.engine):
            self.assertEqual(list(controller.owned()), ["main"])
            self.assertEqual(list(controller.perform(dict(op="app-list"))), [KEY])
        self.assertEqual(list(self.ask("list", None)), [KEY])

    def test_an_archive_that_stops_halfway_is_an_error(self):
        from deploy.container.manager import Portion

        whole = Portion(io.BytesIO(b"abcdef"), 4)
        self.assertEqual((whole.read(3), whole.read(3), whole.read(3)), (b"abc", b"d", b""))
        cut = Portion(io.BytesIO(b"ab"), 4)
        cut.read(4)
        with self.assertRaisesRegex(RuntimeError, "whole"):
            cut.read(4)


SERVER = """
import http.server, json, os, sys
print("env", json.dumps(dict(os.environ)), flush=True)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(("hello " + os.getcwd()).encode())
        if self.path == "/end":
            os._exit(3)
http.server.HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
"""


class Host(unittest.TestCase):
    """The program that starts an app, with a real app and real sockets."""

    def setUp(self):
        import socket
        import sys

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for name in ("app", "data", "bridge"):
            (self.base / name).mkdir()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        (self.base / "app/server.py").write_text(SERVER)
        self.manifest = dict(name="A", run=[sys.executable, "server.py"], port=self.port)
        self.write()

    def write(self):
        (self.base / "app" / app_spec.MANIFEST).write_text(json.dumps(self.manifest))

    def start(self):
        import subprocess
        import sys

        code = (
            "import sys; from pathlib import Path; from deploy.container.app_host import Host;"
            "b=Path(sys.argv[1]); u=int(sys.argv[2]);"
            "sys.exit(Host(b/'app', b/'data', b/'bridge', dashboard=u, user=None, api=0).run())"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(self.base), str(os.getuid())],
            stdout=subprocess.PIPE, env=dict(os.environ, SECRET="do-not-pass"),
        )  # fmt: skip
        self.addCleanup(process.stdout.close)
        # Not killed: in a container the app would go with it, here it would stay.
        self.addCleanup(process.wait, 20)
        self.addCleanup(process.terminate)
        return process

    def get(self, path="/"):
        import socket
        import time

        for _ in range(100):
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(5)
                try:
                    conn.connect(str(self.base / "bridge/web.sock"))
                    conn.sendall(f"GET {path} HTTP/1.0\r\n\r\n".encode())
                    if reply := conn.makefile("rb").read():
                        return reply
                except OSError:
                    pass
            time.sleep(0.05)
        self.fail("no answer")

    def test_the_app_answers_through_the_private_socket(self):
        process = self.start()
        self.assertTrue(self.get().endswith(b"hello " + str(self.base / "app").encode()))
        sock = self.base / "bridge/web.sock"
        self.assertEqual(sock.stat().st_mode & 0o777, 0o600)
        process.terminate()
        self.assertEqual(process.wait(10), 0)
        self.assertFalse(sock.exists())
        said = process.stdout.read().decode()
        self.assertNotIn("do-not-pass", said)
        given = json.loads(said.split("env ", 1)[1])
        self.assertEqual(given["DATA_DIR"], str(self.base / "data"))

    def test_the_app_calls_allmachine_on_its_own_channel(self):
        import http.client
        import socket
        import threading

        from deploy.container.app_host import Channel

        channel = Channel(self.base / "bridge/api.sock", os.getuid(), port=0)
        server = channel.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual((self.base / "bridge/api.sock").stat().st_mode & 0o777, 0o600)

        def call(method, path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            conn.request(method, path, body)
            reply = conn.getresponse()
            said = json.loads(reply.read())
            conn.close()
            return reply.status, said

        self.assertEqual(call("GET", "/v1/settings")[0], 503)
        seen = []

        def dashboard():
            with socket.socket(socket.AF_UNIX) as conn:
                conn.connect(str(self.base / "bridge/api.sock"))
                for line in conn.makefile("rb"):
                    seen.append(json.loads(line))
                    conn.sendall(json.dumps(dict(status=200, data=dict(ok=1))).encode() + b"\n")

        threading.Thread(target=dashboard, daemon=True).start()
        for _ in range(100):
            if channel.upstream:
                break
            threading.Event().wait(0.05)
        self.assertEqual(call("GET", "/v1/settings"), (200, dict(ok=1)))
        self.assertEqual(call("POST", "/v1/card", '{"status": "x"}'), (200, dict(ok=1)))
        self.assertEqual(
            seen, [dict(function="settings", body={}), dict(function="card", body=dict(status="x"))]
        )
        for method, path, body in (
            ("POST", "/v1/card", "{"), ("POST", "/v1/card", "x" * 70000), ("GET", "/v2/card", None),
            ("GET", "/v1/../x", None), ("GET", "/", None),
        ):  # fmt: skip
            self.assertGreaterEqual(call(method, path, body)[0], 400)
        self.assertEqual(len(seen), 2)

    def test_the_container_ends_with_the_app(self):
        process = self.start()
        self.get("/end")
        self.assertEqual(process.wait(10), 3)

    def test_a_program_that_is_not_there_is_named(self):
        self.manifest["run"] = ["./missing"]
        self.write()
        process = self.start()
        self.assertEqual(process.wait(10), 1)
        self.assertIn(b"./missing", process.stdout.read())

    def test_the_check_follows_the_port(self):
        from deploy.container.app_host import Host as Program

        program = Program(self.base / "app", self.base / "data", self.base / "bridge")
        self.assertFalse(program.answers())
        self.start()
        self.get()
        self.assertTrue(program.answers())


if __name__ == "__main__":
    unittest.main()
