"""Several jobs at once on one computer, and with older clients and servers."""

import contextlib
import importlib.util
import io
import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import HTTPException

from allmachine import agent, worker
from allmachine.server import MAX_BODY
from tests import test_agent

KEY, URL = test_agent.KEY, test_agent.URL
SESSION = "s" * 40
ROOT = Path(__file__).parents[1]


class Shared:
    """The set-up of the other job tests, without running those again."""

    setUp = test_agent.AgentTests.setUp
    request = test_agent.AgentTests.request

    def tick(self, *reports, **more):
        """What a client that runs several jobs sends."""
        body = dict(machine="client", mounted=True, projects={"Project": [], "Other": []}, work_session=SESSION, parallel=True)
        if reports:
            body.update(report=reports[0], others=list(reports[1:]))
        return self.q.tick(dict(body, **more), "Bearer " + KEY)

    def state(self, job):
        return self.request(action="status", id=job)["status"]


def said(job, status="running", **more):
    return dict(id=job, status=status, log="", **more)


class ServerSide(Shared, test_agent.unittest.TestCase):
    def test_jobs_run_side_by_side_also_in_one_project(self):
        self.assertEqual(self.tick(), dict(parallel=True, jobs=[], stop_jobs=[]))
        first = self.request(**self.body)
        self.assertEqual(first["beside"], [])
        second = self.request(**self.body)
        self.assertEqual([j["id"] for j in second["beside"]], [first["id"]])
        # A job in nobody's project is beside none.
        third = self.request(**dict(self.body, project=""))
        self.assertEqual(third["beside"], [])
        ids = [first["id"], second["id"], third["id"]]
        self.assertEqual([j["id"] for j in self.tick()["jobs"]], ids)
        fourth = self.request(**self.body)["id"]
        reply = self.tick(*(said(i) for i in ids))
        self.assertEqual([j["id"] for j in reply["jobs"]], [fourth])
        self.assertEqual({self.state(i) for i in [*ids, fourth]}, {"running"})

    def test_one_ends_while_the_others_go_on(self):
        self.tick()
        ids = [self.request(**self.body)["id"] for _ in range(3)]
        self.tick()
        self.tick(said(ids[1], "failed", exit_code=3), said(ids[0]), said(ids[2]))
        self.assertEqual([self.state(i) for i in ids], ["running", "failed", "running"])
        self.assertEqual(self.request(action="status", id=ids[1])["exit_code"], 3)
        # Its result again, after a lost answer, changes nothing.
        self.tick(said(ids[1], "success"), said(ids[0]), said(ids[2]))
        self.assertEqual(self.state(ids[1]), "failed")

    def test_only_a_job_the_client_does_not_know_is_interrupted(self):
        self.tick()
        ids = [self.request(**self.body)["id"] for _ in range(3)]
        self.tick()
        reply = self.tick(said(ids[0]), said(ids[2]))
        self.assertEqual([self.state(i) for i in ids], ["running", "interrupted", "running"])
        # It is never started a second time.
        self.assertEqual(reply["jobs"], [])
        self.tick()
        self.assertEqual([self.state(i) for i in ids], ["interrupted"] * 3)

    def test_a_stop_reaches_only_its_job(self):
        self.tick()
        ids = [self.request(**self.body)["id"] for _ in range(3)]
        self.tick()
        for job in ids[1:]:
            self.request(action="stop", id=job)
        self.assertEqual(self.tick(*map(said, ids))["stop_jobs"], ids[1:])
        self.tick(said(ids[1], "failed"), said(ids[0]), said(ids[2], "failed"))
        self.assertEqual([self.state(i) for i in ids], ["running", "interrupted", "interrupted"])

    def test_there_is_an_end_to_how_many(self):
        self.tick()
        with patch.object(agent, "JOBS", 3):
            for _ in range(3):
                self.request(**self.body)
            with self.assertRaises(HTTPException) as refused:
                self.request(**self.body)
        self.assertEqual(refused.exception.status_code, 409)
        self.assertIn("3 jobs", refused.exception.detail)

    def test_one_computer_cannot_end_the_files_of_anothers_job(self):
        self.tick(carries=True)
        put = self.request(action="put", data="eA==")["file"]
        waiting = self.request(**self.body, files={"in": put}, returns=["out"])["id"]
        running = self.request(**self.body, files={"in": self.request(action="put", data="eQ==")["file"]}, returns=["out"])["id"]
        other = "b" * 42
        self.q.machines["other"] = dict(name="Other", token=other)
        self.q.machines["temp"] = dict(name="Temporary", token=other, expires=time.time() + 600)
        for machine in ("other", "temp"):
            for reports in (dict(report=said(waiting, "failed")), dict(parallel=True, others=[said(waiting, "failed"), said(running, "success")])):
                self.q.tick(dict(machine=machine, mounted=False, projects={}, **reports), "Bearer " + other)
        files = self.q.agents.files
        given = self.tick(carries=True)["jobs"]
        self.assertEqual([j["id"] for j in given], [waiting, running])
        self.assertEqual(files.given(waiting, "client", 0, 0)[0], b"x")
        files.taken(running, "client", 0, 0, b"done", True)
        self.assertEqual(list(files.results(running, "desktops")), ["out"])

    def test_an_older_client_keeps_one_at_a_time(self):
        def old(**more):
            return self.q.tick(
                dict(machine="client", mounted=True, projects={"Project": []}, work_session=SESSION, **more), "Bearer " + KEY
            )

        self.assertEqual(old(), {})
        first = self.request(**self.body)["id"]
        with self.assertRaises(HTTPException) as refused:
            self.request(**dict(self.body, project=""))
        self.assertIn("too old", refused.exception.detail)
        self.assertEqual(old()["job"]["id"], first)
        self.assertEqual(old(report=said(first)), {})
        self.assertEqual(old(report=said(first, "success")), {})
        self.assertEqual(self.state(first), "success")
        self.request(**self.body)

    def test_reports_that_make_no_sense_are_refused(self):
        self.tick()
        for others in ("x", [1], [dict(id="1", status="running", log="")], [said(1)] * 65):
            with self.assertRaises(HTTPException) as refused:
                self.tick(said(1), others=others)
            self.assertEqual(refused.exception.status_code, 400)


class Together(Shared, test_agent.unittest.TestCase):
    """The real client loop against the real server, without the network."""

    def serve(self, server):
        stop = threading.Event()
        states = []

        def tick(url, token, body, cert):
            self.assertLess(len(json.dumps(body, ensure_ascii=False).encode()), MAX_BODY)
            return server(json.loads(json.dumps(body)))

        for patcher in (
            patch("allmachine.worker.tick", side_effect=tick),
            patch("allmachine.worker.PAUSE", 0.05),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.enterContext(patcher)
        config = dict(url=URL, machine="client", token=KEY, agent_work=True)
        thread = threading.Thread(target=worker.serve, args=(config,), kwargs=dict(stop=stop, notify=states.append), daemon=True)

        def end():
            stop.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())

        self.addCleanup(end)
        thread.start()
        self.until(lambda: self.request(action="list")["machines"])
        return states

    def until(self, true):
        for _ in range(400):
            if true():
                return
            time.sleep(0.025)
        self.fail("It did not happen in time.")

    def job(self, code):
        return self.request(action="run", machine="client", project="", argv=[sys.executable, "-c", code])["id"]

    def current(self, body):
        return self.q.tick(body, "Bearer " + KEY)

    def test_two_jobs_that_wait_for_each_other(self):
        states = self.serve(self.current)
        a, b = self.root / "a", self.root / "b"
        meet = "import pathlib,time\npathlib.Path({!r}).touch()\nwhile not pathlib.Path({!r}).exists(): time.sleep(.02)\nprint({!r})"
        # Each can only end if both run at the same time.
        ids = [self.job(meet.format(str(a), str(b), "one")), self.job(meet.format(str(b), str(a), "two"))]
        self.until(lambda: {self.state(i) for i in ids} == {"success"})
        self.assertEqual([self.request(action="status", id=i)["log"] for i in ids], ["one\n", "two\n"])
        self.assertIn("Running · 2 jobs", states)

    def test_a_stop_leaves_the_other_job_alone(self):
        self.serve(self.current)
        go = self.root / "go"
        wait = f"import pathlib,time\nwhile not pathlib.Path({str(go)!r}).exists(): time.sleep(.02)\nprint('done')"
        ids = [self.job(wait), self.job(wait)]
        self.until(lambda: {self.state(i) for i in ids} == {"running"})
        self.request(action="stop", id=ids[0])
        self.until(lambda: self.state(ids[0]) == "interrupted")
        self.assertEqual(self.state(ids[1]), "running")
        go.touch()
        self.until(lambda: self.state(ids[1]) == "success")

    def test_much_output_from_many_jobs_arrives_whole(self):
        self.serve(self.current)
        # Every character of it takes six in a request.
        code = "import sys; sys.stdout.write('\\x01'*20000)"
        ids = [self.job(code) for _ in range(12)]
        self.until(lambda: {self.state(i) for i in ids} == {"success"})
        self.assertEqual({len(self.request(action="status", id=i)["log"]) for i in ids}, {8192})

    def test_a_client_that_is_ending_takes_no_more(self):
        stop, sent = threading.Event(), []

        def tick(url, token, body, cert):
            sent.append(body)
            if len(sent) == 1:
                stop.set()  # While the server's answer is on its way.
                return dict(parallel=True, jobs=[dict(id=n, project="", argv=["true"]) for n in (7, 8)], stop_jobs=[])
            return dict(parallel=True, jobs=[], stop_jobs=[])

        with patch("allmachine.worker.tick", side_effect=tick), patch.object(worker, "run_job") as run:
            worker.serve(dict(url=URL, machine="client", token=KEY, agent_work=True), stop=stop)
        run.assert_not_called()
        told = [sent[1]["report"], *sent[1]["others"]]
        self.assertEqual([(r["id"], r["status"]) for r in told], [(7, "failed"), (8, "failed")])
        self.assertNotIn("work_session", sent[1])

    def test_a_command_ends_with_the_time_of_a_temporary_machine(self):
        """One without a time limit would go on, and nobody could stop it from the dashboard."""
        stop, give_up, sent = threading.Event(), threading.Event(), []
        mark = self.root / "mark"
        code = f"import pathlib,time\nwhile True:\n pathlib.Path({str(mark)!r}).write_text(str(time.time())); time.sleep(.05)"

        def tick(url, token, body, cert):
            sent.append(body)
            if stop.is_set():
                raise OSError("The key is refused now.")
            jobs = [dict(id=1, project="", argv=[sys.executable, "-c", code], work_session=body["work_session"])] if len(sent) == 1 else []
            return dict(parallel=True, jobs=jobs, stop_jobs=[])

        config = dict(url=URL, machine="client", token=KEY, agent_work=True, timeout=0, give_up=give_up)
        with patch("allmachine.worker.tick", side_effect=tick), patch("allmachine.worker.PAUSE", 0.05), contextlib.redirect_stdout(io.StringIO()):
            thread = threading.Thread(target=worker.serve, args=(config,), kwargs=dict(stop=stop), daemon=True)
            thread.start()
            self.until(mark.exists)
            give_up.set()
            stop.set()
            thread.join(12)
        self.assertFalse(thread.is_alive())
        last = mark.read_text()
        time.sleep(0.3)
        self.assertEqual(mark.read_text(), last)

    def test_an_ended_job_waits_until_its_output_fits(self):
        class Ended:
            def __init__(self, number, status):
                self.id, self.status = number, status

            def report(self):
                return dict(id=self.id, status=self.status, log="x" * 4000, **(dict(exit_code=0) if self.status == "success" else {}))

        jobs = [Ended(1, "running"), Ended(2, "success"), Ended(3, "success"), Ended(4, "success")]
        told = worker.job_reports(jobs, room=9500)
        self.assertEqual([(r["id"], r["status"]) for r in told], [(2, "success"), (3, "success"), (4, "running"), (1, "running")])
        self.assertEqual([len(r["log"]) for r in told[:2]], [4000, 4000])
        self.assertNotIn("exit_code", told[2])
        self.assertLess(sum(len(r["log"]) for r in told), 9500)

    def test_jobs_outlive_a_change_to_an_older_server(self):
        # A server that was put back to one from before this knows one report.
        older = threading.Event()

        def server(body):
            if older.is_set():
                body = {k: v for k, v in body.items() if k not in ("parallel", "others")}
            return self.current(body)

        self.serve(server)
        go = self.root / "go"
        wait = f"import pathlib,time\nwhile not pathlib.Path({str(go)!r}).exists(): time.sleep(.02)"
        ids = [self.job(wait) for _ in range(3)]
        self.until(lambda: {self.state(i) for i in ids} == {"running"})
        older.set()
        time.sleep(0.3)
        self.assertEqual({self.state(i) for i in ids}, {"running"})
        go.touch()
        self.until(lambda: {self.state(i) for i in ids} == {"success"})


@test_agent.unittest.skipIf(sys.platform == "win32", "The desktop tool runs on Linux")
class Command(test_agent.unittest.TestCase):
    def test_it_says_what_else_runs_in_the_project(self):
        spec = importlib.util.spec_from_file_location("agent_tool", ROOT / "deploy/container/agent.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        tool.refresh_guide = lambda: None  # It would be this computer's own home.

        def run(beside):
            replies = [dict(id=9, status="queued", beside=beside), dict(id=9, status="success", exit_code=0)]
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.object(tool, "request", lambda args: replies.pop(0)),
                patch.object(tool, "exchange", side_effect=ConnectionRefusedError), patch.object(tool.time, "sleep"),
                patch.object(sys, "argv", ["allmachine", "run", "pc", "--project", "Game", "--", "make"]),
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
            ):  # fmt: skip
                tool.main()
            self.assertEqual(json.loads(out.getvalue())["status"], "success")
            return err.getvalue()

        self.assertIn("job 4 on laptop, 7 on pc", run([dict(id=4, machine="laptop"), dict(id=7, machine="pc")]))
        self.assertNotIn("Also running", run([]))
