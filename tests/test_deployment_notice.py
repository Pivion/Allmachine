"""Dashboard downtime is explained only while a recent notice exists."""

import os
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from allmachine import client, common, updates, worker
from deploy.container import agent, notes, self_deploy, tunnel

URL = "https://work.example.org"


class Notice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.enterContext(patch.dict(os.environ, {"APPDATA": str(self.root)}))

    def test_notice_period_counts_build_time_and_cleanup_survives_failure(self):
        bridge = self.root / "main"
        bridge.mkdir()
        self.enterContext(patch.object(self_deploy, "STATUS", self.root / "deploy.json"))
        with self.assertRaisesRegex(RuntimeError, "failed"), self_deploy.announcement():
            self.assertTrue(common.notice_active(bridge / "deploying"))
            self.assertTrue(common.notice_active(self.root / "deploying"))
            end = self_deploy.switch_after
            with patch.object(time, "monotonic", side_effect=[end - 3, end + 5]), patch.object(time, "sleep") as sleep:
                self_deploy.wait_for_clients()
                self_deploy.wait_for_clients()
                sleep.assert_called_once_with(3)
            raise RuntimeError("failed")
        self.assertFalse((bridge / "deploying").exists())
        self.assertFalse((self.root / "deploying").exists())

    def test_refresh_expiry_and_no_links_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "main").symlink_to(outside)
        desk = self.root / ("d" + "0" * 16)
        desk.mkdir()
        marker = desk / "deploying"
        marker.symlink_to(outside)
        os.utime(outside, (1, 1))
        self_deploy.mark_deployment(self.root, True)
        self.assertFalse(common.notice_active(marker))
        self.assertEqual(outside.stat().st_mtime, 1)
        self.assertFalse((outside / "deploying").exists())
        marker.unlink()
        self_deploy.mark_deployment(self.root, True)
        os.utime(marker, (1, 1))
        self.assertFalse(common.notice_active(marker))
        self_deploy.mark_deployment(self.root, True)
        self.assertTrue(common.notice_active(marker))

    def test_worker_caches_only_for_its_server_until_recovery_or_timeout(self):
        def run(reply, **options):
            stop = threading.Event()

            def tick(*args):
                stop.set()
                return reply

            cfg = dict(url=URL, machine="pc", token="a" * 40, metrics=False, **options)
            with patch.object(worker, "tick", tick):
                worker.serve(cfg, stop=stop)

        marker = common.notice_path(URL)
        run(dict(deploying=True), give_up=threading.Event())
        self.assertFalse(marker.exists())
        run(dict(deploying=True))
        error = ConnectionRefusedError()
        self.assertIn("being deployed", str(client.network_failure(URL, error)))
        self.assertNotIn("being deployed", str(client.network_failure(URL + ".other", error)))
        self.assertFalse(common.deployment_error(URL, URLError(ssl.SSLError())))
        for code in (401, 403, 404, 502, 503, 504):
            with HTTPError(URL, code, "test", {}, None) as exc:
                self.assertEqual(common.deployment_error(URL, exc), code >= 502)
        os.utime(marker, (1, 1))
        self.assertFalse(common.deployment_error(URL, error))
        run(dict(deploying=True))
        run({})
        self.assertFalse(marker.exists())

    def test_command_failures_keep_real_refusals(self):
        common.cache_notice(URL, True)
        with patch("allmachine.worker.build_opener") as opener:
            opener.return_value.open.side_effect = ConnectionRefusedError()
            with self.assertRaisesRegex(ConnectionError, "being deployed"):
                worker.machine_post(URL, "agents-machine", "test", {})
            opener.return_value.open.side_effect = HTTPError(URL, 403, "test", {}, None)
            with self.assertRaisesRegex(ValueError, "403"):
                worker.machine_post(URL, "agents-machine", "test", {})
        with patch.object(updates, "read_package", side_effect=URLError("down")):
            with self.assertRaisesRegex(ConnectionError, "being deployed"):
                updates.check(URL)

    def test_desktop_commands_report_downtime_after_connection_loss(self):
        self.enterContext(patch.dict(os.environ, SHARED_WORKSPACE="1"))
        self.enterContext(patch.object(worker, "desktop_notice", return_value=common.DEPLOYING))
        with patch.object(agent, "connected_exchange", side_effect=ConnectionRefusedError()):
            with self.assertRaisesRegex(ConnectionError, "being deployed"):
                agent.request(dict(action="list"))
        path = str(self.root / "missing.sock")
        with self.assertRaisesRegex(ConnectionError, "being deployed"):
            notes.ask({}, path)
        with self.assertRaisesRegex(SystemExit, "being deployed"):
            tunnel.Channel(path)
