"""Published server releases: a small signed manifest that names one image by digest.

A release publishes release.json and release.json.sig. The manifest gives the
version, the image as registry/name@sha256:digest and the notes. The signature
is Ed25519 over the manifest's exact bytes, made with a key only the publisher
holds; the matching public keys ship inside every image. An installation only
installs a manifest that verifies, so neither the download location nor the
registry can substitute other code, and the digest pins the image itself.
"""

import base64
import json
import re
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .release import UPDATE_FEEDS, UPDATE_IMAGE, UPDATE_KEYS, running_version

LIMIT = 4096
# Stable releases are X.Y.Z. Edge builds are X.Y.Z-edge.N, where X.Y.Z is the
# release being worked towards and N counts builds.
VERSION = re.compile(
    r"(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})(?:-edge\.(0|[1-9][0-9]{0,8}))?"
)
CHANNELS = tuple(UPDATE_FEEDS)


def rank(version):
    """Order versions: an edge build comes before the release it leads to, and
    what was deployed from a commit, "X.Y.Z build N", after its version. No
    published release has such a number: see VERSION."""
    version, mark, own = version.partition(" build ")
    match = VERSION.fullmatch(version)
    if not match or (mark and not re.fullmatch("[1-9][0-9]{0,8}", own)):
        raise ValueError("Invalid version.")
    major, minor, patch, build = match.groups()
    return (
        int(major),
        int(minor),
        int(patch),
        0 if build is not None else 1,
        int(build or 0),
        int(own or 0),
    )


def newer(version, than=None):
    return rank(version) > rank(than or running_version())


def channel_of(version):
    return "edge" if "-edge." in version else "stable"


def verify(manifest, signature, keys=None):
    """Return the release a manifest describes. Raises ValueError unless it is genuine."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    keys = UPDATE_KEYS if keys is None else keys
    if not keys:
        raise ValueError("This build has no release signing key, so it cannot update itself.")
    if (
        not isinstance(manifest, bytes)
        or not isinstance(signature, bytes)
        or not 2 <= len(manifest) <= LIMIT
        or len(signature) != 64
    ):
        raise ValueError("The release information is malformed.")
    for key in keys:
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
                signature, manifest
            )
            break
        except (InvalidSignature, ValueError):
            continue
    else:
        raise ValueError("The release signature does not match a trusted key.")
    try:
        data = json.loads(manifest)
    except ValueError as exc:
        raise ValueError("The release information is malformed.") from exc
    notes = data.get("notes") if isinstance(data, dict) else None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("version"), str)
        or not VERSION.fullmatch(data["version"])
        or not isinstance(data.get("image"), str)
        or not re.fullmatch(re.escape(UPDATE_IMAGE) + "@sha256:[0-9a-f]{64}", data["image"])
        or not isinstance(notes, list)
        or len(notes) > 20
        or not all(isinstance(n, str) and len(n) <= 300 for n in notes)
    ):
        raise ValueError("The release information is malformed.")
    # The channel is part of what was signed: an edge build cannot be passed
    # off as a stable release, and its version has to agree.
    if data.get("channel") != channel_of(data["version"]):
        raise ValueError("The release information is malformed.")
    return dict(
        version=data["version"],
        channel=data["channel"],
        image=data["image"],
        notes=notes,
    )


class SecureRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(channel="stable", timeout=15, feeds=None):
    """Download a channel's latest manifest and its signature. Returns both as bytes."""
    feed = (feeds or UPDATE_FEEDS).get(channel)
    if not feed:
        raise ValueError("Unknown release channel.")
    if urlsplit(feed).scheme != "https":
        raise ValueError("The release feed must use HTTPS.")
    opener = build_opener(SecureRedirects)

    def get(name, limit):
        request = Request(feed + name, headers={"User-Agent": "Allmachine"})
        with opener.open(request, timeout=timeout) as reply:
            body = reply.read(limit + 1)
        if len(body) > limit:
            raise ValueError("The release information is malformed.")
        return body

    # release.txt names the newest version, and the manifest and its
    # signature are then read under names that carry that version. A feed
    # that is halfway through publishing can therefore never serve the
    # manifest of one release beside the signature of another.
    name = "release.json"
    try:
        newest = get("release.txt", 64).decode("ascii", "replace").strip()
    except HTTPError as exc:
        if exc.code != 404:
            raise
        # A release published before the names carried a version.
    else:
        if not VERSION.fullmatch(newest):
            raise ValueError("The release information is malformed.")
        name = "release-" + newest + ".json"
    return get(name, LIMIT), get(name + ".sig", 64)


class Updates:
    """What the dashboard knows about published releases, and the chosen channel."""

    def __init__(self, path, fetch=None, keys=None):
        from .accounts import transaction

        self.path, self.fetch, self.keys = path, fetch, keys
        self.transaction = transaction
        self.lock = threading.Lock()
        self.found = None
        self.raw = None
        self.checked = 0
        self.error = ""
        with transaction(path) as db:
            row = db.execute(
                "SELECT value FROM preferences WHERE name='update_channel'"
            ).fetchone()
        self.channel = row[0] if row and row[0] in CHANNELS else "stable"

    def choose(self, channel):
        if channel not in CHANNELS:
            raise ValueError("Choose the stable or the edge channel.")
        with self.transaction(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES('update_channel',?)",
                (channel,),
            )
        with self.lock:
            self.channel, self.found, self.raw, self.error = channel, None, None, ""

    def seen(self, channel):
        """The newest release this channel's feed has announced here."""
        with self.transaction(self.path) as db:
            row = db.execute(
                "SELECT value FROM preferences WHERE name=?", ("update_seen_" + channel,)
            ).fetchone()
        return row[0] if row and VERSION.fullmatch(row[0]) else None

    def remember(self, channel, version):
        with self.transaction(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO preferences VALUES(?,?)",
                ("update_seen_" + channel, version),
            )

    def check(self):
        """Look for a release newer than the running one on the chosen channel."""
        channel = self.channel
        try:
            manifest, signature = (self.fetch or fetch)(channel)
            release = verify(manifest, signature, self.keys)
            if release["channel"] != channel:
                raise ValueError("The release belongs to another channel.")
            # A signature never expires, so someone who controls the feed
            # could offer an older signed release that still has a flaw a
            # later one fixed. Never accept less than was once announced.
            if rank(release["version"]) < rank(self.seen(channel) or release["version"]):
                raise ValueError(
                    "The release feed offered an older release than it announced before."
                )
            self.remember(channel, release["version"])
            found = release if newer(release["version"]) else None
            error = ""
        except ValueError as exc:
            manifest = signature = found = None
            error = str(exc)
        except OSError:
            manifest = signature = found = None
            error = "The release feed could not be reached."
        with self.lock:
            if channel == self.channel:
                self.found, self.error, self.checked = found, error, int(time.time())
                self.raw = (manifest, signature) if found else None
        return found

    def request(self, version):
        """The manager request that installs the release found by the last check."""
        with self.lock:
            if not self.found or self.found["version"] != version or not self.raw:
                raise ValueError("Check for updates again before installing.")
            manifest, signature = self.raw
        return dict(
            op="update",
            manifest=base64.b64encode(manifest).decode(),
            signature=base64.b64encode(signature).decode(),
        )

    def describe(self, abilities, customized):
        keys = UPDATE_KEYS if self.keys is None else self.keys
        return dict(
            current=running_version(),
            channel=self.channel,
            channels=list(CHANNELS),
            configured=bool(keys),
            enabled=bool(abilities.get("update")),
            customized=customized,
            available=self.found
            and dict(version=self.found["version"], notes=self.found["notes"]),
            checked=self.checked,
            error=self.error,
        )
