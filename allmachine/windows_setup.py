"""The Windows installer as one file, put together when somebody downloads it.

The setup program and the runtime were built on Windows, published, and are
part of the image (deploy/container/windows_files.py). This server adds its own
client files and a description, so the file needs nothing else and knows which
server it is for. deploy/windows/setup/Setup.cs reads what is written here.
"""

import hashlib
import json
from pathlib import Path

from .release import client_build
from .updates import VERSION, label, with_build

RECORD = Path(__file__).with_name("windows.json")
# Where the image keeps the two published files.
FOLDER = Path(__file__).resolve().parents[1] / "windows"
MARK = b"ALLMSET1"
PIECE = 256 * 1024


def published():
    """Address and SHA-256 of the runtime and the setup program, None where there is none."""
    return json.loads(RECORD.read_text())


def available(folder=None):
    folder = folder or FOLDER
    record = published()
    return all(record[name] for name in ("runtime", "setup")) and all(
        (folder / name).is_file() for name in ("setup.exe", "runtime.zip")
    )


def size(folder=None):
    """About how many bytes the installer has, 0 where there is none to offer."""
    folder = folder or FOLDER
    if not available(folder):
        return 0
    return sum((folder / name).stat().st_size for name in ("setup.exe", "runtime.zip"))


def installer(client, server, folder=None):
    """The installer's size and its bytes in pieces. client is what client_zip() made."""
    folder = folder or FOLDER
    setup, runtime = folder / "setup.exe", folder / "runtime.zip"
    size = runtime.stat().st_size
    said = json.dumps(
        dict(
            server=server,
            version=label(with_build(VERSION, client_build())),
            runtime_size=size,
            # Checked when the image was built. The PC checks the bytes it got.
            runtime_sha256=published()["runtime"]["sha256"],
            client_size=len(client),
            client_sha256=hashlib.sha256(client).hexdigest(),
        )
    ).encode()
    end = client + said + len(said).to_bytes(4, "little") + MARK

    def pieces():
        for path in (setup, runtime):
            with path.open("rb") as file:
                while piece := file.read(PIECE):
                    yield piece
        yield end

    return setup.stat().st_size + size + len(end), pieces()
