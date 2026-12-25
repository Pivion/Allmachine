import json
import multiprocessing
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from allmachine import deploys

A, B = "a" * 40, "b" * 40


def write_many(folder, first):
    for n in range(20):
        deploys.note(folder, dict(started=first + n, commit=A, state="succeeded"))


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "run"
        self.folder.mkdir()
        self.backups = Path(tmp.name) / "backups"
        self.backups.mkdir()

    def backup(self, name, when):
        (self.backups / name).mkdir()
        os.utime(self.backups / name, (when, when))

    def test_one_deployment_is_one_entry_from_start_to_end(self):
        state = dict(state="running", step="Checking the commit", started=100, commit=A, log=["x"])
        deploys.note(self.folder, state)
        state.update(step="Building the image", backup="backups/before-deploy-aaaaaaaa.x")
        deploys.note(self.folder, state)
        state.update(step="Deployed", state="succeeded", finished=140)
        deploys.note(self.folder, state)
        (entry,) = deploys.describe(self.folder, now=200)
        self.assertEqual((entry["state"], entry["started"], entry["finished"]), ("succeeded", 100, 140))
        self.assertNotIn("log", entry)
        self.assertEqual((self.folder / "deploys.json").stat().st_mode & 0o777, 0o644)

    def test_newest_first_and_no_more_than_the_limit(self):
        with unittest.mock.patch.object(deploys, "LIMIT", 3):
            for when in (5, 1, 4, 2, 3):
                deploys.note(self.folder, dict(started=when, commit=A, state="succeeded"))
        self.assertEqual([e["started"] for e in deploys.describe(self.folder)], [5, 4, 3])

    def test_a_deployment_that_was_cut_off_is_interrupted(self):
        running = dict(state="running", step="Building the image", started=1000, commit=A)
        deploys.note(self.folder, running)
        (self.folder / "deploy.json").write_text(json.dumps(running))
        self.assertEqual(deploys.describe(self.folder, now=1500)[0]["state"], "running")
        self.assertEqual(deploys.describe(self.folder, now=1000 + 3 * 3600)[0]["state"], "interrupted")
        # Another has started since, so this one cannot be running.
        (self.folder / "deploy.json").write_text(json.dumps(dict(running, started=1400, commit=B)))
        states = {e["commit"]: e["state"] for e in deploys.describe(self.folder, now=1500)}
        self.assertEqual(states, {A: "interrupted", B: "running"})

    def test_past_deployments_come_from_their_backups(self):
        self.backup("before-deploy-aaaaaaaa.x1", 100)
        self.backup("before-update-0.51.0_edge.2.x2", 200)
        self.backup("something-else.x3", 300)
        for _ in range(2):  # Every start of the manager looks again.
            deploys.seed(self.folder, self.backups, "backups/")
        update, deploy = deploys.describe(self.folder)
        self.assertEqual((deploy["commit"], deploy["state"], deploy["started"]), ("aaaaaaaa", "unknown", 100))
        self.assertEqual(deploy["backup"], "backups/before-deploy-aaaaaaaa.x1")
        self.assertEqual((update["version"], update["state"]), ("0.51.0-edge.2", "unknown"))

    def test_the_result_of_an_older_process_is_taken_over(self):
        # The process that installs this feature does not know the history yet.
        self.backup("before-deploy-aaaaaaaa.x1", 105)
        deploys.seed(self.folder, self.backups, "backups/")
        done = dict(state="succeeded", step="Deployed", started=100, finished=140, commit=A)
        done["backup"] = "backups/before-deploy-aaaaaaaa.x1"
        (self.folder / "deploy.json").write_text(json.dumps(done))
        (shown,) = deploys.describe(self.folder)
        self.assertEqual((shown["state"], shown["commit"]), ("succeeded", A))
        deploys.settle(self.folder)
        (self.folder / "deploy.json").unlink()
        (kept,) = deploys.describe(self.folder)
        self.assertEqual((kept["state"], kept["started"], kept["finished"]), ("succeeded", 100, 140))

    def test_what_changed_is_filled_in_for_past_deployments(self):
        self.backup("before-deploy-aaaaaaaa.x1", 100)
        self.backup("before-deploy-bbbbbbbb.x2", 200)
        deploys.seed(self.folder, self.backups)
        known = {"aaaaaaaa": dict(commit=A, version="0.1.0", change="Something")}
        deploys.fill(self.folder, lambda commit: known.get(commit, {}))
        second, first = deploys.describe(self.folder)
        self.assertEqual((first["commit"], first["version"], first["change"]), (A, "0.1.0", "Something"))
        self.assertEqual(second["commit"], "bbbbbbbb")

    def test_who_started_a_past_deployment_comes_from_the_change_log(self):
        self.backup("before-deploy-aaaaaaaa.x1", 1000)
        self.backup("before-deploy-aaaaaaaa.x2", 5000)
        deploys.seed(self.folder, self.backups)
        deploys.note(self.folder, dict(started=9500, commit=A, by="Ana", state="succeeded"))
        starts = [
            dict(time=998, action="deploy aaaaaaaaaaaa", by="Agent desktop"),
            dict(time=9499, action="deploy aaaaaaaaaaaa", by="Agent desktop"),
        ]
        self.assertEqual(
            [e.get("by") for e in deploys.describe(self.folder, starts)], ["Ana", None, "Agent desktop"]
        )

    def test_a_damaged_file_is_an_empty_history(self):
        for text in ("{", "[]x", '{"a":1}', '[1,"x",{"commit":"y"}]', ""):
            (self.folder / "deploys.json").write_text(text)
            self.assertEqual(deploys.describe(self.folder), [])
        deploys.note(self.folder, dict(started=1, commit=A, state="succeeded"))
        self.assertEqual(len(deploys.describe(self.folder)), 1)

    def test_two_writers_lose_nothing(self):
        work = multiprocessing.get_context("fork")
        both = [work.Process(target=write_many, args=(self.folder, first)) for first in (100, 200)]
        for one in both:
            one.start()
        for one in both:
            one.join()
        self.assertEqual(len(deploys.describe(self.folder)), 40)

    def test_a_subject_becomes_one_plain_line(self):
        self.assertEqual(
            deploys.tidy("Server 0.49.1, client 0.29.0: a terminal menu"), "A terminal menu"
        )
        self.assertEqual(deploys.tidy("Server 0.49.2: a choice"), "A choice")
        self.assertEqual(deploys.tidy("Fix \x1b[31mred\x07 <b>"), "Fix [31mred <b>")
        self.assertEqual(len(deploys.tidy("x" * 999)), 200)
        self.assertEqual(deploys.tidy(""), "")
