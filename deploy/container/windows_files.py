"""Fetch the published parts of the Windows installer while the image is built.

Usage: windows_files.py RECORD FOLDER. RECORD is allmachine/windows.json. Only
bytes with the SHA-256 written there are kept. Where nothing is recorded the
folder stays empty, and the dashboard offers no .exe.
"""

import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path


def fetch(record, folder, get=urllib.request.urlopen):
    folder.mkdir(parents=True, exist_ok=True)
    if not all(record[name] for name in ("runtime", "setup")):
        return
    for name, file in (("runtime", "runtime.zip"), ("setup", "setup.exe")):
        url, want = record[name]["url"], record[name]["sha256"]
        if not re.fullmatch(r"https://[A-Za-z0-9._~/-]+", url) or not re.fullmatch(r"[0-9a-f]{64}", want):
            raise SystemExit(f"{name}: an HTTPS address and a SHA-256 are needed.")
        with get(url, timeout=120) as answer:
            data = answer.read()
        if hashlib.sha256(data).hexdigest() != want:
            raise SystemExit(f"{name}: this is not the published file.")
        (folder / file).write_bytes(data)
        (folder / file).chmod(0o644)


if __name__ == "__main__":
    fetch(json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]))
