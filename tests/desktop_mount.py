"""Run in a disposable Allmachine image with /dev/fuse and no host volumes."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

from allmachine import client, server
from allmachine.machine_folders import ROOT, SOCKET


def wait(condition):
    for _ in range(160):
        if condition():
            return
        time.sleep(0.1)
    raise RuntimeError("Mount transition timed out")


def source():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        local = path / "Games"
        (local / "Demo").mkdir(parents=True)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        url = f"https://127.0.0.1:{sock.getsockname()[1]}"
        cert, key = path / "test.crt", path / "test.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-noenc",
                "-days",
                "1",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-out",
                str(cert),
                "-keyout",
                str(key),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        token = secrets.token_urlsafe(32)
        app = server.create_app(
            dict(url=url, storage={"local": str(path)}), path / "db", setup_token=token
        )
        web = uvicorn.Server(
            uvicorn.Config(
                app,
                log_level="error",
                ssl_certfile=str(cert),
                ssl_keyfile=str(key),
                ws="websockets",
            )
        )
        threading.Thread(
            target=web.run, kwargs=dict(sockets=[sock]), daemon=True
        ).start()
        wait(lambda: web.started)
        os.environ["SSL_CERT_FILE"] = str(cert)
        portal = client.Portal(url)
        portal.call(
            "setup", dict(token=token, name="owner", password=secrets.token_urlsafe(22))
        )
        profile = portal.call("client-info")
        assert profile["desktop_mounts"]
        machine = portal.call("machine", dict(op="create", id="pc", name="PC"))
        item = dict(
            root=str(local),
            publication=dict(
                server=url,
                user="owner",
                machine="pc",
                id=secrets.token_hex(16),
                directory=client.local_folder(local),
                desktop=True,
            ),
        )
        pub = client.FolderPublisher(
            item, dict(server=url, machine="pc", token=machine["key"])
        )
        threading.Thread(
            target=pub.serve, args=(portal, profile, "auto", print), daemon=True
        ).start()
        wait(
            lambda: any(
                p["mounted"] for p in portal.call("state").get("machine_folders", [])
            )
        )
        queue = app.state.queue
        data = queue.agents.context(queue)
        assert data["project_locations"]["Demo · Games · pc"] == "Games · pc"
        tester = portal.call("machine", dict(op="create", id="tester", name="Tester"))
        identity = next(
            loc["share"]
            for loc in portal.call("client-info")["locations"]
            if loc.get("machine") == "pc"
        )
        report = dict(
            machine="tester",
            mounted=False,
            projects={},
            work_session="a" * 32,
            shares=[identity],
        )
        auth = "Bearer " + tester["key"]
        queue.tick(report, auth)
        queue.agents.request(
            queue,
            dict(
                action="run",
                machine="tester",
                project="Demo · Games · pc",
                argv=["true"],
            ),
        )
        assert queue.tick(report, auth)["job"]["location"] == dict(
            folder="Demo", share=identity
        )
        print("mounted", flush=True)
        assert input() == "written"
        assert (local / "Demo" / "desktop").read_text() == "verified"
        pub.stop()
        wait(lambda: not portal.call("state").get("machine_folders"))
        web.should_exit = True


def check():
    assert os.getuid() == 0
    helper = subprocess.Popen([sys.executable, "-m", "container.mounts"])
    wait(lambda: SOCKET.is_socket())
    process = subprocess.Popen(
        [sys.executable, __file__, "source"],
        user=19001,
        group=19001,
        extra_groups=[],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        for message in process.stdout:
            print(message.strip(), flush=True)
            if message.strip() == "mounted":
                break
        else:
            raise RuntimeError("No desktop mount")
        subprocess.run(
            [
                sys.executable,
                "-c",
                "from pathlib import Path; p=Path('/opt/allmachine/machine-folders/Games · pc/Demo/desktop'); p.write_text('verified'); assert p.read_text()=='verified'",
            ],
            user=1000,
            group=1000,
            extra_groups=[],
            timeout=10,
            check=True,
        )
        process.stdin.write("written\n")
        process.stdin.flush()
        assert process.wait(timeout=12) == 0
        wait(lambda: client.mount_info(ROOT / "Games · pc") is None)
        print("Desktop read, write, project discovery and disconnect verified.")
    finally:
        process.terminate()
        helper.terminate()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        source()
    else:
        check()
