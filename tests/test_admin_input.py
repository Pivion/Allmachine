"""Control of windows with administrator rights: signing, the way there, and the client's part.

The helper itself is C and runs on Windows: deploy/windows/admin/try.py attacks it there."""

import base64
import re
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from allmachine import admin_input, client
from allmachine.server import create_app

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "deploy/windows/admin/helper.c").read_text()
URL = "https://work.example.org"
ORIGIN = {"origin": URL}
KEY = "a" * 42
DESKTOP = "wss://work.example.org/api/remote/client"
HOST = "wss://work.example.org/api/screen"
GREETING = b"RFB 003.008\n" + b"\x01" + b"\x01"


def pointer(mask, x, y):
    return struct.pack(">BBHH", 5, mask, x, y)


def key(down, keysym):
    return struct.pack(">BBxxI", 4, down, keysym)


def read(text, public):
    """An event as the helper reads it, with its signature checked."""
    assert text.startswith("admin-event:")
    data = base64.b64decode(text[12:])
    assert len(data) == 124
    r, s = (int.from_bytes(data[at : at + 32], "big") for at in (60, 92))
    point = ec.EllipticCurvePublicNumbers(int.from_bytes(public[:32], "big"), int.from_bytes(public[32:], "big"), ec.SECP256R1())
    point.public_key().verify(encode_dss_signature(r, s), data[:60], ec.ECDSA(hashes.SHA256()))
    names = ("mark", "kind", "mask", "x", "y", "keysym", "counter", "tick", "session", "machine")
    return dict(zip(names, admin_input.EVENT.unpack(data[:60]), strict=True))


class Signing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.signer = admin_input.Signer(self.folder)

    def test_the_key_is_made_once_and_stays_private(self):
        public = self.signer.public()
        self.assertEqual(len(public), 64)
        self.assertEqual(admin_input.Signer(self.folder).public(), public)
        self.assertEqual((self.folder / "admin-input.key").stat().st_mode & 0o777, 0o600)
        self.assertRegex(self.signer.fingerprint(), r"^([0-9a-f]{4} ){7}[0-9a-f]{4}$")
        found = []
        fresh = admin_input.Signer(tempfile.mkdtemp(dir=self.folder))
        threads = [threading.Thread(target=lambda: found.append(fresh.public())) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(set(found)), 1)

    def test_an_event_says_what_the_helper_reads(self):
        session = admin_input.Session(self.signer, "windows-dev", b"s" * 16)
        session.tick = 77
        first = read(session.event(admin_input.BEGIN), self.signer.public())
        event = read(session.event(admin_input.POINTER, 5, 1000, 700), self.signer.public())
        self.assertEqual((first["counter"], event["counter"]), (1, 2))
        self.assertEqual((event["mark"], event["kind"], event["mask"], event["x"], event["y"], event["tick"], event["session"]), (b"AMI1", 2, 5, 1000, 700, 77, b"s" * 16))
        other = read(admin_input.Session(self.signer, "other", b"s" * 16).event(admin_input.BEGIN), self.signer.public())
        self.assertNotEqual(first["machine"], other["machine"])
        with self.assertRaises(InvalidSignature):
            read(session.event(admin_input.KEY, 1, keysym=65), admin_input.Signer(tempfile.mkdtemp(dir=self.folder)).public())
        # Where helper.c looks for them.
        self.assertEqual(admin_input.EVENT.size, int(re.search(r"#define SIGNED (\d+)", SOURCE)[1]))
        packed = admin_input.EVENT.pack(b"AMI1", 1, 2, 3, 4, 5, 6, 7, b"S" * 16, b"M" * 16)
        for at, size, value in ((6, 2, 3), (8, 2, 4), (10, 4, 5), (14, 8, 6), (22, 4, 7)):
            self.assertEqual(int.from_bytes(packed[at : at + size], "big"), value)
            self.assertIn(f"event + {at}, {size})", SOURCE)
        self.assertEqual((packed[26:28], packed[28:44], packed[44:60]), (b"\0\0", b"S" * 16, b"M" * 16))

    def test_the_helper_knows_the_same_keys_as_the_client(self):
        table = {int(a, 16): int(b, 16) for a, b in re.findall(r"\{(0x[0-9A-F]{4}), (0x[0-9A-F]{2})\}", SOURCE)}
        table |= {0xFFBE + i: 0x70 + i for i in range(12)} | {0xFFB0 + i: 0x60 + i for i in range(10)}
        self.assertEqual(table, client.RFB_KEYS)
        extended = re.search(r"extended\[\] = \{([^}]*)\}", SOURCE)[1]
        self.assertEqual({int(vk, 16) for vk in extended.split(",")}, client.RFB_EXTENDED)

    def test_messages_are_told_apart_however_they_arrive(self):
        messages = [
            b"RFB 003.008\n", b"\x01", b"\x01", b"\x00" * 20, b"\x02\x00\x00\x02" + bytes(8), b"\x03" + bytes(9),
            key(1, 65), pointer(1, 7, 8), b"\x06\x00\x00\x00" + (3).to_bytes(4, "big") + b"abc",
            b"\x06\x00\x00\x00" + (-4).to_bytes(4, "big", signed=True) + b"abcd", b"\x96" + bytes(9),
            b"\xf8\x00\x00\x00" + bytes(4) + b"\x04abcd", pointer(0, 7, 8),
        ]  # fmt: skip
        whole = b"".join(messages)
        for size in (1, 2, 5, 13, len(whole)):
            viewer, found = admin_input.Viewer(), []
            for at in range(0, len(whole), size):
                found += viewer.split(whole[at : at + size])
            self.assertEqual(found, messages, size)
            self.assertFalse(viewer.lost)
            self.assertEqual([viewer.input(m) for m in found if viewer.input(m)][:2], [(3, 1, 0, 0, 65), (2, 1, 7, 8, 0)])

    def test_an_unknown_message_is_passed_on_and_ends_signing(self):
        viewer = admin_input.Viewer()
        viewer.split(GREETING)
        self.assertEqual(viewer.split(b"\x77" + pointer(1, 2, 3)), [b"\x77" + pointer(1, 2, 3)])
        self.assertEqual(viewer.split(pointer(1, 2, 3)[:4]), [pointer(1, 2, 3)[:4]])
        self.assertIsNone(viewer.input(pointer(1, 2, 3)))
        passage = admin_input.Passage(self.signer, "pc")
        passage.viewer = viewer
        with self.assertRaises(ValueError):
            passage.ask()

    def test_nothing_is_signed_that_nobody_asked_for(self):
        passage = admin_input.Passage(self.signer, "pc")
        self.assertEqual(passage.out(GREETING + pointer(1, 2, 3)), [GREETING[:12], b"\x01", b"\x01", pointer(1, 2, 3)])
        self.assertEqual(passage.heard("admin-session:" + "ab" * 16), (None, None))
        passage.heard("admin-tick:5")
        self.assertIsNone(passage.session)
        passage.ask()
        with patch.object(admin_input.time, "monotonic", return_value=time.monotonic() + 60):
            self.assertEqual(passage.heard("admin-session:" + "ab" * 16), (None, None))
        begin, told = passage.heard("admin-session:" + "ab" * 16)
        self.assertEqual((read(begin, self.signer.public())["kind"], told), (admin_input.BEGIN, "admin-on"))
        # One yes, one session: another one is not taken while it runs, nor after it.
        self.assertEqual(passage.heard("admin-session:" + "cd" * 16), (None, None))
        self.assertEqual(passage.session.session, b"\xab" * 16)
        passage.heard("admin-tick:9")
        passage.heard("admin-tick:4")
        sent = passage.out(key(1, 65) + b"\x03" + bytes(9))
        self.assertEqual(read(sent[0], self.signer.public())["tick"], 9)
        self.assertEqual(sent[1], b"\x03" + bytes(9))
        self.assertEqual(passage.heard("admin-end:3"), (None, "admin-off:3"))
        self.assertEqual(passage.out(key(0, 65)), [key(0, 65)])
        self.assertEqual(passage.heard("admin-session:" + "cd" * 16), (None, None))
        self.assertIsNone(passage.stop())
        for bad in ("admin-end:9", "admin-on", "admin-event:x", "admin-"):
            with self.assertRaises(ValueError):
                passage.heard(bad)


class Dashboard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.setup = self.root / "setup.exe"
        self.setup.write_bytes(b"MZ setup")
        patcher = patch("allmachine.server.SETUP", self.setup)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = create_app(
            dict(url=URL, machines={"client": dict(name="Desktop", token=KEY)}), self.root / "db.sqlite", setup_token="bootstrap"
        )
        self.q = self.app.state.queue
        self.c = self.enterContext(TestClient(self.app, base_url=URL))
        self.post("setup", dict(name="owner", password="test-only-password", token="bootstrap"))
        self.public = admin_input.Signer(self.root).public()

    def post(self, action, body, status=200, c=None):
        reply = (c or self.c).post("/api/" + action, headers=ORIGIN, json=body)
        self.assertEqual(reply.status_code, status, reply.text)
        return reply

    def allow(self, status=200, password="test-only-password", c=None):
        return self.post("admin-input", dict(machine="client", authorize=password), status, c)

    def let_go(self, host):
        host.close(1000)
        for _ in range(200):
            if "client" not in self.q.screens:
                return
            time.sleep(0.01)
        self.fail("The screen is still registered.")

    def test_input_is_signed_after_the_password_and_until_it_ends(self):
        self.allow(400)  # Nobody looks at that screen.
        with self.c.websocket_connect(HOST, headers=ORIGIN) as host:
            host.send_json(dict(machine="client", key=KEY, notices=True))
            host.receive_text()
            self.allow(400)
            with self.c.websocket_connect(DESKTOP, headers=ORIGIN) as view:
                self.assertEqual((host.receive_text(), host.receive_text()), ("start", "notices"))
                view.send_bytes(GREETING + pointer(0, 1, 1))
                self.assertEqual([host.receive_bytes() for _ in range(4)][-1], pointer(0, 1, 1))
                host.send_text("input-window-admin")
                self.assertEqual(view.receive_text(), "input-window-admin")
                # A session nobody asked for is passed over, a wrong password starts none.
                host.send_text("admin-session:" + "00" * 16)
                self.allow(403, "wrong-password")
                other = TestClient(self.app, base_url=URL)
                self.post("login", dict(name="owner", password="test-only-password"), c=other)
                self.allow(400, c=other)  # Another browser than the viewer's.
                self.allow()
                self.assertEqual(host.receive_text(), "admin-start")
                host.send_text("admin-session:" + "ab" * 16)
                self.assertEqual(read(host.receive_text(), self.public)["kind"], admin_input.BEGIN)
                self.assertEqual(view.receive_text(), "admin-on")
                host.send_text("admin-tick:3")
                host.send_text("input-free")
                self.assertEqual(view.receive_text(), "input-free")
                view.send_bytes(pointer(1, 20, 30) + b"\x03" + bytes(9))
                event = read(host.receive_text(), self.public)
                self.assertEqual((event["kind"], event["mask"], event["x"], event["y"], event["tick"]), (2, 1, 20, 30, 3))
                self.assertEqual(host.receive_bytes(), b"\x03" + bytes(9))
                view.send_text("admin-stop")
                self.assertEqual(read(host.receive_text(), self.public)["kind"], admin_input.END)
                host.send_text("admin-end:1")
                self.assertEqual(view.receive_text(), "admin-off:1")
                view.send_bytes(key(1, 65))
                self.assertEqual(host.receive_bytes(), key(1, 65))
                view.send_text("admin-event:made-up")
                with self.assertRaises(WebSocketDisconnect):
                    host.receive_text()
                self.let_go(host)

    def test_only_administrators_and_registered_computers(self):
        self.post("manage", dict(op="create", name="worker", role="operator", password="another-test-password"))
        worker = TestClient(self.app, base_url=URL)
        self.post("login", dict(name="worker", password="another-test-password"), c=worker)
        self.allow(403, "another-test-password", worker)
        stranger = TestClient(self.app, base_url=URL)
        self.allow(401, c=stranger)
        good = dict(machine="client", key=KEY)
        given = self.post("admin-input-setup", good, c=stranger).json()
        self.assertEqual(bytes.fromhex(given["key"]), self.public)
        self.assertEqual(base64.b64decode(given["setup"]), b"MZ setup")
        shown = self.c.get("/api/settings").json()["admin_input"]
        self.assertEqual(given["fingerprint"], shown)
        for bad in (dict(good, key="b" * 42), dict(good, machine="other"), dict(good, key=None), {}):
            self.post("admin-input-setup", bad, 401, stranger)
        # A temporary machine gets neither the setup nor a signature.
        self.q.machines["client"]["expires"] = time.time() + 600
        self.post("admin-input-setup", good, 404, stranger)
        with self.c.websocket_connect(HOST, headers=ORIGIN) as host:
            host.send_json(dict(good, notices=True))
            host.receive_text()
            with self.c.websocket_connect(DESKTOP, headers=ORIGIN) as view:
                self.assertEqual((host.receive_text(), host.receive_text()), ("start", "notices"))
                self.allow(400)
                view.close(1000)
                self.let_go(host)
        self.q.machines["client"].pop("expires")
        self.setup.unlink()
        self.post("admin-input-setup", good, 404, stranger)
        self.assertIsNone(self.c.get("/api/settings").json()["admin_input"])


class Carrying(unittest.TestCase):
    """The client's part, with a stand-in for the helper."""

    def setUp(self):
        import queue

        test = self

        class Screen:
            def __init__(self):
                self.state, self.done, self.buttons, self.held = "", [], 0, set()

            def blocked(self):
                return self.state

            def pointer(self, mask, x, y):
                self.done.append((mask, x, y))
                self.buttons = mask

            def key(self, down, keysym):
                self.done.append((down, keysym))

        class Pipe:
            def __init__(self):
                self.said, self.sent, self.closed = queue.Queue(), [], False

            def recv_bytes(self, most):
                said = self.said.get(timeout=5)
                if said is None:
                    raise EOFError
                return said

            def send_bytes(self, data):
                self.sent.append(test.kinds(data))

            def close(self):
                self.closed = True
                self.said.put(None)

        self.screen, self.pipe, self.told = Screen(), Pipe(), []
        self.admin = client.AdminInput(self.screen, self.told.append, lambda: self.pipe)
        signer = admin_input.Signer(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = admin_input.Session(signer, "pc", b"s" * 16)

    @staticmethod
    def kinds(data):
        event = admin_input.EVENT.unpack(data[:60])
        return (event[1], event[2], event[5]) if event[1] == 3 else (event[1], event[2])

    def wait(self, count):
        for _ in range(300):
            if len(self.told) >= count:
                return self.told
            time.sleep(0.01)
        self.fail(self.told)

    def send(self, *event, **more):
        self.admin.event(self.session.event(*event, **more)[12:])

    def test_what_the_helper_says_reaches_the_dashboard(self):
        self.admin.begin()
        self.pipe.said.put(b"H\x01" + b"\xab" * 16)
        self.pipe.said.put(b"T\x00\x00\x01\x00")
        self.pipe.said.put(b"E\x02")
        self.assertEqual(self.wait(3), ["admin-session:" + "ab" * 16, "admin-tick:256", "admin-end:2"])
        self.assertTrue(self.pipe.closed)

    def test_a_helper_that_does_not_start_or_vanishes_is_told(self):
        def none():
            raise OSError("no pipe")

        self.admin.connect = none
        self.admin.begin()
        self.assertEqual(self.wait(1), ["admin-end:8"])
        self.admin.thread.join(3)
        self.admin.connect = lambda: self.pipe
        self.admin.begin()
        self.pipe.said.put(b"H\x01" + bytes(16))
        self.pipe.said.put(None)
        self.assertEqual(self.wait(3)[-1], "admin-end:6")

    def test_the_helper_gets_what_windows_would_drop_and_what_it_holds(self):
        self.admin.pipe = self.pipe
        self.send(2, 0, 5, 5)
        self.send(3, 1, keysym=65)
        self.assertEqual((self.screen.done, self.pipe.sent), ([(0, 5, 5), (True, 65)], []))
        self.screen.state = "window"
        self.send(2, 1, 6, 6)
        self.send(3, 1, keysym=0xFFE3)
        # The window closed at the click: what was pressed there is let go of there.
        self.screen.state = ""
        self.send(2, 0, 6, 6)
        self.send(3, 0, keysym=0xFFE3)
        self.assertEqual(self.pipe.sent, [(2, 1), (3, 1, 0xFFE3), (2, 0), (3, 0, 0xFFE3)])
        self.assertEqual(self.screen.buttons, 0)
        self.send(2, 0, 7, 7)
        self.send(3, 1, keysym=66)
        self.assertEqual(self.screen.done[2:], [(0, 7, 7), (True, 66)])
        for bad in ("", "AAAA", base64.b64encode(b"x" * 124).decode()):
            with self.assertRaises(ValueError):
                self.admin.event(bad)

    def test_the_setup_is_given_only_what_the_dashboard_said(self):
        started = []

        def start(ctypes, program, words):
            started.append((program.read_bytes(), words))
            return 0

        answer = dict(key="ab" * 64, fingerprint="aaaa bbbb", setup=base64.b64encode(b"MZ").decode())
        machine = dict(server=URL, machine="pc", token=KEY)
        with patch.object(client.Portal, "call", return_value=answer) as call, patch.object(client, "run_as_administrator", start):
            self.assertEqual(client.admin_input_setup(machine), "aaaa bbbb")
            call.assert_called_with("admin-input-setup", dict(machine="pc", key=KEY))
            client.admin_input_setup(machine, remove=True)
            self.assertEqual(started, [(b"MZ", f"/install {URL} pc {'ab' * 64}"), (b"MZ", "/remove")])
            call.return_value = dict(answer, key="ab /remove")
            with self.assertRaises(ValueError):
                client.admin_input_setup(machine)
        for code, text in ((5, "Nothing was changed"), (1, "did not finish")):
            with patch.object(client.Portal, "call", return_value=answer), patch.object(client, "run_as_administrator", return_value=code):
                with self.assertRaisesRegex(ValueError, text):
                    client.admin_input_setup(machine)


class Sources(unittest.TestCase):
    def test_the_helper_and_its_setup_stay_what_they_promise(self):
        folder = ROOT / "deploy/windows/admin"
        common, setup = (folder / "common.h").read_text(), (folder / "setup.c").read_text()
        for text in (SOURCE, setup):
            self.assertIn("rights(GetCurrentProcess()) < ELEVATED", text[text.index("int WINAPI wWinMain") :])
            for never in ("getenv", "GetEnvironmentVariable", "ExpandEnvironmentStrings", " system(", "HKEY_CURRENT_USER", "LoadLibraryW", "LoadLibraryA"):
                self.assertFalse(never in text + common, never)
        # Before the compiler's own start, which loads a library: a fake one beside it was taken.
        self.assertIn("-e,hardened_start", (folder / "build.sh").read_text())
        self.assertLess(common.index("SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)"), common.index("    WinMainCRTStartup();"))
        self.assertIn("(A;;GRGX;;;%ls)", setup)
        self.assertIn("(A;OICI;GRGX;;;BU)", setup)
        self.assertIn("PIPE_REJECT_REMOTE_CLIENTS", SOURCE)
        self.assertIn("FILE_FLAG_FIRST_PIPE_INSTANCE", SOURCE)
        self.assertEqual(client.ADMIN_INPUT, re.search(r'#define TITLE L"([^"]+)"', common)[1])
        reasons = re.search(r"enum \{ (ASKED[^}]*) \}", SOURCE)[1].split(",")
        self.assertEqual({part.split("=")[1].strip() for part in reasons} | {"8"}, set(admin_input.ENDED))
        page = (ROOT / "allmachine/web/remote.js").read_text()
        for number in admin_input.ENDED:
            self.assertRegex(page, rf"(?m)^  {number}:\"")


if __name__ == "__main__":
    unittest.main()
