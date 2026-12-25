"""The end of a temporary machine: nothing it was asked to run goes on."""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The real client, with a server that gives it one command and then only listens.
CLIENT = """
import sys, time
from pathlib import Path
from allmachine import headless, worker
command, ends, polls = sys.argv[1], float(sys.argv[2]), []
if len(sys.argv) > 3:  # as on Windows, where such programs are not found
    headless.adopt, headless.descendants = lambda: None, lambda: []
def tick(url, token, body, cert):
    polls.append(1)
    session = body.get("work_session")
    jobs = [dict(id=1, project="", argv=["sh", "-c", command], work_session=session)] if len(polls) == 1 else []
    return dict(parallel=True, jobs=jobs, stop_jobs=[])
worker.tick, worker.PAUSE, headless.GRACE = tick, 0.1, 1
class Portal:
    def __init__(self, server): pass
    def call(self, action, body): return dict(expires=int(time.time() + 600))
headless.client.Portal = Portal
headless.client.start_worker = worker.serve
headless.restricted = lambda work, *args: work(*args[:1], stop=args[1], notify=args[2])
settings = dict(commands=True, terminal=False, desktop=False, metrics=False, timeout=0, autostart=False, remote_config=False, remote_updates=False)
headless.options = lambda machine: settings
machine = dict(server="https://x.example", machine="temp", token="k" * 48, managed=dict(settings=settings))
run = headless.TemporaryRuntime(machine, time.time() + ends)
try:
    run.run()
finally:
    run.close()
"""


@unittest.skipIf(sys.platform == "win32", "There a job object ends everything with the client")
class End(unittest.TestCase):
    def begin(self, command, ends, *more):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mark = Path(tmp.name) / "mark"
        loop = f"while :; do date +%s%N > {self.mark}; sleep 0.05; done"
        client = subprocess.Popen(
            [sys.executable, "-B", "-c", CLIENT, command.format(loop=loop), str(ends), *more], cwd=tmp.name,
            env=dict(os.environ, PYTHONPATH=str(ROOT), HOME=tmp.name), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.addCleanup(client.kill)
        for _ in range(200):
            if self.mark.exists():
                return client
            time.sleep(0.05)
        self.fail("The command did not start.")

    def quiet(self, client, seconds):
        client.wait(seconds)
        last = self.mark.read_text()
        time.sleep(0.4)
        self.assertEqual(self.mark.read_text(), last)

    def test_the_time_ends_it_also_while_it_waits_for_the_command(self):
        client = self.begin("{loop}", 4)
        client.send_signal(signal.SIGINT)
        self.quiet(client, 20)

    def test_asked_twice_it_takes_the_command_along(self):
        client = self.begin("{loop}", 600)
        client.send_signal(signal.SIGINT)
        time.sleep(1.5)
        self.assertIsNone(client.poll())
        client.send_signal(signal.SIGINT)
        self.quiet(client, 20)

    def test_closing_its_window_does_not_leave_the_command_behind(self):
        """The terminal is gone then, and nothing can be printed any more."""
        import pty

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mark = Path(tmp.name) / "mark"
        real = CLIENT.split("try:\n    run.run()")[0] + """
machine["name"] = "Temp"
headless.temporary_tools = lambda use, server: {}
headless.temporary_run(run, {}, {}, "https://x.example")
"""
        loop = f"while :; do date +%s%N > {self.mark}; sleep 0.05; done"
        pid, window = pty.fork()
        if not pid:
            os.environ.update(PYTHONPATH=str(ROOT), HOME=tmp.name)
            os.chdir(tmp.name)
            os.execv(sys.executable, [sys.executable, "-B", "-c", real, loop, "4"])
        ended = False
        try:
            for _ in range(200):
                if self.mark.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(self.mark.exists())
            os.close(window)
            for _ in range(200):
                ended = ended or os.waitpid(pid, os.WNOHANG)[0] == pid
                if ended:
                    break
                time.sleep(0.1)
            self.assertTrue(ended, "The client is still there.")
            last = self.mark.read_text()
            time.sleep(0.4)
            self.assertEqual(self.mark.read_text(), last)
        finally:
            subprocess.run(["pkill", "-KILL", "-f", str(self.mark)])
            if not ended:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def test_it_ends_also_when_a_program_is_out_of_reach(self):
        client = self.begin("setsid sh -c '{loop}' & echo $! > pid; sleep 0.2; exit 0", 3, "out of reach")
        try:
            self.assertEqual(client.wait(30), 0)
        finally:
            subprocess.run(["pkill", "-KILL", "-f", str(self.mark)])

    def test_adopted_programs_do_not_pile_up(self):
        code = """
import os, subprocess, sys, time
from pathlib import Path
from allmachine import headless, worker
headless.adopt()
own = worker.start(["sh", "-c", "exit 7"], "/")
near = subprocess.Popen(["sh", "-c", "exit 5"])
job = subprocess.Popen(["sh", "-c", "for i in 1 2 3 4 5; do (sleep 0.2 &) ; setsid sleep 0.2 & done"], start_new_session=True)
job.wait(); time.sleep(0.8)
def dead():
    found = 0
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, parent = path.read_text().rpartition(")")[2].split()[:2]
        except OSError:
            continue  # Gone in between.
        found += state == "Z" and int(parent) == os.getpid()
    return found
before = dead(); headless.collect()
print(before, dead(), own.wait(), near.wait())
"""
        done = subprocess.run([sys.executable, "-B", "-c", code], env=dict(os.environ, PYTHONPATH=str(ROOT)), capture_output=True, text=True, timeout=20)
        self.assertEqual(done.stdout.split(), ["12", "2", "7", "5"], done.stderr)

    def test_a_command_that_leaves_its_session_ends_too(self):
        client = self.begin("setsid sh -c '{loop}' & sleep 0.2; exit 0", 4)
        self.quiet(client, 25)
