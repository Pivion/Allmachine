#!/usr/bin/env python3
"""Whether the code being released had a security review.

    check_security.py              what changed since the last recorded review
    check_security.py --release    fail unless the review covers exactly this
                                   code. This makes an edge build a release
                                   candidate, and stable takes no other.
    check_security.py --approve    record a review, after actually doing it

What a review consists of is in deploy/release/README.md. The record,
deploy/release/security.json, holds the versions and a checksum of every file
that ends up in a release or publishes one. Changing any of them after the
review makes the record stale, and the next review starts from that list.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RECORD = "deploy/release/security.json"
# The guides for people have a review of their own, and tests are not shipped.
# What agents are told to do (AGENTS.md, SKILL.md) is shipped and counts.
PARTS = (
    "allmachine", "deploy", ".github/workflows", ".dockerignore", "AGENTS.md", "Dockerfile",
    "compose.yaml", "requirements.txt", "requirements.lock",
)  # fmt: skip


def fingerprints(root=ROOT):
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *PARTS],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.split("\0")  # fmt: skip
    return {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in sorted(set(filter(None, listed)))
        if name != RECORD and Path(name).name != "README.md" and (root / name).is_file()
    }


def versions():
    sys.path.insert(0, str(ROOT))
    from allmachine import release, updates

    return dict(server=release.SERVER_VERSION, client=updates.VERSION)


def stale(root=ROOT, now=None):
    """Why the recorded review does not cover this code, or an empty list."""
    try:
        record = json.loads((root / RECORD).read_text())
        old = dict(record["files"])
    except (OSError, ValueError, KeyError, TypeError):
        return [f"{RECORD} is missing or unreadable: no security review is recorded."]
    problems = [
        f"The last security review was for {name} {record.get(name)}, not {version}."
        for name, version in (now or versions()).items()
        if record.get(name) != version
    ]
    current = fingerprints(root)
    for path in sorted({*current, *old}):
        if current.get(path) != old.get(path):
            what = "is new" if path not in old else "is gone" if path not in current else "changed"
            problems.append(f"{path} {what} since the last security review.")
    return problems


def approve(root=ROOT, now=None):
    record = dict(now or versions(), files=fingerprints(root))
    (root / RECORD).write_text(json.dumps(record, indent=1) + "\n")


def main():
    top = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    top.add_argument("--release", action="store_true", help="Fail unless a review covers this code")
    top.add_argument("--approve", action="store_true", help="Record a review you just did")
    args = top.parse_args()
    if args.approve:
        approve()
        print("Recorded the security review for", versions())
        return 0
    problems = stale()
    for line in problems:
        print(line, file=sys.stderr if args.release else sys.stdout)
    if not problems:
        print("The security review covers this code.")
    elif args.release:
        print("Review it as deploy/release/README.md describes, then run --approve.", file=sys.stderr)
    return int(bool(problems) and args.release)


if __name__ == "__main__":
    raise SystemExit(main())
