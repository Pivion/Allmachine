"""The security review a stable release needs, and the workflow that asks for it."""

import importlib.util
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_security", ROOT / "deploy/release/check_security.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)
NOW = dict(server="1.2.3", client="0.9.0")


class SecurityReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("allmachine/server.py", "deploy/release/x.py", "deploy/README.md", "tests/test_a.py", "Dockerfile", "AGENTS.md", ".dockerignore", "deploy/container/SKILL.md"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("one\n")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def test_a_review_covers_exactly_the_code_it_was_made_for(self):
        self.assertIn("no security review", review.stale(self.root, NOW)[0])
        review.approve(self.root, NOW)
        self.assertEqual(review.stale(self.root, NOW), [])
        # Guides and tests have their own checks.
        # What agents are told is shipped, and so is what decides what gets in.
        for name in ("AGENTS.md", ".dockerignore", "deploy/container/SKILL.md"):
            self.assertIn(name, review.fingerprints(self.root))
        for name in ("deploy/README.md", "tests/test_a.py"):
            (self.root / name).write_text("two\n")
        self.assertEqual(review.stale(self.root, NOW), [])
        self.assertIn("server 1.2.3, not 1.2.4", review.stale(self.root, dict(NOW, server="1.2.4"))[0])
        (self.root / "allmachine/server.py").write_text("two\n")
        (self.root / "allmachine/new.py").write_text("one\n")
        (self.root / "Dockerfile").unlink()
        self.assertEqual(
            review.stale(self.root, NOW),
            [
                "Dockerfile is gone since the last security review.",
                "allmachine/new.py is new since the last security review.",
                "allmachine/server.py changed since the last security review.",
            ],
        )

    def test_an_unreadable_record_is_no_review(self):
        for text in ("", "[]", "{}", '{"files": 3}'):
            (self.root / review.RECORD).write_text(text)
            self.assertIn("no security review", review.stale(self.root, NOW)[0])

    def test_stable_asks_for_it_before_anything_is_published(self):
        steps = (ROOT / ".github/workflows/release.yml").read_text()
        check = steps.index("check_security.py --release")
        self.assertLess(check, steps.index("docker/login-action"))
        self.assertIn("if: github.ref_name == 'stable'", steps[check - 200 : check])


class Dependencies(unittest.TestCase):
    def test_what_ships_and_signs_is_pinned_by_checksum(self):
        pins = {line for line in (ROOT / "requirements.txt").read_text().split() if line}
        lock = (ROOT / "requirements.lock").read_text()
        entries = re.split(r"\n(?=[a-z0-9])", lock)[1:]
        self.assertLessEqual(pins, {entry.split()[0] for entry in entries})
        for entry in entries:
            self.assertRegex(entry, r"^[a-z0-9._-]+==\S+ .*\\\n(\s+--hash=sha256:[0-9a-f]{64}( \\)?\n?)+$")
        steps = (ROOT / ".github/workflows/release.yml").read_text()
        for text in (steps, (ROOT / "Dockerfile").read_text()):
            self.assertIn("--require-hashes", text)
            self.assertNotIn("-r requirements.txt", text)
        for file in (ROOT / ".github/workflows").glob("*.yml"):
            for used in re.findall(r"uses: (\S+)", file.read_text()):
                self.assertRegex(used, r"@[0-9a-f]{40}$")
            # A colon and a space make YAML read a plain line as something else.
            for command in re.findall(r"^\s+(?:- )?run: (?!\|)(.+)$", file.read_text(), re.M):
                self.assertNotRegex(command, r": |:$", file.name)
        # The signing key is only where nothing is built.
        build, publish = steps.split("\n  publish:\n")
        self.assertNotIn("secrets.ALLMACHINE_RELEASE_KEY", build)
        self.assertNotIn("docker build", publish)
        # What the build says is handed over as values, never as text of a command.
        for command in re.findall(r"^\s+run: (?:\|\n(?:\s{10}.*\n)+|.+)", publish, re.M):
            self.assertNotIn("${{", command)


class ReleaseNotes(unittest.TestCase):
    def test_the_release_page_lists_everything_since_the_last_stable_release(self):
        spec = importlib.util.spec_from_file_location("release_tool", ROOT / "deploy/release/release.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        server = (("1.10.0", ("Third.",)), ("1.9.0", ("Second.", "Also.")), ("1.2.0", ("First.",)))
        client = (("0.3.0", ("Old.",)),)
        with patch.object(tool.release, "SERVER_CHANGES", server), patch.object(tool.updates, "CHANGES", client):
            text = tool.change_log("1.2.0", "0.3.0")
        self.assertEqual(
            text,
            "## Server: changes since 1.2.0\n\n### Server 1.10.0\n\n- Third.\n\n### Server 1.9.0\n\n- Second.\n- Also.",
        )
        # A bare @name would notify a stranger and list them as a contributor.
        self.assertEqual(
            tool.unmentioned("@name asks (@ops-team), me@example.com and `@code` stay."),
            "`@name` asks (`@ops-team`), me@example.com and `@code` stay.",
        )
        for text, expected in (
            # Inside code it is no mention, and marks around it would end the code there.
            ("`run @name now`, says @name", "`run @name now`, says `@name`"),
            ("``a ` @name``", "``a ` @name``"),
            # A single mark is no code.
            ("the ` key, @name", "the ` key, `@name`"),
            ("see /@name or.@name", "see /`@name` or.`@name`"),
            ("typing @ offers names", "typing @ offers names"),
        ):
            self.assertEqual(tool.unmentioned(text), expected)
        everything = tool.change_log("0.0.0", "0.0.0")
        outside = re.sub(r"(`+)(?!`).+?(?<!`)\1(?!`)", "", everything)
        self.assertNotRegex(outside, r"(?<!\w)@\w")
        for bad in ("0.14.0", "edge", "v1.0.0; true", "--help"):
            with self.assertRaises(SystemExit):
                tool.versions_at(bad)

    def test_every_edge_build_keeps_a_release_and_the_feed_moves_last(self):
        steps = (ROOT / ".github/workflows/release.yml").read_text()
        kept = steps.index('gh release create "$build"')
        gone = steps.index("gh release delete ")
        self.assertLess(kept, gone)
        self.assertEqual(steps.count("gh release delete "), 1)  # only the feed
        self.assertIn("gh release delete edge ", steps[gone:])
        self.assertLess(gone, steps.index("gh release create edge "))

    def test_notes_fit_what_every_installation_accepts(self):
        from allmachine import release

        listed = release.SERVER_CHANGES[0][1]
        self.assertLess(len(listed), 20)
        self.assertLessEqual(max(map(len, listed)), 300)


if __name__ == "__main__":
    unittest.main()
