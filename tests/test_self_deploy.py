"""Redeploying from a Development cloud desktop: host opt-in, bounds and rollback."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy.container import self_deploy
from deploy.container.manager import DEPLOY, OWNER, WORKDIR, deployment

COMMIT = "a" * 40
SETTINGS = dict(
    SELF_DEPLOY_SOURCE="/storage/nas/Allmachine",
    SELF_DEPLOY_DOCKER="/usr/bin/docker",
    SELF_DEPLOY_PLUGINS="/usr/libexec/docker/cli-plugins",
)
SERVER = {
    "Config": {"Env": ["PROJECT_GID=3000", "PRIVATE=do-not-pass"]},
    "Mounts": [
        dict(Type="bind", Source="/srv/projects", Destination="/storage/nas", RW=True),
        dict(Type="volume", Name="data", Destination="/var/lib/allmachine", RW=True),
    ],
}
ME = {"Config": {"Labels": {WORKDIR: "/home/host/Allmachine"}}}


class DeploymentSpec(unittest.TestCase):
    def spec(self, commit=COMMIT, server=SERVER, me=ME, **settings):
        return deployment(
            "sample", "sha256:image", server, me, commit, {**SETTINGS, **settings}, "bus"
        )

    def test_off_until_the_host_opts_in(self):
        with self.assertRaisesRegex(ValueError, "SELF_DEPLOY_SOURCE"):
            self.spec(SELF_DEPLOY_SOURCE="")

    def test_only_an_exact_commit_and_installation_paths(self):
        for commit in ("main", "a" * 39, "A" * 40, COMMIT + "; id", None, ["x"]):
            with self.assertRaises(ValueError):
                self.spec(commit=commit)
        for source in (
            "/etc",
            "/storage/nas/../../etc",
            "/var/lib/allmachine/x",
            "storage/nas/x",
            "/storage/nas/a b",
            "/storage/nasty/Allmachine",
        ):
            with self.assertRaises(ValueError, msg=source):
                self.spec(SELF_DEPLOY_SOURCE=source)
        with self.assertRaises(ValueError):
            self.spec(SELF_DEPLOY_DOCKER="/usr/bin/docker --host x")
        with self.assertRaises(ValueError):
            self.spec(me={"Config": {"Labels": {WORKDIR: "relative/path"}}})
        with self.assertRaises(ValueError):
            self.spec(me={"Config": {"Labels": {}}})

    def test_container_gets_only_what_a_deployment_needs(self):
        spec = self.spec()
        self.assertNotIn("do-not-pass", json.dumps(spec))
        self.assertEqual(spec["Labels"], {OWNER: "sample", DEPLOY: COMMIT})
        self.assertEqual(
            spec["Entrypoint"],
            ["/opt/allmachine/venv/bin/python", "-m", "container.self_deploy"],
        )
        self.assertIn("DEPLOY_COMMIT=" + COMMIT, spec["Env"])
        self.assertIn("PROJECT_GID=3000", spec["Env"])
        host = spec["HostConfig"]
        self.assertFalse(host.get("Privileged"))
        self.assertFalse(host.get("CapAdd"))
        mounts = {m["Target"]: m for m in host["Mounts"]}
        self.assertEqual(
            sorted(mounts),
            sorted(
                [
                    "/storage/nas",
                    "/var/run/docker.sock",
                    "/home/host/Allmachine",
                    "/usr/local/bin/docker",
                    "/usr/local/lib/docker/cli-plugins",
                    "/run/allmachine-desktops",
                ]
            ),
        )
        self.assertTrue(mounts["/storage/nas"]["ReadOnly"])
        self.assertEqual(mounts["/storage/nas"]["Source"], "/srv/projects")
        self.assertEqual(mounts["/home/host/Allmachine"]["Source"], "/home/host/Allmachine")
        self.assertTrue(mounts["/usr/local/bin/docker"]["ReadOnly"])


class DeployRun(unittest.TestCase):
    """The real script against a real repository, with Docker replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.source = base / "source"
        self.work = base / "release"
        self.source.mkdir()
        self.work.mkdir()

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(self.source), *args],
                check=True,
                capture_output=True,
                text=True,
                env=dict(
                    os.environ,
                    GIT_AUTHOR_NAME="t",
                    GIT_AUTHOR_EMAIL="t@example.com",
                    GIT_COMMITTER_NAME="t",
                    GIT_COMMITTER_EMAIL="t@example.com",
                ),
            ).stdout.strip()

        git("init", "-q")
        (self.source / "app").mkdir()
        (self.source / "app" / "main.py").write_text("old\n")
        (self.source / "compose.yaml").write_text("old\n")
        git("add", "-A")
        git("commit", "-q", "-m", "one")
        self.old = git("rev-parse", "HEAD")
        (self.source / "app" / "main.py").write_text("new\n")
        git("commit", "-q", "-am", "two")
        self.new = git("rev-parse", "HEAD")
        (self.work / "app").mkdir()
        (self.work / "app" / "main.py").write_text("old\n")
        (self.work / "compose.yaml").write_text("old\n")
        (self.work / ".env").write_text("SETTING=1\n")
        (self.work / "RELEASE").write_text(self.old + "\n")
        self.calls = []
        self.breaks = set()
        real = self_deploy.run

        def run(*command, **options):
            if command[0] != "docker":
                return real(*command, **options)
            self.calls.append(" ".join(command))
            if command[:2] == ("docker", "cp"):
                Path(command[-1]).write_bytes(b"database")
            for marker in list(self.breaks):
                if marker in self.calls[-1]:
                    self.breaks.discard(marker)
                    raise RuntimeError("docker failed")
            return b""

        for patcher in (
            patch.object(self_deploy, "run", run),
            patch.object(self_deploy, "STATUS", base / "deploy.json"),
            patch.object(self_deploy, "state", dict(state="running", step="", log=[])),
            patch.dict(
                os.environ,
                dict(
                    DEPLOY_COMMIT=self.new,
                    DEPLOY_SOURCE=str(self.source),
                    DEPLOY_WORKDIR=str(self.work),
                ),
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.status = lambda: json.loads((base / "deploy.json").read_text())

    def test_deploys_a_commit_after_backing_up(self):
        self_deploy.main()
        self.assertEqual((self.work / "app" / "main.py").read_text(), "new\n")
        self.assertEqual((self.work / "RELEASE").read_text().strip(), self.new)
        self.assertEqual((self.work / ".env").read_text(), "SETTING=1\n")
        backup = self.work / self.status()["backup"]
        self.assertEqual((backup / "app" / "main.py").read_text(), "old\n")
        self.assertEqual((backup / ".env").read_text(), "SETTING=1\n")
        self.assertEqual((backup / "jobs.sqlite").read_bytes(), b"database")
        self.assertEqual(backup.stat().st_mode & 0o077, 0)
        self.assertEqual(self.status()["state"], "succeeded")
        order = [c for c in self.calls if "tag" in c or "compose" in c]
        self.assertEqual(
            order,
            [
                "docker tag allmachine:local allmachine:before-deploy-" + self.new[:8],
                "docker compose build -q",
                "docker compose up -d --no-build --wait",
            ],
        )

    def test_failed_release_is_rolled_back(self):
        self.breaks.add("compose up")
        with self.assertRaises(SystemExit) as stop:
            self_deploy.main()
        self.assertEqual(stop.exception.code, 1)
        self.assertEqual((self.work / "app" / "main.py").read_text(), "old\n")
        self.assertEqual((self.work / "RELEASE").read_text().strip(), self.old)
        self.assertEqual(self.status()["state"], "rolled back")
        self.assertEqual(
            self.calls[-2:],
            [
                "docker tag allmachine:before-deploy-" + self.new[:8] + " allmachine:local",
                "docker compose up -d --no-build --wait",
            ],
        )

    def test_unknown_commit_changes_nothing(self):
        with patch.dict(os.environ, dict(DEPLOY_COMMIT="b" * 40)):
            with self.assertRaises(RuntimeError):
                self_deploy.main()
        self.assertEqual((self.work / "app" / "main.py").read_text(), "old\n")
        self.assertEqual(self.calls, [])
