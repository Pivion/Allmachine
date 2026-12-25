"""TrueNAS: what is passed on, who may do what, and that the key goes nowhere else."""

import importlib.util
import json
import os
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from websockets.sync.server import serve

from allmachine import app_spec, homeassistant, notify, truenas
from allmachine.truenas import Failed, Refused, Running, TooMany, TrueNAS
from tests import test_desktops

ROOT = Path(__file__).resolve().parents[1]
KEY = "7-abcdefghijklmnopqrstuvwxyz0123456789"
GB = 1024**3


def prop(value):
    return dict(parsed=value, rawvalue=str(value), value=str(value), source="NONE")


def box():
    """What a TrueNAS holds, passwords included."""
    return {
        "system.info": dict(version="25.10.5", hostname="nas", system_serial="SECRET-SERIAL"),
        "pool.query": [
            dict(id=1, name="tank", status="ONLINE", healthy=True, status_detail=None, guid="1",
                 scan=dict(function="SCRUB", state="FINISHED", errors=0, end_time={"$date": 1_700_000_000_000}))
        ],
        "pool.dataset.query": [
            dict(id="tank", name="tank", type="FILESYSTEM", mountpoint="/mnt/tank", used=prop(3 * GB), available=prop(5 * GB)),
            dict(id="tank/projects", name="tank/projects", type="FILESYSTEM", mountpoint="/mnt/tank/projects",
                 used=prop(2 * GB), available=prop(5 * GB), encryption_key="SECRET-DATASET"),
        ],
        "alert.list": [
            dict(uuid="a1", level="WARNING", formatted="Pool <b>tank</b> is 81% full &amp; growing.<br>", dismissed=False,
                 datetime={"$date": 1_700_000_000_000}),
            dict(uuid="a2", level="INFO", formatted="Update available", dismissed=False, datetime="2026-01-01T10:00:00+00:00"),
            dict(uuid="a3", level="CRITICAL", formatted="Old", dismissed=True, datetime=None),
        ],
        "disk.query": [dict(name="sda", model="WD", size=4 * GB, type="HDD", pool="tank", serial="SECRET-DISK", passwd="SECRET-PW")],
        "disk.temperatures": dict(sda=34),
        "replication.query": Failed("Not authorized"),
        "cloudsync.query": [
            dict(id=1, description="Offsite", enabled=True, credentials=dict(provider=dict(secret_access_key="SECRET-CLOUD")),
                 job=dict(state="FAILED", error="No route", time_finished={"$date": 1_700_000_000_000}))
        ],
        "cloud_backup.query": [],
        "rsynctask.query": [],
        "pool.snapshottask.query": [dict(id=1, dataset="tank", enabled=False, state=dict(state="PENDING"))],
        "pool.snapshot.query": [],
    }  # fmt: skip


class Stand:
    """Answers in place of the connection, and remembers what was asked."""

    def __init__(self):
        self.box, self.seen, self.away = box(), [], False

    def __call__(self, saved, calls):
        if self.away:
            raise ValueError("TrueNAS cannot be reached: away")
        if saved["key"] != KEY:
            raise ValueError("TrueNAS does not accept this user name and key.")
        return [self.one(*call) for call in calls]

    def one(self, method, params):
        self.seen.append((method, params))
        snapshots = self.box["pool.snapshot.query"]
        if method == "pool.snapshot.create":
            made = params[0]
            entry = dict(id=f"{made['dataset']}@{made['name']}", dataset=made["dataset"], snapshot_name=made["name"],
                         properties=dict(creation=dict(rawvalue=str(1_700_000_000 + len(snapshots))), used=prop(0)))  # fmt: skip
            snapshots.append(entry)
            return entry
        if method == "pool.snapshot.delete":
            self.box["pool.snapshot.query"] = [one for one in snapshots if one["id"] != params[0]]
            return True
        if method == "slow.method":
            return Running()
        return self.box.get(method, True)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.stand, self.clock = Stand(), [1_700_000_000.0]
        self.nas = self.fresh()

    def fresh(self):
        return TrueNAS(self.folder, ask=self.stand, presented=lambda host, port: "", now=lambda: self.clock[0])

    def connect(self, **desktops):
        body = dict(url="https://nas.example/ui/", user="allmachine", key=KEY, desktops=desktops)
        return self.nas.configure(body, {"main", "other"})

    def desk(self, op, desktop="main", **body):
        return self.nas.from_desktop(desktop, dict(body, op=op))


class Connection(Base):
    def test_the_key_is_tried_first_kept_privately_and_tied_to_address_and_user(self):
        with self.assertRaisesRegex(ValueError, "does not accept"):
            self.nas.configure(dict(url="https://nas.example", user="allmachine", key="x" * 30))
        self.assertFalse(self.nas.path.exists())
        shown = self.connect(main="read")
        self.assertEqual((shown["url"], shown["name"], shown["missing"]), ("https://nas.example", "nas", ["replication"]))
        self.assertNotIn(KEY, str(shown))
        self.assertEqual(stat.S_IMODE(os.stat(self.nas.path).st_mode), 0o600)
        self.nas = self.fresh()
        same = dict(url="https://nas.example", user="allmachine")
        self.assertEqual(self.nas.configure(same, {"main"})["desktops"], dict(main="read"))
        for other in (dict(same, url="https://b.example"), dict(same, user="root")):
            with self.assertRaisesRegex(ValueError, "API key"):
                self.nas.configure(other)
        self.nas.disconnect()
        self.assertFalse(self.nas.path.exists())
        self.assertIsNone(self.nas.card())

    def test_settings_are_read_strictly(self):
        good = dict(url="https://nas.example", user="allmachine", key=KEY, desktops={})
        for bad in (
            dict(url="http://nas.example"), dict(url="https://me:pw@nas"), dict(url="https://nas/?x"), dict(url="nas"), dict(url=5),
            dict(url="https://nas:0"), dict(user=""), dict(user="a b"), dict(user=None), dict(key="short"), dict(key="has space " * 3),
            dict(fingerprint="AB"), dict(desktops=dict(stranger="read")), dict(desktops=dict(main="admin")), dict(desktops=[]),
        ):  # fmt: skip
            with self.subTest(bad), self.assertRaises(ValueError):
                self.nas.configure(dict(good, **bad), {"main"})

    def test_only_what_gives_more_takes_the_password(self):
        self.assertTrue(self.nas.raises(dict(url="https://nas.example")))
        self.connect(main="snapshot")
        same = dict(url="https://nas.example", user="allmachine", fingerprint="", desktops=dict(main="read"))
        self.assertFalse(self.nas.raises(same))
        for more in (dict(key=KEY), dict(url="https://b"), dict(user="root"), dict(fingerprint="AA"), dict(desktops=dict(main="manage")), dict(desktops=dict(other="read"))):
            self.assertTrue(self.nas.raises(dict(same, **more)), more)


class Reading(Base):
    def test_the_overview_says_what_matters_and_no_secret(self):
        with self.assertRaises(Refused):
            self.desk("status")
        self.connect(main="read")
        seen = self.desk("status")
        self.assertNotIn("SECRET", json.dumps(seen))
        pool = seen["pools"][0]
        self.assertEqual((pool["used"], pool["free"], pool["checked"], pool["errors"]), (3 * GB, 5 * GB, 1_700_000_000, 0))
        self.assertEqual([one["text"] for one in seen["alerts"]], ["Pool tank is 81% full & growing.", "Update available"])
        self.assertEqual(seen["alerts"][1]["time"], 1767261600)
        self.assertEqual((seen["disks"][0]["temperature"], seen["disks"][0]["pool"]), (34, "tank"))
        tasks = {one["kind"]: one for one in seen["tasks"]}
        self.assertEqual((tasks["cloud sync"]["state"], tasks["cloud sync"]["error"]), ("failed", "No route"))
        self.assertFalse(tasks["snapshots"]["enabled"])
        card = self.nas.card()
        self.assertEqual((card["pools"][0]["name"], card["alerts"]), ("tank", ["Pool tank is 81% full & growing."]))

    def test_it_is_asked_every_few_minutes_and_not_at_every_look(self):
        self.connect(main="read")
        count = len(self.stand.seen)
        for _ in range(5):
            self.desk("status")
            self.nas.refresh()
        self.assertEqual(len(self.stand.seen), count)
        self.desk("status", fresh=True)
        self.assertEqual(len(self.stand.seen), 2 * count)
        self.stand.away = True
        self.clock[0] += truenas.FRESH
        self.nas.refresh()
        self.assertIn("away", self.nas.card()["error"])
        self.assertEqual(self.nas.card()["pools"][0]["name"], "tank")
        self.stand.away = False
        self.nas.refresh()  # Not again right after a failure.
        self.assertIn("away", self.nas.card()["error"])
        self.clock[0] += truenas.FRESH
        self.nas.refresh()
        self.assertEqual(self.nas.card()["error"], "")

    def test_answers_of_another_shape_do_no_harm(self):
        for odd in (None, [], {}, "text", 5, [None, "x"], Failed("no"), Running()):
            answers = [odd] * len(truenas.OVERVIEW)
            self.assertEqual(truenas.overview(answers)["pools"], [])


class Snapshots(Base):
    def test_a_desktop_takes_snapshots_and_deletes_only_its_own(self):
        self.connect(main="snapshot", other="snapshot")
        self.stand.box["pool.snapshot.query"].append(dict(id="tank@auto", dataset="tank", snapshot_name="auto", properties={}))
        made = self.desk("take", dataset="tank/projects", name="before-cleanup")["id"]
        self.assertEqual(made, "tank/projects@allmachine-before-cleanup")
        self.assertEqual(self.stand.seen[-1], ("pool.snapshot.create", [dict(dataset="tank/projects", name="allmachine-before-cleanup")]))
        self.assertRegex(self.desk("take", dataset="tank")["id"], r"^tank@allmachine-\d{8}-\d{6}$")
        mine = {one["id"]: one["mine"] for one in self.desk("snapshots")["snapshots"]}
        self.assertEqual((mine[made], mine["tank@auto"]), (True, False))
        self.assertFalse(any(one["mine"] for one in self.desk("snapshots", "other")["snapshots"]))
        for desktop, name in (("other", made), ("main", "tank@auto"), ("main", "tank@nothing"), ("main", None), ("main", [])):
            with self.subTest(name), self.assertRaises(Refused):
                self.desk("drop", desktop, id=name)
        # Whose it is outlives a restart.
        self.nas = self.fresh()
        self.desk("drop", id=made)
        self.assertNotIn(made, [one["id"] for one in self.stand.box["pool.snapshot.query"]])
        for bad in ("", "tank@x", "../x", "/tank", None, "tank//x", "-r"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.desk("take", dataset=bad)
        for bad in ("a b", "x@y", "a/b", "-x"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.desk("take", dataset="tank", name=bad)

    def test_a_desktop_that_may_only_look_takes_none(self):
        self.connect(main="read")
        for op in ("take", "drop"):
            with self.assertRaises(Refused):
                self.desk(op, dataset="tank", id="tank@x")
        with self.assertRaises(Refused):
            self.desk("call", method="pool.query")

    def test_they_cannot_fill_the_storage_or_run_without_end(self):
        self.connect(main="snapshot")
        with self.assertRaises(TooMany):
            for number in range(truenas.PACE + 1):
                self.desk("take", dataset="tank", name=str(number))
        for number in range(truenas.PACE, truenas.OWN):
            self.clock[0] += 61
            self.desk("take", dataset="tank", name=str(number))
        self.clock[0] += 61
        with self.assertRaisesRegex(ValueError, "Delete some"):
            self.desk("take", dataset="tank", name="more")
        # One that was deleted on the TrueNAS itself makes room.
        self.stand.box["pool.snapshot.query"].pop()
        self.desk("take", dataset="tank", name="more")

    def test_one_that_was_refused_is_not_counted_as_taken(self):
        self.connect(main="snapshot")
        self.stand.box["pool.snapshot.create"] = None
        with patch.object(self.stand, "one", lambda *call: Failed("dataset does not exist")), self.assertRaisesRegex(ValueError, "not exist"):
            self.desk("take", dataset="tank/none")
        self.assertEqual(self.nas.saved["taken"], {})


class Changing(Base):
    def setUp(self):
        super().setUp()
        self.connect(main="manage", other="snapshot")

    def test_any_method_can_be_called_and_secrets_are_hidden(self):
        self.stand.box["app.query"] = [dict(name="web", config=dict(password="SECRET", api_key="SECRET", key="SECRET", port=80, token=None))]
        done = self.desk("call", method="app.query")["result"][0]["config"]
        self.assertEqual(done, dict(password="(hidden)", api_key="(hidden)", key="(hidden)", port=80, token=None))
        self.assertNotIn("SECRET", json.dumps(self.desk("call", method="cloudsync.query")))
        self.assertNotIn("SECRET-PW", json.dumps(self.desk("call", method="disk.query")))
        self.assertEqual(self.desk("call", method="slow.method"), dict(result=None, running=True))
        with self.assertRaises(Refused):
            self.desk("call", "other", method="pool.query")
        for method, params in (("", []), ("pool", []), ("pool.query;x", []), (None, []), ("pool.query", {}), ("pool.query", "x")):
            with self.subTest(method), self.assertRaises(ValueError):
                self.desk("call", method=method, params=params)

    def test_secrets_stay_hidden_whatever_they_are_called(self):
        self.connect(main="manage")
        self.stand.box["ups.config"] = dict(monpwd="SECRET-UPS", shutdowncmd=None)
        self.stand.box["alertservice.query"] = [
            dict(name="chat", attributes=dict(type="Slack", url="https://hooks.example/SECRET-HOOK")),
            dict(name="pager", attributes=dict(service_key="SECRET-1", v3_authkey="SECRET-2", v3_privkey="SECRET-3", community="SECRET-4")),
        ]
        self.stand.box["nvmet.host.query"] = [dict(hostnqn="nqn", dhchap_key="SECRET-5", dhchap_ctrl_key="SECRET-6", bindpw="SECRET-7")]
        self.stand.box["app.config"] = dict(env=[dict(name="DB_PASSWORD", value="SECRET-8"), dict(name="TZ", value="UTC")], lines=["MYSQL_PASSWORD=SECRET-9", "TZ=UTC", "--password=SECRET-B", "SMTP_PASS=SECRET-C"], application_key="SECRET-A", REDIS_PW="SECRET-D",
            DATABASE_URL="postgres://app:SECRET-E@SECRET-F@db/app",
            command="run --db-pass=SECRET-G --port=80", dbPass="SECRET-H", **{"api-key": "SECRET-I"})
        self.assertIn("--port=80", json.dumps(self.desk("call", method="app.config")))
        kept = json.dumps(self.desk("call", method="app.config"))
        self.assertNotIn("SECRET", kept)
        self.assertEqual(kept.count("UTC"), 2)
        for method in ("ups.config", "alertservice.query", "nvmet.host.query"):
            said = json.dumps(self.desk("call", method=method))
            self.assertNotIn("SECRET", said, method)
        self.assertIn("nqn", said)

    def test_a_question_cannot_rename_or_guess_a_secret(self):
        self.connect(main="manage")
        asked = len(self.stand.seen)
        for params in (
            [[], dict(select=[["password", "a"]])],
            [[], dict(select=["name", ["credentials.provider.secret_access_key", "b"]])],
            [[], dict(select=["credentials.*"])],
            [[], dict(extra=dict(select=["passwd"]))],
            [[["credentials.provider.secret_access_key", "^", "A"]]],
            [[["OR", [["name", "=", "x"], ["passwd", "~", "A.*"]]]]],
            [[["name", "=", "x"], ["OR", [[["passwd", "C^", "A"]]]]]],
            [[], dict(order_by=["-passwd"])],
            [[], dict(order_by=["nulls_first:key"])],
            [[], dict(order_by=["-nulls_last:key"])],
            # A place in a list, or a whole list, leads past the name.
            [[["config.app.envs.0.value", "^", "H"]], dict(count=True)],
            [[["config.app.environment", ">", ["MYSQL_PASSWORD=S"]]]],
            [[["config.app", "=", {"a": 1}]]],
            [[["credentials-key", "=", "x"]]],
        ):
            with self.assertRaises((ValueError, Refused), msg=params):
                self.desk("call", method="cloudsync.query", params=params)
        for params in ([[["config.DATABASE_URL", "^", "postgres://"]]], [[], dict(order_by=["config.command"])]):
            with self.assertRaises(Refused):
                self.desk("call", method="app.query", params=params)
        with self.assertRaises(Refused):
            self.desk("call", method="alertservice.query", params=[[["attributes.url", "^", "h"]]])
        self.assertEqual(len(self.stand.seen), asked)
        # Plain questions, and a password that is set, go on as they were.
        self.desk("call", method="disk.query", params=[[["name", "=", "sda"], ["OR", [["size", ">", 1], ["type", "in", ["HDD"]]]]], dict(select=["name", "size"], order_by=["-size"])])
        self.stand.box["app.create"] = dict(id=1)
        self.desk("call", method="app.create", params=[dict(values=dict(password="mine", list=["a", "=", "b"]))])

    def test_a_save_under_way_does_not_undo_what_was_taken_meanwhile(self):
        self.connect(main="manage")
        same = dict(url="https://nas.example/ui/", user="allmachine", desktops=dict(main="manage"))
        self.assertFalse(self.nas.raises(dict(self.nas.public(), desktops=dict(main="manage"), fingerprint="", url="https://nas.example")))
        ask = self.nas.ask

        def meanwhile(saved, calls):
            self.nas.ask = ask
            self.nas.choose("main", "none", ())
            self.nas.saved["taken"] = {"tank@x": "desktop main"}
            return ask(saved, calls)

        self.nas.ask = meanwhile
        with self.assertRaises(PermissionError):
            self.nas.configure(same, {"main"}, sure=False)
        self.assertEqual(self.nas.saved["desktops"], {})
        # With the password it is what the person wants, and no snapshot is forgotten.
        self.nas.ask = meanwhile
        self.nas.configure(same, {"main"})
        self.assertEqual((self.nas.saved["desktops"], self.nas.saved["taken"]), (dict(main="manage"), {"tank@x": "desktop main"}))

    def test_accounts_keys_and_commands_stay_out_of_reach(self):
        before = len(self.stand.seen)
        for method in (
            "auth.generate_token", "api_key.create", "user.update", "user.query", "privilege.create", "cronjob.create", "cronjob.run",
            "initshutdownscript.create", "keychaincredential.query", "cloudsync.credentials.query", "certificate.query", "config.save",
            "core.bulk", "core.download", "core.resize_shell", "ssh.update", "filesystem.put", "pool.dataset.export_keys",
            "pool.dataset.export_key", "group.create",
        ):  # fmt: skip
            with self.subTest(method), self.assertRaises(Refused):
                self.desk("call", method=method, confirm=method)
        self.assertEqual(len(self.stand.seen), before)
        self.desk("call", method="core.get_jobs")

    def test_what_cannot_be_taken_back_asks_for_its_name(self):
        for method, params, name in (
            ("pool.dataset.delete", ["tank/projects", {"recursive": True}], "tank/projects"),
            ("pool.snapshot.rollback", ["tank@x", {}], "tank@x"),
            ("pool.snapshot.delete", ["tank@auto"], "tank@auto"),
            ("pool.export", [1, {}], "1"),
            ("disk.wipe", ["sda", "QUICK"], "sda"),
            ("app.delete", ["web"], "web"),
            ("pool.create", [{"name": "new"}], "new"),
            ("filesystem.setperm", [{"path": "/mnt/tank"}], "/mnt/tank"),
            ("system.shutdown", ["why"], "why"),
            ("system.reboot", [], "system.reboot"),
            ("update.run", [], "update.run"),
        ):
            before = len(self.stand.seen)
            for confirm in (None, "", "yes", name + "x"):
                with self.subTest(method, confirm=confirm), self.assertRaisesRegex(ValueError, "--confirm"):
                    self.desk("call", method=method, params=params, confirm=confirm)
            self.assertEqual(len(self.stand.seen), before)
            self.desk("call", method=method, params=params, confirm=name)
        for number in range(truenas.PACE + 5):  # Looking has a wider limit.
            self.clock[0] += 0.01
            self.desk("call", method="pool.query", params=[[["id", "=", number]]])
        for method in ("pool.query", "update.status", "app.start", "pool.dataset.create", "system.info"):
            self.desk("call", method=method)


class Wire(unittest.TestCase):
    """The real connection, against a TLS server that speaks as TrueNAS does."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.pem = {}
        for name in ("one", "two"):
            key, cert = (str(Path(cls.folder.name) / f"{name}.{kind}") for kind in ("key", "crt"))
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost", "-keyout", key, "-out", cert],
                check=True, capture_output=True,
            )  # fmt: skip
            cls.pem[name] = (cert, key)

    def setUp(self):
        self.ask = truenas.Lines()
        self.addCleanup(self.ask.close)

    def start(self, name="one"):
        self.got, self.refuse = [], False

        def talk(ws):
            for text in ws:
                asked = json.loads(text)
                self.got.append(asked)
                method, reply = asked["method"], dict(jsonrpc="2.0", id=asked["id"])
                ws.send(json.dumps(dict(jsonrpc="2.0", method="collection_update", params={})))
                if method == "auth.login_ex":
                    good = asked["params"][0] == dict(mechanism="API_KEY_PLAIN", username="allmachine", api_key=KEY)
                    reply["result"] = dict(response_type="SUCCESS" if good else "AUTH_ERR")
                    if self.refuse:
                        reply = dict(reply, error=dict(message="Rate Limit Exceeded"))
                        del reply["result"]
                elif method == "slow.method":
                    self.slow = (ws, reply)
                    continue
                elif method == "bad.method":
                    reply["error"] = dict(code=-32001, message="Method call error", data=dict(reason="[ENOENT] no such dataset", trace="x"))
                else:
                    reply["result"] = method
                ws.send(json.dumps(reply))

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*self.pem[name])
        server = serve(talk, "127.0.0.1", 0, ssl=context)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return server.socket.getsockname()[1]

    def test_only_the_confirmed_certificate_gets_the_key(self):
        port = self.start()
        shown = truenas.presented("127.0.0.1", port)
        self.assertRegex(shown, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        saved = dict(url=f"https://127.0.0.1:{port}", user="allmachine", key=KEY, fingerprint=shown)
        first, second = self.ask(saved, [("pool.query", []), ("bad.method", [1])])
        self.assertEqual((first, str(second)), ("pool.query", "[ENOENT] no such dataset"))
        self.assertIsInstance(second, Failed)
        with self.assertRaisesRegex(ValueError, "user name and key"):
            self.ask(dict(saved, key="wrong" * 5), [])
        self.got.clear()
        # Not confirmed, and another one than confirmed: nothing is sent.
        with self.assertRaises(ValueError):
            self.ask(dict(saved, fingerprint=""), [])
        other = self.start("two")
        with self.assertRaisesRegex(ValueError, "another certificate"):
            self.ask(dict(saved, url=f"https://127.0.0.1:{other}"), [])
        time.sleep(0.2)
        self.assertEqual(self.got, [])
        with self.assertRaisesRegex(ValueError, "reached"):
            self.ask(dict(saved, url="https://127.0.0.1:9"), [])


    def test_one_sign_in_serves_many_requests(self):
        port = self.start()
        saved = dict(url=f"https://127.0.0.1:{port}", user="allmachine", key=KEY, fingerprint=truenas.presented("127.0.0.1", port))
        entered = lambda: sum(one["method"] == "auth.login_ex" for one in self.got)  # noqa: E731
        for _ in range(30):
            self.assertEqual(self.ask(saved, [("pool.query", [])]), ["pool.query"])
        self.assertEqual(entered(), 1)
        # Another key signs in anew, and a connection that ended or rested too long does too.
        with self.assertRaisesRegex(ValueError, "user name and key"):
            self.ask(dict(saved, key="wrong" * 5), [])
        self.ask(saved, [])
        self.assertEqual(entered(), 3)
        self.ask.open.ws.close()
        self.assertEqual(self.ask(saved, [("pool.query", [])]), ["pool.query"])
        self.ask.used -= truenas.IDLE + 1
        self.ask(saved, [])
        self.assertEqual(entered(), 5)
        # While it is busy, others do not wait for it.
        with self.ask.lock:
            self.assertEqual(self.ask(saved, [("disk.query", [])]), ["disk.query"])
        self.assertEqual(entered(), 6)
        # A limit of TrueNAS is not blamed on the key.
        self.ask.close()
        self.refuse = True
        with self.assertRaisesRegex(ValueError, "Rate Limit Exceeded.*Try again"):
            self.ask(saved, [])
        self.assertIsNone(self.ask.open)

    def test_a_late_answer_is_not_taken_for_the_next_one(self):
        port = self.start()
        saved = dict(url=f"https://127.0.0.1:{port}", user="allmachine", key=KEY, fingerprint=truenas.presented("127.0.0.1", port))
        self.ask(saved, [])
        self.assertIsInstance(self.ask.open.call("slow.method", [], 0.2), Running)
        ws, reply = self.slow
        ws.send(json.dumps(dict(reply, result="late")))
        self.assertEqual(self.ask(saved, [("pool.query", [])]), ["pool.query"])

    def test_the_request_is_written_before_anything_is_read(self):
        """Otherwise about one TLS connection in two hundred got stuck."""
        from allmachine import wire

        order, reading = [], threading.Event()

        class Slow(wire.Connection):
            def send_data(self):
                reading.wait(0.3)  # As if the reader were quicker.
                order.append("written")
                super().send_data()

            def recv_events(self):
                reading.set()
                self.asked.wait(8)
                order.append("read")
                super().recv_events()

        port = self.start()
        sock = truenas.tls("127.0.0.1", port, truenas.presented("127.0.0.1", port))
        with patch.object(wire, "Connection", Slow), wire.dial(f"ws://127.0.0.1:{port}/", sock=sock):
            self.assertEqual(order[:2], ["written", "read"])
        for module in (truenas, homeassistant):
            self.assertNotIn("sync.client import connect", Path(module.__file__).read_text())


class Alerts(Base):
    def test_new_alerts_go_to_the_phone_once(self):
        told = []
        told_by = notify.Notify(self.folder, send=lambda *args: None)
        told_by.tell = lambda title, text, priority="normal": told.append((title, text, priority))
        told_by.configure(dict(url="https://g.example", token="Aexample.token", events=["storage"], machines=[], desktops=[], minutes=5, long=10))
        jobs = types.SimpleNamespace(path=self.folder / "none", live={}, machines={}, sites=None)
        watch = notify.Watch(told_by, jobs, nas=self.nas)
        watch.look_storage()
        self.connect()
        watch.look_storage()  # What was there before is no news.
        self.stand.box["alert.list"] += [
            dict(uuid="b1", level="CRITICAL", formatted="Disk <i>sda</i> failed", dismissed=False),
            dict(uuid="b2", level="NOTICE", formatted="Nothing much", dismissed=False),
        ]
        self.clock[0] += truenas.FRESH
        self.nas.refresh()
        for _ in range(3):
            watch.look_storage()
        self.assertEqual(told, [("nas: critical", "Disk sda failed", "high")])


class Command(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("nas_tool", ROOT / "deploy/container/nas.py")
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)

    def run_tool(self, reply, *args):
        asked, said = [], []
        with (
            patch.object(self.tool, "ask", lambda body: asked.append(body) or reply),
            patch("builtins.print", lambda *a, **k: said.append(" ".join(map(str, a)))),
        ):
            self.tool.main(args)
        return asked[0], "\n".join(said)

    def test_what_is_typed_becomes_a_request(self):
        seen = truenas.overview([box().get(method) for method, _ in truenas.OVERVIEW])
        _, said = self.run_tool(seen, "status")
        for part in ("tank", "3.0 GB used, 5.0 GB free", "81% full", "34 °C", "Offsite", "may not see: replication"):
            self.assertIn(part, said)
        _, said = self.run_tool(seen, "datasets")
        self.assertIn("/mnt/tank/projects", said)
        asked, said = self.run_tool(dict(id="tank@allmachine-x"), "snapshot", "tank", "--name", "x")
        self.assertEqual((asked, said), (dict(op="take", dataset="tank", name="x"), "Taken: tank@allmachine-x"))
        asked, said = self.run_tool(dict(result=None, running=True), "call", "pool.dataset.delete", '["tank/x"]', "--confirm", "tank/x")
        self.assertEqual(asked, dict(op="call", method="pool.dataset.delete", params=["tank/x"], confirm="tank/x"))
        self.assertIn("goes on", said)
        asked, _ = self.run_tool({}, "allow", "main", "manage")
        self.assertEqual(asked, dict(op="choose", name="main", level="manage"))
        many = [dict(id=f"tank@{i}", time=None, used=1, mine=False) for i in range(300)]
        self.assertIn("100 older", self.run_tool(dict(snapshots=many), "snapshots")[1])


class Dashboard(test_desktops.DesktopIntegration):
    def test_a_person_connects_it_and_a_desktop_uses_its_level(self):
        nas, stand = self.app.state.nas, Stand()
        nas.ask, nas.presented = stand, lambda host, port: "AA"
        self.assertEqual(self.post("truenas", dict(op="probe", url="https://nas.example")).json(), dict(trusted=False, fingerprint="AA"))
        values = dict(op="configure", url="https://nas.example", user="allmachine", key=KEY, desktops=dict(main="snapshot"))
        self.post("truenas", values, 403, self.op)
        self.post("truenas", values, 428)
        shown = self.post("truenas", dict(values, authorize=self.creds["password"])).json()
        self.assertTrue(shown["connected"])
        state = self.c.get("/api/state")
        self.assertEqual(state.json()["nas"]["pools"][0]["name"], "tank")
        for text in (str(shown), state.text, self.c.get("/api/settings").text):
            self.assertNotIn(KEY, text)
        self.assertIsNone(self.op.get("/api/state").json()["nas"])
        self.assertIn("main", self.app.state.control.changed())
        self.assertEqual(self.control("main", op="nas", body=dict(op="status"))["data"]["name"], "nas")
        self.assertEqual(self.control("main", op="nas", body=dict(op="take", dataset="tank"))["status"], 200)
        self.assertEqual(self.control("main", op="nas", body=dict(op="call", method="pool.query"))["status"], 403)
        self.assertEqual(self.control("main", op="nas", body=dict(op="take", dataset="a@b"))["status"], 400)
        self.assertEqual(self.control("main", op="nas", body=None)["status"], 400)
        raising = dict(op="choose", name="main", level="manage")
        self.assertEqual(self.control("main", op="nas", body=raising)["status"], 403)
        log = [one["action"] for one in self.app.state.control.recent()]
        self.assertIn("nas take tank", log)
        self.assertFalse(any("nas status" in one for one in log))
        main = self.d.items["main"]
        self.post("desktops", dict(
            op="edit", id="main", name=main["name"], access=main["access"],
            options=dict(main["options"], control="development"), authorize=self.creds["password"],
        ))  # fmt: skip
        self.assertEqual(self.control("main", op="nas", body=raising)["status"], 200)
        self.assertEqual(self.control("main", op="nas", body=dict(op="choose", name="stranger", level="read"))["status"], 400)
        gone = dict(op="call", method="pool.dataset.delete", params=["tank/x"])
        self.assertEqual(self.control("main", op="nas", body=gone)["status"], 400)
        self.assertEqual(self.control("main", op="nas", body=dict(gone, confirm="tank/x"))["status"], 200)
        self.assertIn("nas call pool.dataset.delete tank/x", [one["action"] for one in self.app.state.control.recent()])
        self.post("truenas", dict(op="disconnect"))
        self.assertIsNone(self.c.get("/api/state").json()["nas"])


for name in dir(test_desktops.DesktopIntegration):
    if name.startswith("test_"):
        # Only its set-up is wanted here, not its tests again.
        setattr(Dashboard, name, None)


class Manifest(unittest.TestCase):
    def test_an_app_names_the_dataset(self):
        good = dict(use="nas.snapshot", dataset="tank/photos", reason="Before an import")
        self.assertIn("tank/photos", app_spec.describe_permission(app_spec.permissions([good])[0]))
        for bad in ("tank@x", "../x", "", None, "/tank", "tank/"):
            with self.subTest(bad), self.assertRaises(ValueError):
                app_spec.permissions([dict(good, dataset=bad)])
        with self.assertRaises(ValueError):
            app_spec.permissions([dict(use="files.read", project="a/b", reason="x")])


if __name__ == "__main__":
    unittest.main()
