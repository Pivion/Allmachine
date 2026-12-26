"""The security review a stable release needs, and the workflow that asks for it."""

import contextlib
import importlib.util
import io
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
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

    def test_source_pushes_do_not_start_publication_or_checks(self):
        workflows = ROOT / ".github/workflows"
        checks = (workflows / "ci.yml").read_text().split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertNotIn("push:", checks)
        self.assertIn("pull_request:", checks)
        self.assertIn("workflow_call:", checks)
        text = (workflows / "release.yml").read_text()
        trigger = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(trigger.strip(), "push:\n    branches: [stable, edge-release]")
        self.assertIn("if: github.ref_name == 'edge-release'", text)
        self.assertIn('ready --since "$tag" ${EDGE:+--edge "$EDGE"}', text)
        self.assertIn('if [ "$GITHUB_REF_NAME" = edge-release ]; then', text)

    def test_existing_edge_installations_keep_their_feed_and_image_tag(self):
        from allmachine import release

        text = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertEqual(release.UPDATE_FEEDS["edge"], "https://github.com/Pivion/Allmachine/releases/download/edge/")
        self.assertIn('echo "tag=edge" >> "$GITHUB_OUTPUT"', text)
        self.assertIn('gh release create edge ', text)
        self.assertIn('if [ "$TAG" = edge ]; then', text)
        self.assertIn('if [ "$CHANNEL_TAG" = edge ]; then moving=edge; fi', text)

    def test_stable_takes_only_an_approved_candidate(self):
        steps = (ROOT / ".github/workflows/release.yml").read_text()
        gate = steps[steps.index("- name: Check that this commit is an approved") : steps.index("- name: Refuse to publish")]
        self.assertIn("if: github.ref_name == 'stable'", gate)
        for needed in ("check_docs.py --release\n", "check_security.py --release\n", 'candidate --commit "$GITHUB_SHA"', 'commits/$tag" --jq .sha)" = "$GITHUB_SHA"'):
            self.assertIn(needed, gate)
        self.assertNotIn("||", gate)
        self.assertLess(steps.index("release.py ready"), steps.index("docker/login-action"))
        self.assertIn("  build:\n    needs: checks\n", steps)
        self.assertIn('title="Release candidate $VERSION"', steps)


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
                self.assertRegex(used, r"@[0-9a-f]{40}$|^\./\.github/workflows/ci\.yml$")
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


def release_tool():
    spec = importlib.util.spec_from_file_location("release_tool", ROOT / "deploy/release/release.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


class Versions(unittest.TestCase):
    """What gets a version, and what may become stable."""

    def setUp(self):
        self.tool = release_tool()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "allmachine").mkdir()

    def prepare(self, server, changes, news, client="0.31.0", client_news=(), **kinds):
        old = (("0.52.0", ("Old.",)),)
        sources = dict(
            release=("SERVER_VERSION", server, "SERVER_NEXT", news, "SERVER_CHANGES", (*changes, *old)),
            updates=("VERSION", client, "NEXT", client_news, "CHANGES", ((client, ("Old.",)),)),
        )
        for name, pairs in sources.items():
            text = '"""Text."""\n\n' + "".join(f"{key} = {value!r}\n# Kept.\n" for key, value in zip(pairs[::2], pairs[1::2], strict=True))
            # One entry on each line, as in the real files.
            text = text.replace("(('", "(\n    ('", 1).replace(",)), ('", ",)),\n    ('").replace(",)),)", ",)),\n)")
            (self.root / f"allmachine/{name}.py").write_text(text)
        kinds = SimpleNamespace(since="v0.52.0", server=kinds.get("s"), client=kinds.get("c"))
        with (
            patch.multiple(self.tool.release, SERVER_VERSION=server, SERVER_NEXT=news, SERVER_CHANGES=(*changes, *old)),
            patch.multiple(self.tool.updates, VERSION=client, NEXT=client_news),
            patch.object(self.tool, "versions_at", return_value=["0.52.0", "0.31.0"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.tool.prepare(kinds, self.root)
        found = []
        for name in sources:
            values = {}
            text = (self.root / f"allmachine/{name}.py").read_text()
            self.assertEqual(text.count("# Kept.\n"), 3)
            exec(text, values)
            found.append(values)
        return found

    def test_the_first_edge_build_after_a_stable_release_gets_the_next_version(self):
        server, client = self.prepare("0.52.0", (), ('A "new" thing.', "Größer."), s="feature")
        self.assertEqual((server["SERVER_VERSION"], server["SERVER_NEXT"]), ("0.53.0", ()))
        self.assertEqual(server["SERVER_CHANGES"], (("0.53.0", ('A "new" thing.', "Größer.")), ("0.52.0", ("Old.",))))
        self.assertEqual((client["VERSION"], len(client["CHANGES"])), ("0.31.0", 1))

    def test_each_edge_release_groups_changes_without_rewriting_past_releases(self):
        going = (("0.52.1", ("Fixed.",)),)
        server, client = self.prepare(
            "0.52.1", going, ("One fix.", "Another fix."), "0.31.1", ("Also.", "And this."), s="fix", c="fix"
        )
        self.assertEqual((server["SERVER_VERSION"], server["SERVER_NEXT"]), ("0.52.2", ()))
        self.assertEqual(server["SERVER_CHANGES"], (
            ("0.52.2", ("One fix.", "Another fix.")), *going, ("0.52.0", ("Old.",))
        ))
        self.assertEqual((client["VERSION"], client["NEXT"]), ("0.31.2", ()))
        self.assertEqual(client["CHANGES"][0], ("0.31.2", ("Also.", "And this.")))
        server, client = self.prepare("0.52.1", going, ("New.",), s="feature")
        self.assertEqual([number for number, _ in server["SERVER_CHANGES"]], ["0.53.0", "0.52.1", "0.52.0"])
        self.assertEqual(client["VERSION"], "0.31.0")
        server, _ = self.prepare("0.53.0", (("0.53.0", ("New.",)),), ("Fixed.",), s="fix")
        self.assertEqual(server["SERVER_VERSION"], "0.53.1")

    def test_edge_rejects_reuse_and_rollback_but_can_retry_the_same_run(self):
        check = self.tool.check_edge_version
        commit = "a" * 40
        previous = f"{commit}\trefs/tags/v0.52.9-edge.19\n"
        check("0.52.10", 20, commit, previous)
        current = previous + f"{commit}\trefs/tags/v0.52.10-edge.20\n"
        check("0.52.10", 20, commit, current)
        for version, build, target in (
            ("0.52.10", 21, commit), ("0.52.10", 20, "b" * 40), ("0.52.9", 19, commit)
        ):
            with self.assertRaisesRegex(SystemExit, "Edge already has"):
                check(version, build, target, current)

    def test_nothing_is_numbered_without_saying_what_changed(self):
        for news, client_news, kinds in (((), (), dict(s="fix")), (("New.",), (), {}), (("New.",), ("New.",), dict(s="fix")), (("New.",), (), dict(s="fix", c="fix"))):
            with self.assertRaises(SystemExit):
                self.prepare("0.52.0", (), news, client_news=client_news, **kinds)

    def test_only_what_has_a_new_version_is_published(self):
        def why(version, news=(), client_news=(), released="0.52.0"):
            with patch.multiple(self.tool.release, SERVER_VERSION=version, SERVER_NEXT=news), patch.object(self.tool.updates, "NEXT", client_news):
                return len(self.tool.unready(released))

        self.assertEqual(why("0.52.1"), 0)
        self.assertEqual(why("0.52.0"), 1)
        self.assertEqual(why("0.9.0"), 1)
        self.assertEqual(why("0.52.1", ("New.",)), 1)
        self.assertEqual(why("0.52.1", (), ("New.",)), 1)

    def test_a_candidate_is_a_published_edge_build_of_exactly_this_commit(self):
        good = dict(tag_name="v0.53.0-edge.18", name="Release candidate 0.53.0-edge.18", draft=False, prerelease=True, target_commitish="a" * 40)
        with patch.object(self.tool.release, "SERVER_VERSION", "0.53.0"):
            self.assertEqual(self.tool.candidates([good], "a" * 40), ["v0.53.0-edge.18"])
            self.assertEqual(self.tool.candidates([good], "b" * 40), [])
            for other in (dict(name="Edge 0.53.0-edge.18"), dict(name="Release candidate 0.53.0-edge.17"), dict(name=None), dict(draft=True), dict(prerelease=False), dict(tag_name="edge"), dict(tag_name="v0.52.0-edge.18"), dict(target_commitish="edge")):
                self.assertEqual(self.tool.candidates([dict(good, **other)], "a" * 40), [], other)


class ReleaseNotes(unittest.TestCase):
    def test_the_release_page_lists_everything_since_the_last_stable_release(self):
        tool = release_tool()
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
        from allmachine import release, updates

        listed = release.SERVER_CHANGES[0][1]
        self.assertLess(len(listed), 20)
        # A bare string would be read as one note for each letter.
        for notes in (listed, release.SERVER_NEXT, updates.NEXT):
            self.assertIsInstance(notes, tuple)
            self.assertLessEqual(max(map(len, notes), default=0), 300)


if __name__ == "__main__":
    unittest.main()
