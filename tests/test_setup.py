import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from starlette.exceptions import HTTPException
from starlette.testclient import TestClient

from allmachine.server import create_app

URL = "https://work.example.com"
KEY = "A" * 42
OWNER = {"name": "owner", "password": "test password for owner"}
USER = {"name": "guest", "password": "test password for guest"}
LOCAL = {"kind": "local", "folder": "Development"}
NAS = {"kind": "nas", "folder": ""}


class SetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root, self.nas = base / "local", base / "share"
        self.root.mkdir()
        (self.root / "Development/Game").mkdir(parents=True)
        (self.root / "Linked").symlink_to(base)
        (self.nas / "Web").mkdir(parents=True)
        self.link = base / "projects"
        self.cfg = dict(
            url=URL,
            storage={"local": str(self.root), "nas": str(self.nas)},
            desktop_key="internal-only",
            link=self.link,
        )
        self.db = base / "jobs.sqlite"
        self.client = self.open()
        self.source = "nas.example.com:/pool/projects"
        mounts = patch("allmachine.storage.mount", side_effect=self.mount)
        mounts.start()
        self.addCleanup(mounts.stop)

    def open(self):
        client = TestClient(
            create_app(self.cfg, self.db, setup_token=KEY), base_url=URL
        )
        self.addCleanup(client.close)
        return client

    def mount(self, path):
        if path.is_relative_to(self.nas) and self.source:
            return dict(fstype="nfs4", target=str(self.nas), source=self.source)
        return dict(fstype="ext4", target="/", source="/dev/example")

    def send(self, action, body, code=200, client=None):
        response = (client or self.client).post(
            "/api/" + action, json=body, headers={"origin": URL}
        )
        self.assertEqual(response.status_code, code, response.text)
        return response

    def setup(self, storage=LOCAL):
        return self.send("setup", {**OWNER, "storage": storage, "token": KEY})

    def test_direct_lan_and_public_login(self):
        ip = "192.168.10.5"
        local = f"http://{ip}:8790"
        app = create_app({**self.cfg, "lan_ip": ip}, self.db, setup_token=KEY)
        with TestClient(app, base_url=local, client=("192.168.10.6", 50000)) as direct:
            self.assertEqual(direct.get("/").status_code, 200)
            self.assertTrue(direct.get("/api/bootstrap").json()["setup"])
            body = {**OWNER, "storage": LOCAL, "token": KEY}
            self.send("setup", body, 403, direct)
            result = direct.post("/api/setup", json=body, headers={"origin": local})
            self.assertEqual(result.status_code, 200)
            self.assertIn("allmachine-session", result.cookies)
            self.assertEqual(direct.get("/api/state").json()["desktop"], "/desktop/")
            with ZipFile(io.BytesIO(direct.get("/api/client").content)) as download:
                self.assertEqual(
                    json.loads(download.read("Allmachine/site.json"))["url"], local
                )
            self.assertEqual(
                direct.post(
                    "/api/logout", json={}, headers={"origin": local}
                ).status_code,
                200,
            )
            self.assertEqual(direct.get("/api/state").status_code, 401)
        with TestClient(app, base_url=URL) as public:
            response = self.send("login", OWNER, client=public)
            self.assertIn("__Host-allmachine", response.cookies)
            self.assertIn("secure", response.headers["set-cookie"].lower())
            self.assertEqual(public.get("/api/state").status_code, 200)

    def test_lan_restricted_to_explicit_private_address_and_peer(self):
        lan = "192.168.10.5"
        host = lan + ":8790"
        self.assertEqual(self.client.get("/", headers={"host": host}).status_code, 400)
        for ip in ("0.0.0.0", "203.0.113.1", "example.com", "127.0.0.1"):
            with self.assertRaises(ValueError):
                create_app({**self.cfg, "lan_ip": ip}, self.db, setup_token=KEY)
        app = create_app({**self.cfg, "lan_ip": lan}, self.db, setup_token=KEY)
        for peer, addr in (
            ("203.0.113.1", host),
            ("192.168.10.6", "192.168.10.7:8790"),
        ):
            with TestClient(
                app, base_url="http://" + addr, client=(peer, 50000)
            ) as client:
                self.assertEqual(
                    client.get(
                        "/", headers={"X-Forwarded-For": "192.168.10.6"}
                    ).status_code,
                    400,
                )

    def test_setup_once_and_persist(self):
        self.assertTrue(self.client.get("/api/bootstrap").json()["setup"])
        self.send("storage-check", {"token": "wrong", "storage": NAS}, 401)
        self.send("setup", {**OWNER, "storage": LOCAL, "token": "wrong"}, 403)
        self.send(
            "setup",
            {**OWNER, "token": KEY, "storage": {"kind": "local", "folder": "missing"}},
            400,
        )
        self.assertTrue(self.client.get("/api/bootstrap").json()["setup"])
        response = self.setup()
        attributes = response.headers["set-cookie"].lower()
        for flag in ("httponly", "secure", "samesite=strict"):
            self.assertIn(flag, attributes)
        self.send("setup", {**OWNER, "storage": NAS, "token": KEY}, 403)
        self.assertEqual(self.link.resolve(), self.root / "Development")
        client = self.open()
        self.assertFalse(client.get("/api/bootstrap").json()["setup"])
        self.send("login", OWNER, client=client)
        self.assertEqual(
            client.get("/api/settings").json()["selected"]["folder"], "Development"
        )
        self.assertEqual(
            client.get("/api/state").json()["machines"][0]["projects"],
            {"Game": []},
        )

    def test_validate_storage_and_fail_closed(self):
        from allmachine.storage import MARKER

        # Where a mapped folder comes from is the host's business: a plain
        # folder is accepted where only a network share used to be.
        self.source = None
        self.send("storage-check", {"token": KEY, "storage": NAS})
        self.setup()
        for name in (
            "..",
            "/etc",
            "Development/..",
            "Linked",
            "./Development",
            "Development//Game",
        ):
            self.send("storage", {"storage": {"kind": "local", "folder": name}}, 400)
        self.assertEqual(self.link.resolve(), self.root / "Development")
        self.send("storage", {"storage": NAS})
        self.assertEqual(self.link.resolve(), self.nas)
        saved = self.client.get("/api/settings").json()["selected"]
        mark = (self.nas / MARKER).read_text().strip()
        self.assertEqual(saved["marker"], mark)
        self.send("storage-check", {"storage": saved})
        # The folder is there but it is no longer the one that was chosen,
        # as when a share is not mounted and the host shows an empty folder.
        (self.nas / MARKER).unlink()
        self.send("storage-check", {"storage": saved}, 400)
        fresh = self.open()
        self.assertFalse(self.link.is_symlink())
        self.send("login", OWNER, client=fresh)
        self.assertFalse(fresh.get("/api/state").json()["machines"][0]["mounted"])
        # Nothing was written into the unmarked folder in the meantime.
        self.assertFalse((self.nas / MARKER).exists())
        # Choosing it again marks it again.
        (self.nas / MARKER).write_text("f" * 32 + "\n")
        self.send("storage", {"storage": NAS}, client=fresh)
        self.assertEqual(
            fresh.get("/api/settings").json()["selected"]["marker"], "f" * 32
        )

    def test_location_marker_cannot_be_turned_against_the_server(self):
        import os

        from starlette.exceptions import HTTPException

        from allmachine import storage

        folder = self.root / "Development"
        marker = folder / storage.MARKER
        precious = self.root / "database"
        precious.write_text("accounts")
        # A link to another file is neither read through nor written over.
        marker.symlink_to(precious)
        self.assertEqual(storage.read_marker(folder), "")
        with self.assertRaises(HTTPException):
            storage.write_marker(folder)
        self.assertEqual(precious.read_text(), "accounts")
        marker.unlink()
        # A pipe nobody writes to does not make the server wait.
        os.mkfifo(marker)
        self.assertEqual(storage.read_marker(folder), "")
        with self.assertRaises(HTTPException):
            storage.write_marker(folder)
        marker.unlink()
        # Something enormous is not read into memory, and is not a marker.
        with marker.open("wb") as out:
            out.truncate(1 << 34)
        self.assertEqual(storage.read_marker(folder), "")
        marker.unlink()
        # A directory with that name is left alone as well.
        marker.mkdir()
        self.assertEqual(storage.read_marker(folder), "")
        with self.assertRaises(HTTPException):
            storage.write_marker(folder)
        marker.rmdir()
        made = storage.write_marker(folder)
        self.assertRegex(made, "^[0-9a-f]{32}$")
        self.assertEqual(storage.write_marker(folder), made)
        self.assertEqual(storage.read_marker(folder), made)

    def test_guessing_at_one_account_does_not_lock_the_others_out(self):
        self.setup()
        self.send("manage", dict(**USER, op="create", role="viewer"))
        guesser = self.client
        wrong = dict(USER, password="not the password at all")
        codes = [
            guesser.post("/api/login", json=wrong, headers={"origin": URL}).status_code
            for _ in range(12)
        ]
        self.assertNotIn(429, codes[:10])
        self.assertEqual(codes[10:], [429, 429])
        # That account is held for a minute, even with the right password...
        self.send("login", USER, 429)
        # ...while everyone else signs in as usual.
        self.send("login", OWNER)

    def test_a_flood_of_sign_ins_leaves_everyone_else_alone(self):
        from allmachine import accounts

        self.setup()
        store = accounts.Accounts(self.db)
        entered, go = threading.Semaphore(0), threading.Event()
        self.addCleanup(go.set)
        slow = accounts.derive

        def derive(password, salt, **more):
            if password == "guess":
                entered.release()
                go.wait(10)
            return slow(password, salt, **more)

        codes = []

        def guess(number):
            try:
                store.change("login", dict(name=f"nobody{number}", password="guess"), source="far")
            except HTTPException as exc:
                codes.append(exc.status_code)

        with patch.object(accounts, "derive", derive):
            crowd = [threading.Thread(target=guess, args=(n,)) for n in range(accounts.WAITING)]
            for thread in crowd:
                thread.start()
            self.assertTrue(entered.acquire(timeout=5))
            # One guess is being checked, the others wait. The database is free, and a
            # person signed in confirms a step without waiting for any of them.
            began = time.monotonic()
            with accounts.transaction(self.db):
                pass
            store.confirm(dict(name=OWNER["name"]), OWNER["password"])
            self.assertLess(time.monotonic() - began, 3)
            # Somebody with the right password takes the last place and gets in.
            signed_in = []
            owner = threading.Thread(target=lambda: signed_in.append(store.change("login", OWNER)))
            owner.start()
            self.assertTrue(self.until(lambda: store.places["sign-in"]._value == 0))
            guess("more")  # No place left: told at once, no thread is kept.
            self.assertEqual(codes, [429])
            go.set()
            for thread in (*crowd, owner):
                thread.join(10)
        self.assertEqual((len(signed_in), codes[1:]), (1, [403] * accounts.WAITING))
        self.assertEqual(store.places["sign-in"]._value, 1 + accounts.WAITING)

    def test_guessing_does_not_stop_people_who_are_signed_in(self):
        from allmachine import accounts

        self.setup()
        store = accounts.Accounts(self.db)
        store.failures.extend([time.monotonic()] * accounts.ATTEMPTS_OVERALL)
        with self.assertRaises(HTTPException) as refused:
            store.change("login", OWNER)
        self.assertEqual(refused.exception.status_code, 429)
        owner = dict(name=OWNER["name"], role="admin")
        store.confirm(owner, OWNER["password"])
        # At their own account the limit stays.
        for _ in range(accounts.ATTEMPTS):
            with self.assertRaises(HTTPException):
                store.confirm(owner, "wrong")
        with self.assertRaises(HTTPException) as refused:
            store.confirm(owner, OWNER["password"])
        self.assertEqual(refused.exception.status_code, 429)

    def until(self, ready, seconds=5):
        end = time.monotonic() + seconds
        while not ready() and time.monotonic() < end:
            time.sleep(0.01)
        return ready()

    def test_a_password_changed_meanwhile_is_not_accepted(self):
        from allmachine import accounts

        self.setup()
        self.send("manage", dict(**USER, op="create", role="viewer"))
        store = accounts.Accounts(self.db)
        verify = store._verify

        def changed(*args):
            known = verify(*args)
            with accounts.transaction(self.db) as db:
                store._save(db, USER["name"], "viewer", "another long password")
            return known

        with patch.object(store, "_verify", changed), self.assertRaises(HTTPException) as refused:
            store.change("login", USER)
        self.assertEqual(refused.exception.status_code, 403)

    def test_users_and_session_revocation(self):
        self.setup()
        self.send("manage", dict(op="role", name="owner", role="viewer"), 409)
        self.send("manage", dict(**USER, op="create", role="viewer"))
        other = self.open()
        self.send("login", USER, client=other)
        self.assertIsNone(other.get("/api/state").json()["desktop"])
        self.assertEqual(other.get("/desktop/asset").status_code, 403)
        for action in ("storage", "storage-check", "manage", "jobs"):
            self.send(action, {}, 403, other)
        self.send("manage", dict(name="guest", op="role", role="operator"))
        self.assertEqual(other.get("/api/state").status_code, 401)
        self.send("login", USER, client=other)
        self.assertEqual(other.get("/api/state").json()["desktop"], "/desktop/")
        self.send(
            "manage", dict(name="guest", op="reset", password="new random password")
        )
        self.assertEqual(other.get("/api/state").status_code, 401)
        self.send("login", USER, 403, other)
        self.send(
            "login", dict(name="guest", password="new random password"), client=other
        )
        self.send("manage", dict(name="guest", op="delete"))
        self.assertEqual(other.get("/api/state").status_code, 401)

    def test_password_change_closes_other_sessions(self):
        self.setup()
        other = self.open()
        self.send("login", OWNER, client=other)
        body = dict(current=OWNER["password"], password="new owner password")
        self.assertEqual(self.client.post("/api/password", json=body).status_code, 403)
        self.send("password", body)
        self.assertEqual(self.client.get("/api/state").status_code, 200)
        self.assertEqual(other.get("/api/state").status_code, 401)
        self.send("login", OWNER, 403, other)

    def test_download(self):
        self.assertEqual(self.client.get("/api/client").status_code, 401)
        self.setup()
        response = self.client.get("/api/client")
        with ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("Allmachine/run.py", archive.namelist())
            site = json.loads(archive.read("Allmachine/site.json"))
            self.assertEqual(site, dict(url=URL, desktop=URL + "/desktop/"))
            data = b"".join(archive.read(n) for n in archive.namelist())
            for secret in (
                KEY,
                OWNER["password"],
                self.cfg["desktop_key"],
                str(self.root),
            ):
                self.assertNotIn(secret.encode(), data)
