"""Server updates: only a genuine, newer, signed release is ever installed."""

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from allmachine import release, selfupdate
from allmachine.accounts import Accounts
from deploy.container import self_deploy
from deploy.container.manager import DEPLOY, WORKDIR, updating

KEY = Ed25519PrivateKey.generate()
PUBLIC = (
    KEY.public_key()
    .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    .hex()
)
IMAGE = release.UPDATE_IMAGE + "@sha256:" + "ab" * 32


def signed(key=KEY, **changes):
    data = dict(version="99.0.0", channel="stable", image=IMAGE, notes=["New."])
    data.update(changes)
    body = json.dumps(data).encode()
    return body, key.sign(body)


class Verification(unittest.TestCase):
    def check(self, body, signature):
        return selfupdate.verify(body, signature, keys=(PUBLIC,))

    def test_genuine_release_is_accepted(self):
        found = self.check(*signed())
        self.assertEqual(found["version"], "99.0.0")
        self.assertEqual(found["image"], IMAGE)

    def test_anything_else_is_refused(self):
        body, signature = signed()
        with self.assertRaisesRegex(ValueError, "no release signing key"):
            selfupdate.verify(body, signature, keys=())
        cases = [
            (body.replace(b"99.0.0", b"99.0.1"), signature),
            (body, bytes(64)),
            (body, signature[:-1]),
            signed(key=Ed25519PrivateKey.generate()),
            signed(image="ghcr.io/someone-else/allmachine@sha256:" + "ab" * 32),
            signed(image=release.UPDATE_IMAGE + ":latest"),
            signed(image=IMAGE + " --privileged"),
            signed(version="99.0"),
            signed(version="99.0.0; id"),
            signed(channel="edge"),
            signed(version="99.0.0-edge.4"),
            signed(notes="text"),
            signed(notes=["x" * 301]),
            signed(notes=["a"] * 21),
            (b"x" * 5000, KEY.sign(b"x" * 5000)),
            (b"[]", KEY.sign(b"[]")),
        ]
        for body, signature in cases:
            with self.assertRaises(ValueError, msg=body[:80]):
                self.check(body, signature)

    def test_a_build_of_a_commit_sorts_after_its_version_and_is_never_published(self):
        order = ["0.52.0", "0.52.0 build 9", "0.52.0 build 1260", "0.52.1-edge.1", "0.53.0"]
        self.assertEqual(sorted(reversed(order), key=selfupdate.rank), order)
        for bad in ("0.52.0 build", "0.52.0 build 0", "0.52.0 build x", "0.52.0 build 1 build 2"):
            with self.assertRaises(ValueError):
                selfupdate.rank(bad)
        with self.assertRaises(ValueError):
            self.check(*signed(version="99.0.0 build 4"))

    def test_edge_builds_sort_before_their_release(self):
        order = ["0.9.0", "0.10.0-edge.2", "0.10.0-edge.11", "0.10.0", "0.10.1-edge.1"]
        self.assertEqual(sorted(reversed(order), key=selfupdate.rank), order)
        self.assertTrue(selfupdate.newer("0.10.0", "0.10.0-edge.99"))
        self.assertFalse(selfupdate.newer("0.9.0", "0.9.0"))
        self.assertEqual(
            self.check(*signed(version="99.0.0-edge.4", channel="edge"))["channel"],
            "edge",
        )


class Checking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "state.sqlite"
        Accounts(path, setup_token="token")
        self.feed = {}
        self.updates = selfupdate.Updates(
            path, fetch=lambda channel: self.feed[channel], keys=(PUBLIC,)
        )
        self.path = path

    def test_finds_only_newer_releases_on_the_chosen_channel(self):
        self.feed["stable"] = signed()
        self.assertEqual(self.updates.check()["version"], "99.0.0")
        request = self.updates.request("99.0.0")
        self.assertEqual(base64.b64decode(request["manifest"]), self.feed["stable"][0])
        with self.assertRaises(ValueError):
            self.updates.request("98.0.0")
        self.feed["stable"] = signed(version="0.0.1")
        self.assertIsNone(self.updates.check())
        with self.assertRaises(ValueError):
            self.updates.request("0.0.1")
        # An edge manifest served on the stable feed is not accepted there.
        self.feed["stable"] = signed(version="99.0.0-edge.1", channel="edge")
        self.assertIsNone(self.updates.check())
        self.assertIn("another channel", self.updates.error)

    def test_a_feed_that_goes_backwards_is_refused(self):
        # Signatures do not expire: an older signed release, still newer than
        # the running one, must not be accepted once a later one was announced.
        self.feed["stable"] = signed(version="99.2.0")
        self.assertEqual(self.updates.check()["version"], "99.2.0")
        self.feed["stable"] = signed(version="99.1.0")
        self.assertIsNone(self.updates.check())
        self.assertIn("older release", self.updates.error)
        with self.assertRaises(ValueError):
            self.updates.request("99.1.0")
        # It is remembered across restarts, and a later release is fine.
        again = selfupdate.Updates(
            self.path, fetch=lambda channel: self.feed[channel], keys=(PUBLIC,)
        )
        self.assertIsNone(again.check())
        self.feed["stable"] = signed(version="99.3.0")
        self.assertEqual(again.check()["version"], "99.3.0")

    def test_channel_choice_is_remembered(self):
        self.feed["edge"] = signed(version="99.0.0-edge.7", channel="edge")
        with self.assertRaises(ValueError):
            self.updates.choose("nightly")
        self.updates.choose("edge")
        self.assertEqual(self.updates.check()["version"], "99.0.0-edge.7")
        again = selfupdate.Updates(self.path, keys=(PUBLIC,))
        self.assertEqual(again.channel, "edge")
        seen = again.describe(dict(update=True), False)
        self.assertEqual((seen["channel"], seen["enabled"], seen["available"]), ("edge", True, None))

    def test_unreachable_feed_is_reported(self):
        def broken(channel):
            raise OSError("down")

        self.updates.fetch = broken
        self.assertIsNone(self.updates.check())
        self.assertIn("could not be reached", self.updates.error)

    def test_feed_is_read_under_names_that_carry_the_version(self):
        import io
        from urllib.error import HTTPError

        asked = []

        class Opener:
            def __init__(self, files):
                self.files = files

            def open(self, request, timeout):
                name = request.full_url.rsplit("/", 1)[1]
                asked.append(name)
                if name not in self.files:
                    raise HTTPError(request.full_url, 404, "Not Found", {}, None)
                return io.BytesIO(self.files[name])

        feeds = dict(stable="https://example.org/feed/")
        new = {
            "release.txt": b"99.0.0\n",
            "release-99.0.0.json": b"new",
            "release-99.0.0.json.sig": b"sig",
            "release.json": b"stale",
            "release.json.sig": b"other",
        }
        with patch.object(selfupdate, "build_opener", return_value=Opener(new)):
            self.assertEqual(selfupdate.fetch(feeds=feeds), (b"new", b"sig"))
        self.assertNotIn("release.json", asked)
        # A release from before the names carried a version is still read.
        old = {"release.json": b"old", "release.json.sig": b"sig"}
        with patch.object(selfupdate, "build_opener", return_value=Opener(old)):
            self.assertEqual(selfupdate.fetch(feeds=feeds), (b"old", b"sig"))
        # The pointer can only name a version, never another path.
        for bad in (b"../other", b"1.0.0/../../x", b"\xff"):
            files = dict(new, **{"release.txt": bad})
            with patch.object(selfupdate, "build_opener", return_value=Opener(files)):
                with self.assertRaisesRegex(ValueError, "malformed"):
                    selfupdate.fetch(feeds=feeds)


class ManagerSpec(unittest.TestCase):
    SERVER = {"Config": {"Env": ["PROJECT_GID=3000"]}, "Mounts": []}
    ME = {"Config": {"Labels": {WORKDIR: "/home/host/Allmachine"}}}
    HOST = dict(
        SELF_UPDATE="1",
        SELF_DEPLOY_DOCKER="/usr/bin/docker",
        SELF_DEPLOY_PLUGINS="/usr/libexec/docker/cli-plugins",
    )

    def spec(self, manifest="e30=", signature="AAAA", **host):
        return updating(
            "sample", "sha256:image", self.SERVER, self.ME, manifest, signature,
            {**self.HOST, **host}, "bus",
        )  # fmt: skip

    def test_off_until_the_host_opts_in(self):
        with self.assertRaisesRegex(ValueError, "SELF_UPDATE"):
            self.spec(SELF_UPDATE="")
        with self.assertRaisesRegex(ValueError, "SELF_UPDATE"):
            self.spec(SELF_UPDATE="yes")

    def test_passes_the_signed_release_through_and_nothing_else(self):
        spec = self.spec()
        self.assertIn("UPDATE_MANIFEST=e30=", spec["Env"])
        self.assertEqual(spec["Labels"][DEPLOY], "update")
        targets = [m["Target"] for m in spec["HostConfig"]["Mounts"]]
        self.assertNotIn("/storage/nas", targets)
        self.assertIn("/var/run/docker.sock", targets)
        for bad in ("e30= --privileged", "", "a" * 6000, None, "é"):
            with self.assertRaises(ValueError):
                self.spec(manifest=bad)
        with self.assertRaises(ValueError):
            self.spec(signature="A" * 200)


class Installing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.work = base / "release"
        self.work.mkdir()
        (self.work / "compose.yaml").write_text("old\n")
        (self.work / ".env").write_text("PUBLIC_URL=https://x.example\n")
        (self.work / "RELEASE").write_text("old\n")
        self.calls = []
        self.breaks = set()

        def run(*command, **options):
            line = " ".join(command)
            self.calls.append(line)
            if command[:2] == ("docker", "cp") and "jobs-backup" in line:
                Path(command[-1]).write_bytes(b"database")
            if command[:2] == ("docker", "cp") and "compose.yaml" in line:
                Path(command[-1]).write_text("new\n")
            for marker in list(self.breaks):
                if marker in line:
                    self.breaks.discard(marker)
                    raise RuntimeError("docker failed")
            return b"holder\n" if command[:2] == ("docker", "create") else b""

        body, signature = signed()
        for patcher in (
            patch.object(self_deploy, "run", run),
            patch.object(self_deploy, "STATUS", base / "deploy.json"),
            patch.object(self_deploy, "state", dict(state="running", step="", log=[])),
            patch.object(selfupdate, "UPDATE_KEYS", (PUBLIC,)),
            patch.dict(
                os.environ,
                dict(
                    DEPLOY_WORKDIR=str(self.work),
                    UPDATE_MANIFEST=base64.b64encode(body).decode(),
                    UPDATE_SIGNATURE=base64.b64encode(signature).decode(),
                ),
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.status = lambda: json.loads((base / "deploy.json").read_text())

    def test_installs_the_signed_image_by_digest(self):
        self_deploy.update()
        self.assertEqual(self.status()["state"], "succeeded")
        self.assertEqual((self.work / "compose.yaml").read_text(), "new\n")
        self.assertEqual((self.work / "RELEASE").read_text(), "v99.0.0 " + IMAGE + "\n")
        backup = self.work / self.status()["backup"]
        self.assertEqual((backup / "compose.yaml").read_text(), "old\n")
        self.assertEqual((backup / "jobs.sqlite").read_bytes(), b"database")
        wanted = [c for c in self.calls if c.split()[1] in ("pull", "tag", "compose")]
        self.assertEqual(
            wanted,
            [
                "docker tag allmachine:local allmachine:before-update-99.0.0",
                "docker pull -q " + IMAGE,
                "docker tag " + IMAGE + " allmachine:local",
                "docker compose up -d --no-build --wait",
            ],
        )

    def test_updates_are_kept_in_the_history(self):
        from allmachine import deploys

        self_deploy.update()
        (entry,) = deploys.describe(self.work.parent)
        self.assertEqual((entry["state"], entry["version"]), ("succeeded", "99.0.0"))
        self.assertTrue(entry["change"])

    def test_failed_update_is_rolled_back(self):
        self.breaks.add("compose up")
        with self.assertRaises(SystemExit):
            self_deploy.update()
        self.assertEqual(self.status()["state"], "rolled back")
        self.assertEqual((self.work / "compose.yaml").read_text(), "old\n")
        self.assertEqual((self.work / "RELEASE").read_text(), "old\n")
        self.assertIn(
            "docker tag allmachine:before-update-99.0.0 allmachine:local", self.calls
        )

    def test_refuses_forged_and_older_releases(self):
        body, _ = signed()
        with patch.dict(os.environ, dict(UPDATE_SIGNATURE=base64.b64encode(bytes(64)).decode())):
            with self.assertRaises(ValueError):
                self_deploy.update()
        old, signature = signed(version="0.0.1")
        with patch.dict(
            os.environ,
            dict(
                UPDATE_MANIFEST=base64.b64encode(old).decode(),
                UPDATE_SIGNATURE=base64.b64encode(signature).decode(),
            ),
        ):
            with self.assertRaises(SystemExit):
                self_deploy.update()
        self.assertEqual(self.calls, [])
        self.assertEqual((self.work / "compose.yaml").read_text(), "old\n")
