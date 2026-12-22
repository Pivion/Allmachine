#!/usr/bin/env python3
"""Publish a server release: make the signing key once, then sign each manifest.

    release.py keygen PRIVATE_KEY_FILE
    release.py manifest --image NAME@sha256:DIGEST --out FOLDER [--edge BUILD]
    release.py verify FOLDER

The private key never belongs in the repository. `manifest` reads it from the
file named by --key, or from the ALLMACHINE_RELEASE_KEY environment variable
(hex), which is how a publishing workflow passes a secret.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: E402
    Ed25519PrivateKey,
)

from allmachine import release, selfupdate  # noqa: E402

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


def manifest(args):
    key = load_key(args.key)
    version = release.SERVER_VERSION
    if args.edge is not None:
        version += "-edge." + str(args.edge)
    data = dict(
        version=version,
        channel=selfupdate.channel_of(version),
        image=args.image,
        notes=list(release.SERVER_CHANGES[0][1]),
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
    check = sub.add_parser("verify", help="Check a manifest the way an installation does")
    check.add_argument("folder")
    args = top.parse_args()
    dict(keygen=keygen, manifest=manifest, verify=verify)[args.action](args)


if __name__ == "__main__":
    main()
