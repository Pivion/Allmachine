#!/usr/bin/env python3
"""Check the documentation before a release.

    check_docs.py              links, anchors and images in every guide
    check_docs.py --release    the same, plus proof that someone reviewed the
                               guides and their pictures for this version
    check_docs.py --approve    record that review, after actually doing it

What a program can check, it checks every time: every relative link leads to
a file, every #anchor to a heading, every picture exists, has a description
and is used. What it cannot check is whether the text and the screenshots
still describe the product. For that, a stable release needs docs/review.json
to name the version being released and the exact pictures that were looked
at. Changing a picture or the version makes the record stale, and publishing
to stable stops until someone reviews again and runs --approve.
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
RECORD = ROOT / "docs" / "review.json"
PICTURES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")
LINK = re.compile(r"(!?)\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")


def guides():
    files = [ROOT / "README.md", ROOT / "AGENTS.md"]
    for folder in ("docs", "deploy"):
        files += sorted((ROOT / folder).rglob("*.md"))
    return [path for path in files if path.is_file()]


def pictures():
    return sorted(
        path for path in (ROOT / "docs").rglob("*") if path.suffix.lower() in PICTURES
    )


def prose(text):
    """The text without fenced code, where brackets are not links."""
    return re.sub(r"^(```|~~~).*?^\1[^\n]*$", "", text, flags=re.M | re.S)


def anchors(path):
    """The #anchors a Markdown file offers, the way GitHub names its headings."""
    found, seen = set(), {}
    for line in prose(path.read_text()).splitlines():
        match = re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not match:
            continue
        title = re.sub(r"[`*_]|\[([^\]]*)\]\([^)]*\)", r"\1", match.group(1))
        slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(slug if not count else f"{slug}-{count}")
    return found


def inspect():
    """Every problem a program can find. Returns (problems, pictures in use)."""
    problems, used = [], set()
    for guide in guides():
        name = guide.relative_to(ROOT)
        for image, label, target in LINK.findall(prose(guide.read_text())):
            if re.match(r"[a-z][a-z0-9+.-]*:", target, re.I):
                continue  # A web address. Not followed: a release must not depend on the network.
            path, _, anchor = target.partition("#")
            file = (guide.parent / path).resolve() if path else guide
            if ROOT not in (file, *file.parents):
                problems.append(f"{name}: {target} leaves the repository")
                continue
            if not file.exists():
                problems.append(f"{name}: {target} does not exist")
                continue
            if image:
                used.add(file)
                if not label.strip():
                    problems.append(f"{name}: the picture {target} has no description")
                if file.stat().st_size == 0:
                    problems.append(f"{name}: the picture {target} is empty")
            if anchor and file.suffix == ".md" and anchor.lower() not in anchors(file):
                problems.append(f"{name}: {target} names a heading that is not there")
    for picture in pictures():
        if picture not in used:
            problems.append(
                f"{picture.relative_to(ROOT)}: not used by any guide. Use it or remove it."
            )
    return problems, used


def fingerprints():
    return {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in pictures()
    }


def versions():
    from allmachine import release, updates

    return dict(server=release.SERVER_VERSION, client=updates.VERSION)


def reviewed():
    """Why the recorded review does not cover this release, or an empty list."""
    try:
        record = json.loads(RECORD.read_text())
    except (OSError, ValueError):
        return ["docs/review.json is missing. Review the guides and pictures, then run --approve."]
    problems = []
    for name, version in versions().items():
        if record.get(name) != version:
            problems.append(
                f"The guides were last reviewed for {name} {record.get(name)}, not {version}."
            )
    current, old = fingerprints(), record.get("pictures", {})
    for path in sorted({*current, *old}):
        if current.get(path) != old.get(path):
            problems.append(f"{path} changed or is new since the last review.")
    if problems:
        problems.append(
            "Read every guide against the product, retake pictures that no longer match, then run --approve."
        )
    return problems


def approve():
    RECORD.write_text(json.dumps(dict(versions(), pictures=fingerprints()), indent=1) + "\n")
    print("Recorded the review for", versions())


def main():
    top = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    top.add_argument("--release", action="store_true", help="Also require a current review")
    top.add_argument("--approve", action="store_true", help="Record a review you just did")
    args = top.parse_args()
    problems, _ = inspect()
    if args.approve and not problems:
        approve()
        return 0
    if args.release:
        problems += reviewed()
    for line in problems:
        print(line, file=sys.stderr)
    if problems:
        return 1
    print("Guides checked:", len(guides()), "files,", len(pictures()), "pictures.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
