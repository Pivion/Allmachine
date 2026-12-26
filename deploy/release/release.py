#!/usr/bin/env python3
"""Publish a server release: make the signing key once, then sign each manifest.

    release.py prepare --since TAG --server feature|fix [--client feature|fix]
    release.py ready --since TAG [--edge BUILD]
    release.py candidate --commit SHA < RELEASES
    release.py keygen PRIVATE_KEY_FILE
    release.py manifest --image NAME@sha256:DIGEST --out FOLDER [--edge BUILD] [--since TAG]
    release.py notes --since TAG
    release.py verify FOLDER

The private key never belongs in the repository. `manifest` reads it from the
file named by --key, or from the ALLMACHINE_RELEASE_KEY environment variable
(hex), which is how a publishing workflow passes a secret.
"""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: E402
    Ed25519PrivateKey,
)

from allmachine import release, selfupdate, updates  # noqa: E402

RAW = dict(
    encoding=serialization.Encoding.Raw,
    format=serialization.PublicFormat.Raw,
)


def public_hex(key):
    return key.public_key().public_bytes(**RAW).hex()


def load_key(path):
    text = Path(path).read_text() if path else os.environ.get("ALLMACHINE_RELEASE_KEY", "")
    if not text.strip():
        raise SystemExit("Name the private key with --key or ALLMACHINE_RELEASE_KEY.")
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(text.strip()))


def keygen(args):
    path = Path(args.file)
    if path.exists():
        raise SystemExit(str(path) + " already exists. Keys are never overwritten.")
    key = Ed25519PrivateKey.generate()
    secret = key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(secret.hex() + "\n")
    print("Private key written to", path, "- keep it out of the repository.")
    print("Add this public key to UPDATE_KEYS in allmachine/release.py:")
    print(public_hex(key))


def bump(version, kind):
    major, minor, patch = map(int, version.split("."))
    return f"{major}.{minor + 1}.0" if kind == "feature" else f"{major}.{minor}.{patch + 1}"


def rewrite(text, name, changes, version, notes):
    """Move all pending notes into one new entry, keeping past releases intact."""
    lines = text.splitlines(keepends=True)
    nodes = {
        node.targets[0].id: node.value
        for node in ast.parse(text).body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    waiting = "NEXT" if name == "VERSION" else "SERVER_NEXT"
    listed = "".join(" " * 12 + json.dumps(note, ensure_ascii=False) + ",\n" for note in notes)
    entry = f'    (\n        "{version}",\n        (\n{listed}        ),\n    ),\n'
    first = nodes[changes].elts[0]
    # From the end of the file to its start, so that line numbers stay right.
    lines.insert(first.lineno - 1, entry)
    for constant, value in ((waiting, "()"), (name, f'"{version}"')):
        node = nodes[constant]
        lines[node.lineno - 1 : node.end_lineno] = [f"{constant} = {value}\n"]
    return "".join(lines)


def prepare(args, root=ROOT):
    """Give what is waiting in SERVER_NEXT and NEXT a version, for an edge build."""
    released = versions_at(args.since)[0]
    if not release.SERVER_NEXT:
        raise SystemExit("SERVER_NEXT is empty. Say there what changed, also for a new client.")
    for what, notes, kind in (("client", updates.NEXT, args.client), ("server", release.SERVER_NEXT, args.server)):
        if bool(notes) != bool(kind):
            raise SystemExit(f"Name --{what} feature or fix exactly when its notes say what changed.")
    if numbers(release.SERVER_VERSION) < numbers(released):
        raise SystemExit("This checkout is older than the last stable release.")
    # Each explicit edge release starts from the previous release, even when
    # several edge versions have been published since the last stable one.
    version = bump(release.SERVER_VERSION, args.server)
    notes = release.SERVER_NEXT
    path = root / "allmachine/release.py"
    path.write_text(rewrite(path.read_text(), "SERVER_VERSION", "SERVER_CHANGES", version, notes))
    print("Server", version)
    if len(notes) >= 20:
        print("Shorten its notes to fewer than 20: a manifest holds no more.")
    if updates.NEXT:
        # A client compares versions and nothing else, so each change needs one.
        version = bump(updates.VERSION, args.client)
        path = root / "allmachine/updates.py"
        path.write_text(rewrite(path.read_text(), "VERSION", "CHANGES", version, updates.NEXT))
        print("Client", version)


def unready(released):
    """Why this code cannot be published on edge or stable, or an empty list."""
    problems = []
    if release.SERVER_NEXT or updates.NEXT:
        problems.append("There are changes without a version.")
    if numbers(release.SERVER_VERSION) <= numbers(released):
        problems.append(f"Version {release.SERVER_VERSION} is published on stable already.")
    return problems


def check_edge_version(version, build, commit, refs):
    """An edge release needs a fresh version. A retry can finish its own tag."""
    retry = f"refs/tags/v{version}-edge.{build}"
    for line in refs.splitlines():
        target, ref = line.split()
        match = re.fullmatch(r"refs/tags/v(\d+\.\d+\.\d+)-edge\.\d+", ref)
        if not match or (ref == retry and target == commit):
            continue
        if numbers(match[1]) >= numbers(version):
            raise SystemExit(f"Edge already has {ref.removeprefix('refs/tags/')}. Prepare a newer version.")


def ready(args):
    if problems := unready(versions_at(args.since)[0]):
        raise SystemExit(" ".join(problems) + " Run release.py prepare: see deploy/release/README.md.")
    if args.edge is not None:
        # The checkout in CI is shallow. Use the permanent tags, since the
        # moving edge feed may still point at an earlier release after a failure.
        refs = subprocess.check_output(
            ["git", "ls-remote", "--refs", "origin", "refs/tags/v*-edge.*"], cwd=ROOT, text=True
        )
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        check_edge_version(release.SERVER_VERSION, args.edge, commit, refs)
    print("Ready:", release.SERVER_VERSION)


CANDIDATE = "Release candidate "


def candidates(releases, commit):
    """The tags of the published release candidates of this version made from a commit."""
    tag = re.compile(rf"v{re.escape(release.SERVER_VERSION)}-edge\.\d+", re.A)
    return [
        item["tag_name"]
        for item in releases
        if item["target_commitish"] == commit
        and item["prerelease"]
        and not item["draft"]
        and tag.fullmatch(item["tag_name"])
        and item["name"] == CANDIDATE + item["tag_name"][1:]
    ]


def candidate(args):
    # One release on each line, the way the workflow asks GitHub for them.
    found = candidates([json.loads(line) for line in sys.stdin if line.strip()], args.commit)
    if not found:
        raise SystemExit(
            f"No release candidate of {release.SERVER_VERSION} was published from this commit. "
            "Only an approved one can become stable: see deploy/release/README.md."
        )
    print(found[0])


def numbers(version):
    return tuple(int(part) for part in version.split("."))


def versions_at(tag):
    """The server and client version a published tag was made from."""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise SystemExit("Name the tag of a stable release, such as v0.14.0.")
    found = []
    for path, name in (("allmachine/release.py", "SERVER_VERSION"), ("allmachine/updates.py", "VERSION")):
        text = subprocess.run(
            ["git", "show", f"{tag}:{path}"], check=True, capture_output=True, text=True,
            cwd=ROOT,
        ).stdout  # fmt: skip
        found.append(re.search(rf'^{name} = "([\d.]+)"$', text, re.M)[1])
    return found


def later(changes, version):
    return [entry for entry in changes if numbers(entry[0]) > numbers(version)]


def unmentioned(text):
    """@name as code: otherwise GitHub notifies whoever has that name there,
    and lists them on the release as a contributor."""
    # What stands between code marks already is code, and is left alone.
    parts = re.split(r"((?<!`)(`+)(?!`).+?(?<!`)\2(?!`))", text)
    return "".join(
        part if place % 3 else re.sub(r"(?<!\w)@[A-Za-z0-9][\w/-]*", r"`\g<0>`", part)
        for place, part in enumerate(parts)
        if place % 3 != 2  # the marks alone, which the pattern has to remember
    )


def change_log(server, client):
    """Markdown for the release page: everything since these two versions."""
    parts = []
    for title, changes, since in (
        ("Server", release.SERVER_CHANGES, server),
        ("Client", updates.CHANGES, client),
    ):
        entries = later(changes, since)
        if entries:
            parts.append(f"## {title}: changes since {since}")
        for version, notes in entries:
            lines = ("- " + unmentioned(note) for note in notes)
            parts.append("\n".join([f"### {title} {version}", "", *lines]))
    return "\n\n".join(parts)


def notes(args):
    print(change_log(*versions_at(args.since)))


def manifest(args):
    key = load_key(args.key)
    version = release.SERVER_VERSION
    if args.edge is not None:
        version += "-edge." + str(args.edge)
    listed = list(release.SERVER_CHANGES[0][1])
    if args.since:
        since = versions_at(args.since)[0]
        if len(later(release.SERVER_CHANGES, since)) > 1:
            # A manifest holds few notes, so that every installation can read it.
            listed.append(
                f"Everything that changed since {since}: https://github.com/Pivion/Allmachine/releases/tag/v{version}"
            )
    data = dict(
        version=version,
        channel=selfupdate.channel_of(version),
        image=args.image,
        notes=listed,
    )
    body = json.dumps(data, indent=1, ensure_ascii=False).encode()
    signature = key.sign(body)
    # Refuse to publish anything an installation would reject.
    selfupdate.verify(body, signature, keys=(public_hex(key),))
    if public_hex(key) not in release.UPDATE_KEYS:
        print(
            "Warning: this key is not in UPDATE_KEYS, so installations will not accept it.",
            file=sys.stderr,
        )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    # Under names that carry the version, which release.txt points to, so a
    # feed never serves one release's manifest beside another's signature.
    # The plain names stay for installations from before 0.15.0.
    for name in ("release.json", "release-" + version + ".json"):
        (out / name).write_bytes(body)
        (out / (name + ".sig")).write_bytes(signature)
    (out / "release.txt").write_text(version + "\n")
    print("Signed", version, "for", args.image)


def verify(args):
    folder = Path(args.folder)
    found = selfupdate.verify(
        (folder / "release.json").read_bytes(), (folder / "release.json.sig").read_bytes()
    )
    print("Genuine:", found["version"], found["channel"], found["image"])


def main():
    top = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = top.add_subparsers(dest="action", required=True)
    number = sub.add_parser("prepare", help="Give the unreleased changes a version")
    number.add_argument("--since", required=True, help="Tag of the last stable release")
    number.add_argument("--server", choices=("feature", "fix"))
    number.add_argument("--client", choices=("feature", "fix"))
    able = sub.add_parser("ready", help="Fail unless this code has a version to publish")
    able.add_argument("--since", required=True, help="Tag of the last stable release")
    able.add_argument("--edge", type=int, help="Check this edge run against published edge tags")
    passed = sub.add_parser("candidate", help="Fail unless a release candidate was made from a commit")
    passed.add_argument("--commit", required=True)
    make = sub.add_parser("keygen", help="Create the signing key pair, once")
    make.add_argument("file")
    sign = sub.add_parser("manifest", help="Write and sign release.json")
    sign.add_argument("--image", required=True)
    sign.add_argument("--out", required=True)
    sign.add_argument("--key")
    sign.add_argument("--edge", type=int, help="Build number of an edge build")
    sign.add_argument("--since", help="Tag of the last stable release, to link to all changes since")
    text = sub.add_parser("notes", help="Print the change log for the release page")
    text.add_argument("--since", required=True, help="Tag of the last stable release")
    check = sub.add_parser("verify", help="Check a manifest the way an installation does")
    check.add_argument("folder")
    args = top.parse_args()
    dict(prepare=prepare, ready=ready, candidate=candidate, keygen=keygen, manifest=manifest, notes=notes, verify=verify)[args.action](args)


if __name__ == "__main__":
    main()
