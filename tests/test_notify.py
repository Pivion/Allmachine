"""Messages through Gotify: the token, what counts as news, and who may send."""

import http.server
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

from allmachine import notify
from allmachine.accounts import transaction
from tests import test_desktops

TOKEN = "Aexample.token-1"


class Gotify(http.server.BaseHTTPRequestHandler):
    """As much of Gotify as is used: it knows one application token."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers.get("X-Gotify-Key"), body))
        code = self.server.answer or (200 if self.headers.get("X-Gotify-Key") == TOKEN else 401)
        self.send_response(code)
        if code == 302:
            self.send_header("Location", self.server.elsewhere + "/message")
        self.end_headers()
        self.wfile.write(self.server.text or json.dumps(dict(id=1)).encode())

    def log_message(self, *args):
        pass


def server(case):
    made = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gotify)
    made.seen, made.answer, made.text, made.elsewhere = [], None, None, ""
    made.url = f"http://127.0.0.1:{made.server_port}"
    threading.Thread(target=made.serve_forever, daemon=True).start()
    case.addCleanup(made.server_close)
    case.addCleanup(made.shutdown)
    return made


def wait(check, seconds=5):
    until = time.monotonic() + seconds
    while not check() and time.monotonic() < until:
        time.sleep(0.01)
    return check()


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.gotify = server(self)
        self.settings = dict(
            url=self.gotify.url, token=TOKEN, events=list(notify.EVENTS), machines=[], desktops=[], minutes=5, long=10,
        )  # fmt: skip


class Connection(Base):
    def test_the_token_is_kept_privately_and_goes_to_one_address(self):
        told = notify.Notify(self.folder)
        self.assertFalse(told.public()["connected"])
        shown = told.configure(self.settings)
        self.assertNotIn(TOKEN, str(shown))
        self.assertEqual(stat.S_IMODE(os.stat(self.folder / "gotify.json").st_mode), 0o600)
        told.test()
        path, key, body = self.gotify.seen[0]
        self.assertEqual((path, key, body["title"]), ("/message", TOKEN, "Allmachine"))
        # Kept over a restart, and when other settings are saved without it.
        told = notify.Notify(self.folder)
        told.configure(dict(self.settings, token="", minutes=7))
        told.test()
        self.assertEqual((self.gotify.seen[1][1], told.public()["minutes"]), (TOKEN, 7))
        # Another address does not get it, neither by a setting nor by a redirect.
        other = server(self)
        with self.assertRaisesRegex(ValueError, "Give the token"):
            told.configure(dict(self.settings, url=other.url, token=""))
        self.gotify.answer, self.gotify.elsewhere = 302, other.url
        with self.assertRaisesRegex(ValueError, "302"):
            told.test()
        self.assertEqual(other.seen, [])
        told.disconnect()
        self.assertFalse((self.folder / "gotify.json").exists())
        self.assertFalse(notify.Notify(self.folder).public()["connected"])

    def test_what_went_wrong_is_said_in_plain_words(self):
        told = notify.Notify(self.folder)
        told.configure(dict(self.settings, token="Awrong.token"))
        with self.assertRaisesRegex(ValueError, "does not know this token"):
            told.test()
        self.assertIn("does not know", told.public()["error"])
        told.configure(self.settings)
        self.assertEqual(told.public()["error"], "")
        self.gotify.text = b"<html>a page</html>"
        with self.assertRaisesRegex(ValueError, "not like Gotify"):
            told.test()
        told.configure(dict(self.settings, url="http://127.0.0.1:9"))
        with self.assertRaisesRegex(ValueError, "cannot be reached"):
            told.test()

    def test_settings_are_read_strictly(self):
        told = notify.Notify(self.folder)
        for bad in (
            dict(url="ftp://a.example"), dict(url="https://me:pw@a.example"), dict(url="https://a.example/?x=1"),
            dict(url="gotify"), dict(url=7), dict(token="has space in it"), dict(token="x\r\ny: 1234567"),
            dict(events=["everything"]), dict(machines="pc"), dict(desktops=[1]), dict(minutes=0), dict(long="9"), dict(minutes=True),
        ):  # fmt: skip
            with self.subTest(bad), self.assertRaises(ValueError):
                told.configure(dict(self.settings, **bad))
        self.assertFalse(told.public()["connected"])
        self.assertEqual(told.configure(dict(self.settings, url="http://nas.lan:9007/push/"))["url"], "http://nas.lan:9007/push")

    def test_messages_wait_while_gotify_is_away_but_not_without_end(self):
        told = notify.Notify(self.folder)
        told.tell("Nobody", "is connected")
        self.assertIsNone(told.worker)
        told.configure(self.settings)
        self.gotify.answer = 503
        back = types.SimpleNamespace(time=time.time, sleep=lambda seconds: setattr(self.gotify, "answer", None))
        with patch.object(notify, "time", back):
            told.tell("PC is offline", "Not seen for 5 min.")
            self.assertTrue(wait(lambda: len(self.gotify.seen) == 2 and told.public()["sent"]))
        self.assertEqual(told.public()["error"], "")
        release = threading.Event()
        self.addCleanup(release.set)
        slow = notify.Notify(self.folder, send=lambda *args: release.wait(30))
        for _ in range(notify.WAITING + 5):
            slow.tell("Again", "and again")
        self.assertIn("too many", slow.public()["error"])

    def test_a_message_that_comes_as_the_sender_ends_is_not_left_behind(self):
        told = notify.Notify(self.folder)
        told.configure(self.settings)
        real, late = told.waiting.get, []

        def get(timeout=None):
            if late:
                return real(timeout=0.2)
            late.append(1)
            told.waiting.put(dict(title="Late", message="but sent", priority=5))
            raise notify.queue.Empty

        with patch.object(told.waiting, "get", get):
            told.worker = threading.Thread(target=told.work, daemon=True)
            told.worker.start()
            self.assertTrue(wait(lambda: self.gotify.seen))
            self.assertTrue(wait(lambda: told.worker is None))


class News(Base):
    def setUp(self):
        super().setUp()
        self.clock = [1_000_000.0]
        self.told = []
        path = self.folder / "jobs.sqlite"
        with transaction(path) as db:
            db.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY,machine,project,task,status,created INT,updated INT,log)")
            db.execute("CREATE TABLE agent_jobs(id INTEGER PRIMARY KEY,exit_code INT)")
            db.execute("CREATE TABLE job_stops(id INTEGER PRIMARY KEY,state TEXT)")
        self.jobs = types.SimpleNamespace(
            path=path, live={}, machines=dict(nas=dict(name="NAS"), laptop=dict(name="Laptop")),
            sites=types.SimpleNamespace(general=dict(offline_seconds=20)),
        )  # fmt: skip
        self.desktops = types.SimpleNamespace(last_error="old trouble", pending=None, status={}, items=dict(main=dict(name="Agent desktop")))
        self.apps = types.SimpleNamespace(items=dict(a=dict(name="Board", version=1, approved=False)))
        self.releases = types.SimpleNamespace(found=None, checks=0)
        self.releases.check = lambda: setattr(self.releases, "checks", self.releases.checks + 1)
        self.notify = notify.Notify(self.folder, send=lambda *args: None, now=lambda: self.clock[0])
        self.notify.tell = lambda title, text, priority="normal": self.told.append((title, text, priority))
        self.watch = notify.Watch(self.notify, self.jobs, self.desktops, self.apps, self.releases, now=lambda: self.clock[0])

    def connect(self, **changes):
        self.notify.configure(dict(self.settings, machines=["nas"], **changes))

    def later(self, seconds, *online):
        """Time passes, with a look every ten seconds."""
        for _ in range(int(seconds) // 10):
            self.clock[0] += 10
            for machine in online:
                self.jobs.live[machine] = (int(self.clock[0]), {}, False)
            self.watch.look()
        told, self.told[:] = list(self.told), []
        return told

    def job(self, number, status="failed", took=30, code=None, stop=None):
        with transaction(self.jobs.path) as db:
            now = int(self.clock[0])
            db.execute("INSERT INTO jobs VALUES(?,'nas','Game','Agent · cmake',?,?,?,'secret output')", (number, status, now - took, now))
            db.execute("INSERT INTO agent_jobs VALUES(?,?)", (number, code))
            if stop:
                db.execute("INSERT INTO job_stops VALUES(?,?)", (number, stop))

    def test_a_chosen_computer_is_reported_once_and_when_it_is_back(self):
        self.connect()
        # One that was never seen since the start is no news.
        self.assertEqual(self.later(900), [])
        self.assertEqual(self.later(60, "nas", "laptop"), [])
        # A short absence, such as a restart, is none either.
        self.assertEqual(self.later(200), [])
        self.assertEqual(self.later(60, "nas"), [])
        self.assertEqual(self.later(900), [("NAS is offline", "Not seen for 5 min.", "normal")])
        self.assertEqual(self.later(30, "nas"), [("NAS is back", "It was offline for 15 min.", "low")])
        # Taken off the list, or removed: nothing more of it.
        self.later(30)
        del self.jobs.machines["nas"]
        self.assertEqual(self.later(900), [])

    def test_failed_and_long_commands_are_reported_without_their_output(self):
        self.job(1)  # From before anybody listened.
        self.later(20)
        self.connect()
        self.later(20)
        self.job(2, code=2)
        self.job(3, status="success", took=60)
        self.job(4, status="success", took=1500)
        self.job(5, status="interrupted", stop="canceled")  # The person did that.
        self.job(6, status="interrupted")
        self.assertEqual(
            self.later(60),
            [
                ("Agent · cmake failed", "NAS · Game · exit 2 · after under a minute", "normal"),
                ("Agent · cmake finished", "NAS · Game · after 25 min", "low"),
                ("Agent · cmake was interrupted", "NAS · Game · after under a minute", "normal"),
            ],
        )

    def name_job(self, number, task):
        with transaction(self.jobs.path) as db:
            db.execute("UPDATE jobs SET task=? WHERE id=?", (task, number))

    def test_a_program_name_is_no_way_to_write_to_the_phone(self):
        self.connect()
        self.later(20)
        self.job(2, code=2)
        self.name_job(2, "Agent · Your bank: call +44 000 now")
        self.job(3, code=1)
        self.name_job(3, "Agent · x-build_2.sh")
        # The name may hold what stands between the parts of the title.
        self.job(4, code=1)
        self.name_job(4, "Agent · Your bank: call +44 000 now · x")
        self.job(5, code=1)
        self.name_job(5, "Board (app) · make")
        self.job(6, code=1)
        with transaction(self.jobs.path) as db:
            db.execute("UPDATE jobs SET project='Your bank: call +44 000 now' WHERE id=6")
        told = self.later(60)
        self.assertEqual(
            [title for title, *_ in told],
            ["Agent · a command failed", "Agent · x-build_2.sh failed", "Agent · a command failed", "Board (app) · make failed", "Agent · cmake failed"],
        )
        self.assertNotIn("bank", str(told))

    def test_many_jobs_do_not_fill_the_phone(self):
        self.connect()
        self.later(20)
        for number in range(2, 50):
            self.job(number, code=1)
        told = [title for title, *_ in self.later(60)]
        self.assertEqual(len(told), notify.JOBS + 1)
        self.assertIn("More commands ended", told[-1])
        self.job(60, code=1)
        self.assertEqual(self.later(60), [])
        self.assertEqual(len(self.later(3700)), 0)
        self.job(61, code=1)
        self.assertEqual(len(self.later(60)), 1)

    def test_desktops_and_apps_that_need_somebody(self):
        self.connect()
        self.assertEqual(self.later(60), [])  # The old error and the app that waits already.
        self.desktops.last_error = "Agent desktop · No space left"
        self.apps.items["b"] = dict(name="Clock", version=1, approved=False)
        self.apps.items["a"] = dict(name="Board", version=1, approved=True, waiting=dict(version=2))
        told = self.later(60)
        self.assertEqual(sorted(title for title, *_ in told), ["Board waits for you", "Clock waits for you", "Cloud desktop"])
        self.desktops.status["main"] = dict(state="running", health="unhealthy")
        self.assertEqual([title for title, *_ in self.later(120)], ["Agent desktop is not running well"])
        # Stopped by a person is as it should be.
        self.desktops.items["main"]["stopped"] = True
        self.desktops.status["main"] = dict(state="exited", health=None)
        self.assertEqual(self.later(120), [])

    def test_a_new_version_is_looked_for_once_a_day_and_only_when_asked_to(self):
        self.connect(events=["job"])
        self.later(60)
        self.assertEqual(self.releases.checks, 0)
        self.connect()
        self.later(60)
        self.assertEqual(self.releases.checks, 1)
        self.releases.found = dict(version="1.2.3")
        self.clock[0] += notify.LATER
        self.assertEqual([title for title, *_ in self.later(60)], ["Allmachine 1.2.3 is available"])
        self.clock[0] += notify.LATER
        self.assertEqual((self.later(60), self.releases.checks), ([], 3))

    def test_what_nobody_ticked_is_not_sent_and_one_fault_does_not_silence_the_rest(self):
        self.connect(events=["app"])
        self.later(20, "nas")
        self.job(9)
        self.desktops.last_error = "new trouble"
        self.assertEqual(self.later(900), [])
        self.connect()
        self.jobs.live["nas"] = None  # Breaks looking at computers.
        self.job(10)
        with patch("builtins.print"):
            self.assertEqual([title for title, *_ in self.later(20)], ["Agent · cmake failed"])


class Agents(Base):
    def test_only_a_chosen_desktop_sends_and_not_without_end(self):
        clock = [1000.0]
        told = notify.Notify(self.folder, now=lambda: clock[0])
        with self.assertRaises(PermissionError):
            told.from_desktop("main", "Agent desktop", dict(text="hello"))
        told.configure(dict(self.settings, desktops=["main"]))
        with self.assertRaises(PermissionError):
            told.from_desktop("d" + "1" * 16, "Other", dict(text="hello"))
        self.assertEqual(told.from_desktop("main", "Agent desktop", dict(text=" Build is done. ", title="Game", priority="high"))["left"], 19)
        self.assertTrue(wait(lambda: self.gotify.seen))
        self.assertEqual(self.gotify.seen[0][2], dict(title="Game · Agent desktop", message="Build is done.", priority=8))
        for bad in (None, {}, dict(text=""), dict(text="x" * 1001), dict(text="a\x07"), dict(text="a", title="b\nc"), dict(text="a", priority="max")):
            with self.subTest(bad), self.assertRaises(ValueError):
                told.from_desktop("main", "Agent desktop", bad)
        for _ in range(19):
            told.from_desktop("main", "Agent desktop", dict(text="more"))
        with self.assertRaisesRegex(ValueError, "within an hour"):
            told.from_desktop("main", "Agent desktop", dict(text="too much"))
        clock[0] += 3601
        told.from_desktop("main", "Agent desktop", dict(text="an hour later"))
        # A deleted desktop loses it, so a restored home starts without.
        told.forget("main")
        self.assertFalse(notify.Notify(self.folder).allows("main"))
        self.assertIsInstance(told.recent["main"], deque)


class Command(unittest.TestCase):
    """The program in a cloud desktop, against a stand-in for the relay."""

    def run_tool(self, reply, *args):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path, asked = folder.name + "/a.sock", []
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(path)
            listener.listen(1)

            def relay():
                conn = listener.accept()[0]
                with conn, conn.makefile("rwb") as stream:
                    asked.append(json.loads(stream.readline()))
                    stream.write(json.dumps(reply).encode() + b"\n")

            thread = threading.Thread(target=relay, daemon=True)
            thread.start()
            tool = Path(__file__).parents[1] / "deploy/container/notify.py"
            code = f"import runpy,sys; m=runpy.run_path({str(tool)!r}); m['main'].__globals__['SOCKET']={path!r}; m['main']()"
            done = subprocess.run([sys.executable, "-c", code, *args], capture_output=True, text=True, timeout=30)
            thread.join(5)
        return asked[0], done

    def test_it_asks_the_dashboard_and_says_what_came_of_it(self):
        asked, done = self.run_tool(dict(status=200, data=dict(sent=True, left=7)), "Build is done", "--priority", "high")
        self.assertEqual(asked, dict(op="notify", body=dict(text="Build is done", title="", priority="high")))
        self.assertEqual((done.returncode, done.stdout), (0, "Sent. 7 more within this hour.\n"))
        _, done = self.run_tool(dict(status=403, data=dict(error="This desktop may not send messages.")), "Hello")
        self.assertEqual((done.returncode, done.stderr), (1, "This desktop may not send messages.\n"))


class Dashboard(test_desktops.DesktopIntegration):
    """Through the API and the desktop's own channel."""

    def test_people_set_it_up_and_desktops_only_send(self):
        gotify = server(self)
        values = dict(op="configure", url=gotify.url, token=TOKEN, events=["job"], machines=[], desktops=["main"], minutes=5, long=10)
        self.post("gotify", values, 403, self.op)
        shown = self.post("gotify", values).json()
        self.assertTrue(shown["connected"])
        self.post("gotify", dict(op="test"))
        self.assertEqual(len(gotify.seen), 1)
        for text in (str(shown), self.c.get("/api/settings").text, self.c.get("/api/state").text):
            self.assertNotIn(TOKEN, text)
        self.post("gotify", dict(values, url="nowhere"), 400)
        self.post("gotify", dict(op="burn"), 400)
        self.assertIn("main", {key for key in self.app.state.control.changed()})
        sent = self.control("main", op="notify", body=dict(text="Done."))
        self.assertEqual(sent["status"], 200, sent)
        self.assertTrue(wait(lambda: len(gotify.seen) == 2))
        self.assertEqual(self.control("d" + "9" * 16, op="notify", body=dict(text="Done."))["status"], 403)
        # Not even full administration lets a desktop choose where messages go.
        main = self.d.items["main"]
        self.post("desktops", dict(
            op="edit", id="main", name=main["name"], access=main["access"],
            options=dict(main["options"], control="admin"), authorize=self.creds["password"],
        ))  # fmt: skip
        self.assertEqual(self.control("main", method="POST", action="gotify", body=values)["status"], 403)
        self.post("gotify", dict(op="disconnect"))
        self.assertEqual(self.control("main", op="notify", body=dict(text="Done."))["status"], 403)


# Only its set-up is wanted here, not its tests again.
for name in dir(test_desktops.DesktopIntegration):
    if name.startswith("test_"):
        setattr(Dashboard, name, None)


if __name__ == "__main__":
    unittest.main()
