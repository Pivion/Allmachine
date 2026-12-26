"""Redeploying from a Development cloud desktop: host opt-in, bounds and rollback."""

import json
import os
import subprocess
import tarfile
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


class ManagerSide(unittest.TestCase):
    def setUp(self):
        from deploy.container import manager

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = Path(tmp.name)
        self.sent = []

        def engine(method, path, body=None):
            self.sent.append((method, path, body))
            return dict(ME, Id="new")

        self.c = object.__new__(manager.Controller)
        self.c.single, self.c.project, self.c.image, self.c.bus = False, "sample", "image", "bus"
        for patcher in (
            patch.object(manager, "engine", engine),
            patch.object(manager, "series", lambda labels: []),
            patch.object(manager, "BUS", self.bus),
            patch.object(self.c, "dashboard", lambda: SERVER, create=True),
            patch.dict(os.environ, SETTINGS),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_last_result_is_kept_before_the_next_one_clears_it(self):
        from allmachine import deploys

        last = dict(state="succeeded", step="Deployed", started=5, finished=9, commit="b" * 40)
        (self.bus / "deploy.json").write_text(json.dumps(last))
        self.c.perform(dict(op="deploy", commit=COMMIT, by="Agent desktop"))
        self.assertFalse((self.bus / "deploy.json").exists())
        (entry,) = deploys.describe(self.bus)
        self.assertEqual((entry["state"], entry["finished"]), ("succeeded", 9))
        created = next(body for _, path, body in self.sent if "create" in path)
        self.assertIn("DEPLOY_BY=Agent desktop", created["Env"])

    def test_the_desktops_command_alone_gets_no_docker(self):
        server = dict(SERVER, Mounts=[*SERVER["Mounts"], dict(Type="volume", Name="workspace", Destination="/opt/allmachine/workspace")])
        with patch.object(self.c, "dashboard", lambda: server):
            self.c.single = True  # Also there nothing of the server is within reach.
            self.c.perform(dict(op="deploy", commit=COMMIT, tools=True, by="Dev"))
        created = next(body for _, path, body in self.sent if "create" in path)
        self.assertEqual(
            sorted(m["Target"] for m in created["HostConfig"]["Mounts"]),
            ["/opt/allmachine/workspace", "/run/allmachine-desktops", "/storage/nas"],
        )
        self.assertEqual(created["HostConfig"]["NetworkMode"], "none")
        # Not even where the release folder lies beside the source.
        inside = dict(ME, Id="new", Config=dict(ME["Config"], Labels={WORKDIR: "/storage/nas/release"}))
        from deploy.container import manager

        server["Mounts"][0]["RW"] = True
        made = manager.tools_only(deployment("sample", "image", server, inside, COMMIT, SETTINGS, "bus"), server)
        self.assertNotIn("/storage/nas/release", [m["Target"] for m in made["HostConfig"]["Mounts"]])
        self.assertTrue(all(m.get("ReadOnly") for m in made["HostConfig"]["Mounts"] if m["Target"].startswith("/storage")))
        self.assertIn("DEPLOY_TOOLS=1", created["Env"])
        self.assertNotIn("DEPLOY_SINGLE=1", created["Env"])
        with self.assertRaises(ValueError):
            self.c.perform(dict(op="deploy", commit=COMMIT, tools="yes"))

    def test_who_started_it_is_optional_and_only_text(self):
        self.c.perform(dict(op="deploy", commit=COMMIT))
        created = next(body for _, path, body in self.sent if "create" in path)
        self.assertFalse([v for v in created["Env"] if v.startswith("DEPLOY_BY")])
        count = len(self.sent)
        for by in ("x" * 81, "a\nb", 5, None, ["x"]):
            with self.assertRaises(ValueError):
                self.c.perform(dict(op="deploy", commit=COMMIT, by=by))
        with self.assertRaises(ValueError):
            self.c.perform(dict(op="deploy", commit=COMMIT, image="x"))
        self.assertEqual(len(self.sent), count)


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

        self.git = git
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

    def commit(self, **files):
        """Commit files of allmachine/ and deploy them next."""
        (self.source / "allmachine").mkdir(exist_ok=True)
        for name, text in files.items():
            (self.source / "allmachine" / (name + ".py")).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "more")
        os.environ["DEPLOY_COMMIT"] = self.git("rev-parse", "HEAD")
        self.calls.clear()
        self_deploy.main()
        number = self.work / "allmachine/BUILD"
        return number.read_text() if number.is_file() else None

    def test_a_deployed_commit_gets_a_build_number(self):
        release = 'SERVER_VERSION = "0.52.0"\nSERVER_NEXT = ()\n'
        # Two commits are there already. The client has nothing new.
        self.assertEqual(self.commit(release=release, updates="NEXT = ()\n"), "0.52.0 build 3\n")
        self.assertEqual(self.status()["version"], "0.52.0 build 3")
        self.assertEqual(self.commit(updates='NEXT = ("New.",)\n'), "0.52.0 build 4\nclient 4\n")
        # A change to the server alone offers clients nothing.
        self.assertEqual(self.commit(server="1\n"), "0.52.0 build 5\nclient 4\n")
        self.assertEqual(self.commit(headless="1\n"), "0.52.0 build 6\nclient 6\n")
        backup = self.work / self.status()["backup"]
        self.assertEqual((backup / "allmachine/BUILD").read_text(), "0.52.0 build 5\nclient 4\n")
        # An older commit has no number, and does not keep the last one.
        self.assertIsNone(self.commit(release='SERVER_VERSION = "0.51.2"\n'))
        self.assertEqual(self.status()["version"], "0.51.2")
        # What cannot be read stops no deployment, and is not run either.
        self.assertIsNone(self.commit(release='SERVER_VERSION = "0.52.0"\nSERVER_NEXT = open("x")\n'))
        self.assertIsNone(self.commit(release="SERVER_NEXT = (\n"))
        self.assertEqual(self.status()["state"], "succeeded")

    def test_tampered_checkout_cannot_change_what_a_commit_builds(self):
        # The checkout is on storage every workspace desktop can write to.
        # Make the wanted commit look like the old one, and add a filter that
        # would rewrite every file and run a command while archiving.
        def git(*args):
            subprocess.run(
                ["git", "-C", str(self.source), *args], check=True, capture_output=True
            )

        git("replace", self.new, self.old)
        proof = self.source.parent / "ran"
        git("config", "filter.evil.smudge", f"sh -c 'touch {proof}; echo hijacked'")
        info = self.source / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text("* filter=evil\n")
        self_deploy.main()
        self.assertEqual((self.work / "app" / "main.py").read_text(), "new\n")
        self.assertFalse(proof.exists())
        self.assertEqual(self.status()["state"], "succeeded")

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

    def publish(self, change=None):
        """Commit the real commands to the test's checkout and publish them."""
        from allmachine import tools

        for name in tools.FILES:
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((Path(__file__).resolve().parents[1] / name).read_bytes())
        if change:
            (self.source / change[0]).write_text(change[1])

        def git(*args):
            return subprocess.run(["git", "-C", str(self.source), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True, text=True).stdout.strip()

        git("add", "-A")
        git("commit", "-q", "-m", "Server 0.60.0: a better command")
        commit = git("rev-parse", "HEAD")
        shared = self.source.parent / "workspace"
        shared.mkdir(exist_ok=True)
        with patch.object(self_deploy, "WORKSPACE", str(shared)), patch.dict(os.environ, dict(DEPLOY_COMMIT=commit, DEPLOY_TOOLS="1", DEPLOY_BY="Dev")):
            self_deploy.start()
        return shared, commit

    def test_the_command_of_a_commit_is_published_alone(self):
        from allmachine import deploys, tools

        shared, commit = self.publish()
        self.assertEqual(self.calls, [])
        self.assertEqual((self.work / "RELEASE").read_text().strip(), self.old)
        about = tools.read(shared)["about"]
        self.assertEqual((about["commit"], about["change"], about["by"]), (commit, "A better command", "Dev"))
        self.assertTrue((shared / "tools/current/deploy/container/agent.py").is_file())
        (entry,) = deploys.describe(self.source.parent)
        self.assertEqual((entry["state"], entry["change"]), ("succeeded", "Only the command of cloud desktops: A better command"))

    def test_a_command_that_does_not_start_is_not_published(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish(("allmachine/worker.py", "import nothing_there"))
        self.assertFalse((self.source.parent / "workspace/tools").exists())

    def test_every_result_is_kept_in_the_history(self):
        from allmachine import deploys

        folder = self.source.parent
        with (
            patch.dict(os.environ, dict(DEPLOY_BY="Agent desktop")),
            patch.object(self_deploy.time, "sleep") as pause,
        ):
            self_deploy.start()
        self.assertFalse((folder / "deploying").exists())
        self.assertTrue(0 < pause.call_args.args[0] <= 20)
        (entry,) = deploys.describe(folder)
        self.assertEqual(
            (entry["state"], entry["commit"], entry["change"], entry["by"]),
            ("succeeded", self.new, "Two", "Agent desktop"),
        )
        self.assertEqual(entry["backup"], self.status()["backup"])
        self.assertGreaterEqual(entry["finished"], entry["started"])

    def test_the_step_a_deployment_failed_at_is_kept(self):
        from allmachine import deploys

        self.breaks.add("compose build")
        with self.assertRaises(SystemExit):
            self_deploy.main()
        (entry,) = deploys.describe(self.source.parent)
        self.assertEqual((entry["state"], entry["at"]), ("rolled back", "Building the image"))

    def test_a_history_that_cannot_be_written_stops_nothing(self):
        (self.source.parent / "deploys.lock").mkdir()
        self_deploy.main()
        self.assertEqual(self.status()["state"], "succeeded")
        self.assertEqual((self.work / "RELEASE").read_text().strip(), self.new)

    def test_past_deployments_are_told_apart_by_what_they_changed(self):
        from allmachine import deploys

        (self.work / ("before-deploy-" + self.old[:8] + ".abc")).mkdir()
        self_deploy.main()
        entries = {e["commit"]: e for e in deploys.describe(self.source.parent)}
        self.assertEqual(entries[self.old]["change"], "One")
        self.assertEqual(entries[self.old]["state"], "unknown")

    def test_unknown_commit_changes_nothing(self):
        with patch.dict(os.environ, dict(DEPLOY_COMMIT="b" * 40)):
            with self.assertRaises(RuntimeError):
                self_deploy.main()
        self.assertEqual((self.work / "app" / "main.py").read_text(), "old\n")
        self.assertEqual(self.calls, [])


class SingleLayoutRun(unittest.TestCase):
    """Redeploying a single-container installation, with Docker replaced."""

    def setUp(self):
        import sqlite3

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.source, self.work, self.config = base / "source", base / "stack", base / "config"
        for folder in (self.source, self.work, self.config / "data"):
            folder.mkdir(parents=True)
        (self.work / "compose.yaml").write_text("services: {}\n")
        sqlite3.connect(self.config / "data" / "jobs.sqlite").executescript(
            "create table t(x); insert into t values(7);"
        )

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
        (self.source / "Dockerfile").write_text("FROM scratch\n")
        (self.source / "allmachine").mkdir()
        (self.source / "allmachine/release.py").write_text('SERVER_VERSION = "0.52.0"\nSERVER_NEXT = ("New.",)\n')
        (self.source / "allmachine/updates.py").write_text('NEXT = ("New.",)\n')
        git("add", "-A")
        git("commit", "-q", "-m", "one")
        self.commit = git("rev-parse", "HEAD")
        self.calls = []
        self.breaks = set()
        self.tags = {"example/allmachine:latest": "sha256:old"}
        self.running = "sha256:old"
        real = self_deploy.run

        def run(*command, **options):
            if command[0] != "docker":
                return real(*command, **options)
            line = " ".join(command)
            self.calls.append(line)
            for marker in list(self.breaks):
                if marker in line:
                    self.breaks.discard(marker)
                    raise RuntimeError("docker failed")
            if command[1] == "tag":
                self.tags[command[3]] = self.tags[command[2]]
            if command[1] == "build":
                self.built = Path(options["stdin"]).stat().st_size
                with tarfile.open(options["stdin"]) as pack:
                    self.number = pack.extractfile("allmachine/BUILD").read().decode()
                    self.assertIn("Dockerfile", pack.getnames())
                self.tags["example/allmachine:latest"] = "sha256:new"
            if command[1] == "compose":
                # The new manager replaces the dashboard with its own image.
                self.running = self.tags["example/allmachine:latest"]
            if command[1] == "inspect" and "{{.Id}}" in command:
                return self.tags[command[-1]].encode()
            if command[1] == "inspect":
                state = "unhealthy" if self.running in self.sick else "healthy"
                return (self.running + " " + state).encode()
            return b""

        self.sick = set()
        for patcher in (
            patch.object(self_deploy, "run", run),
            patch.object(self_deploy, "STATUS", base / "deploy.json"),
            patch.object(self_deploy, "state", dict(state="running", step="", log=[])),
            patch.object(self_deploy, "Path", self.rooted(base)),
            patch.object(self_deploy.time, "sleep"),
            patch.dict(
                os.environ,
                dict(
                    DEPLOY_SINGLE="1",
                    DEPLOY_COMMIT=self.commit,
                    DEPLOY_SOURCE=str(self.source),
                    DEPLOY_WORKDIR=str(self.work),
                    DEPLOY_IMAGE="example/allmachine:latest",
                    DEPLOY_DASHBOARD="allmachine-dashboard",
                ),
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.status = lambda: json.loads((base / "deploy.json").read_text())

    def rooted(self, base):
        """Send the script's /config to a temporary folder."""
        config = self.config

        def path(*parts):
            made = Path(*parts)
            text = str(made)
            if text == "/config" or text.startswith("/config/"):
                return config / text[len("/config") :].lstrip("/")
            return made

        return path

    def test_builds_restarts_and_keeps_a_backup(self):
        self_deploy.main()
        self.assertEqual(self.status()["state"], "succeeded")
        self.assertGreater(self.built, 0)
        self.assertEqual(self.number, "0.52.0 build 1\nclient 1\n")
        self.assertEqual(self.status()["version"], "0.52.0 build 1")
        self.assertEqual(self.running, "sha256:new")
        self.assertEqual((self.config / "RELEASE").read_text().strip(), self.commit)
        backup = self.config / self.status()["backup"]
        self.assertEqual((backup / "compose.yaml").read_text(), "services: {}\n")
        import sqlite3

        saved = sqlite3.connect(backup / "jobs.sqlite").execute("select x from t").fetchone()
        self.assertEqual(saved, (7,))
        self.assertEqual(self.tags["allmachine:before-deploy-" + self.commit[:8]], "sha256:old")

    def test_unhealthy_dashboard_brings_the_old_image_back(self):
        self.sick.add("sha256:new")
        with patch.object(self_deploy.time, "monotonic", side_effect=iter(range(0, 100000, 60))):
            with self.assertRaises(SystemExit) as stop:
                self_deploy.main()
        self.assertEqual(stop.exception.code, 1)
        self.assertEqual(self.status()["state"], "rolled back")
        self.assertEqual(self.tags["example/allmachine:latest"], "sha256:old")
        self.assertEqual(self.running, "sha256:old")

    def update(self, **changes):
        """Run the container as the manager starts it for a signed release."""
        import base64

        from allmachine import selfupdate
        from tests.test_server_update import IMAGE, PUBLIC, signed

        body, signature = signed(**changes)
        self.tags[IMAGE] = "sha256:published"
        with (
            patch.object(selfupdate, "UPDATE_KEYS", (PUBLIC,)),
            patch.dict(
                os.environ,
                dict(
                    UPDATE_MANIFEST=base64.b64encode(body).decode(),
                    UPDATE_SIGNATURE=base64.b64encode(signature).decode(),
                ),
            ),
        ):
            self_deploy.start()
        return IMAGE

    def test_signed_release_is_pulled_by_digest_and_takes_the_managers_name(self):
        image = self.update()
        self.assertEqual(self.status()["state"], "succeeded")
        self.assertIn("docker pull -q " + image, self.calls)
        self.assertIn("@sha256:", image)
        # Nothing was built: the published image now carries the manager's name.
        self.assertFalse(any("docker build" in call for call in self.calls))
        self.assertEqual(self.tags["example/allmachine:latest"], "sha256:published")
        self.assertEqual(self.running, "sha256:published")
        self.assertEqual(self.tags["allmachine:before-update-99.0.0"], "sha256:old")
        self.assertEqual((self.config / "RELEASE").read_text().strip(), "v99.0.0 " + image)
        backup = self.config / self.status()["backup"]
        self.assertTrue((backup / "jobs.sqlite").is_file())

    def test_signed_release_that_does_not_start_is_put_back(self):
        self.sick.add("sha256:published")
        with patch.object(self_deploy.time, "monotonic", side_effect=iter(range(0, 100000, 60))):
            with self.assertRaises(SystemExit) as stop:
                self.update()
        self.assertEqual(stop.exception.code, 1)
        self.assertEqual(self.status()["state"], "rolled back")
        self.assertEqual(self.tags["example/allmachine:latest"], "sha256:old")
        self.assertEqual(self.running, "sha256:old")
        # A release that was put back is not recorded as the running one.
        marker = self.config / "RELEASE"
        self.assertNotIn("99.0.0", marker.read_text() if marker.exists() else "")

    def test_release_that_cannot_be_downloaded_changes_nothing(self):
        self.breaks.add("docker pull")
        with self.assertRaises(SystemExit) as stop:
            self.update()
        self.assertEqual(stop.exception.code, 3)
        self.assertEqual(self.status()["state"], "failed")
        self.assertEqual(self.tags["example/allmachine:latest"], "sha256:old")
        self.assertFalse(any("compose" in call for call in self.calls))

    def test_unsigned_or_older_release_is_refused_before_anything_happens(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        with self.assertRaises(ValueError):
            self.update(key=Ed25519PrivateKey.generate())
        self.assertEqual(self.calls, [])
        with self.assertRaises(SystemExit) as stop:
            self.update(version="0.0.1")
        self.assertEqual(stop.exception.code, 4)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.running, "sha256:old")

    def test_failed_build_leaves_everything_running(self):
        self.breaks.add("docker build")
        with self.assertRaises(RuntimeError):
            self_deploy.main()
        self.assertEqual(self.running, "sha256:old")
        self.assertFalse(any("compose" in call for call in self.calls))
