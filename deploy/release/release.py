#!/usr/bin/env python3
"""Publish a server release: make the signing key once, then sign each manifest.

    release.py keygen PRIVATE_KEY_FILE
    release.py manifest --image NAME@sha256:DIGEST --out FOLDER [--edge BUILD] [--since TAG]
    release.py notes --since TAG
    release.py verify FOLDER

The private key never belongs in the repository. `manifest` reads it from the
file named by --key, or from the ALLMACHINE_RELEASE_KEY environment variable
(hex), which is how a publishing workflow passes a secret.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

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


def versions_at(tag):
    """The server and client version a published tag was made from."""
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise SystemExit("Name the tag of a stable release, such as v0.14.0.")
    found = []
    for path, name in (("allmachine/release.py", "SERVER_VERSION"), ("allmachine/updates.py", "VERSION")):
        text = subprocess.run(
            ["git", "show", f"{tag}:{path}"], check=True, capture_output=True, text=True,
            cwd=Path(__file__).resolve().parents[2],
        ).stdout  # fmt: skip
        found.append(re.search(rf'^{name} = "([\d.]+)"$', text, re.M)[1])
    return found


def later(changes, version):
    def number(text):
        return tuple(int(part) for part in text.split("."))

    return [entry for entry in changes if number(entry[0]) > number(version)]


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
    dict(keygen=keygen, manifest=manifest, notes=notes, verify=verify)[args.action](args)


if __name__ == "__main__":
    main()
