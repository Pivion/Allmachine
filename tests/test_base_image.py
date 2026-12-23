"""The base of the image: what may not be passed on is not in it, and stays out."""

import importlib.util
import os
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("base_check", ROOT / "deploy/base/check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class BaseImage(unittest.TestCase):
    def test_what_is_taken_out_is_in_no_layer(self):
        text = (ROOT / "deploy/base/Dockerfile").read_text()
        stages = re.findall(r"^FROM (\S+)", text, re.M)
        # The last stage starts from nothing: no layer below holds the originals.
        self.assertEqual(stages[-1], "scratch")
        self.assertRegex(stages[0], r"@sha256:[0-9a-f]{64}$")
        # The image itself starts from the result, and never from the original.
        image = (ROOT / "Dockerfile").read_text()
        self.assertRegex(image, r"(?m)^FROM ghcr\.io/pivion/allmachine@sha256:[0-9a-f]{64} AS base$")
        self.assertNotIn("selkies-project", image)
        trim = (ROOT / "deploy/base/trim.sh").read_text()
        self.assertIn("dpkg --purge google-chrome-stable rar", trim)

    def test_settings_that_got_lost_are_told(self):
        old = dict(Config=dict(User="1000", Env=["A=1", "B=2"], Entrypoint=["/x"], Cmd=None, ExposedPorts={"8080/tcp": {}}))
        same = dict(Config=dict(old["Config"], Env=["B=2", "A=1"], Cmd=[]))
        self.assertEqual(check.differences(old, same), [])
        lost = check.differences(old, dict(Config=dict(User="", Env=["A=1"], Entrypoint=["/x"])))
        self.assertEqual([line.split(":")[0] for line in lost], ["User", "ExposedPorts", "Env"])

    def test_every_file_is_listed_with_its_rights(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a").write_text("four")
            (Path(tmp) / "a").chmod(0o4755)
            (Path(tmp) / "b").symlink_to("a")
            listed = list(check.files(tmp))
        owner = f"{os.getuid()}:{os.getgid()}"
        self.assertTrue(listed[0].startswith(f"{tmp}/a 104755 {owner} 4"), listed)
        self.assertRegex(listed[1], rf"^{tmp}/b 12\d{{4}} {owner} 0 a$")


if __name__ == "__main__":
    unittest.main()
