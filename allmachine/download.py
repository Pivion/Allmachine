"""Build a Linux download from an explicit source allowlist. No server state is bundled."""

import hashlib
import io
import json
from functools import lru_cache
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .updates import MODULES, VERSION


@lru_cache(maxsize=1)
def launcher_update():
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for name in MODULES:
            archive.writestr(
                ZipInfo(name),
                Path(__file__).with_name(name).read_bytes(),
                compress_type=ZIP_DEFLATED,
            )
    payload = data.getvalue()
    return dict(version=VERSION, sha256=hashlib.sha256(payload).hexdigest()), payload


def client_zip(origin, desktop, updates_url=None):
    root = Path(__file__).parent
    if desktop and desktop.startswith("/"):
        desktop = origin + desktop
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as z:

        def add(name, content):
            z.writestr("Allmachine/" + name, content)

        for part in MODULES:
            add("allmachine/" + part, (root / part).read_bytes())
        add(
            "site.json",
            json.dumps(
                {
                    "url": origin,
                    "desktop": desktop or origin + "/desktop/",
                    **(
                        {"updates_url": updates_url}
                        if updates_url and updates_url != origin
                        else {}
                    ),
                }
            ),
        )
        add("run.py", "from allmachine.linux import run\nrun()\n")
        add(
            "run-worker.py",
            "from allmachine.worker import serve\nfrom allmachine.common import load\nimport sys\nserve(load(sys.argv[1]))\n",
        )
        add(
            "install.sh",
            """#!/bin/sh
set -eu
cd "$(dirname "$0")"
python3 -c 'import tomllib' || { echo "Install Python 3.11+ first."; exit 1; }
d="$HOME/.local/share/allmachine"
mkdir -p "$d" "$HOME/.local/share/applications"
py="$(command -v python3)"
if ! "$py" -c 'from PySide6 import QtWidgets' 2>/dev/null; then
    echo "Setting up Qt for Python in a private environment."
    "$py" -m venv "$d/venv" || { echo "Install python3-venv or your distribution's PySide6 package."; exit 1; }
    py="$d/venv/bin/python"
    "$py" -m pip install --disable-pip-version-check 'PySide6-Essentials>=6.6,<7'
    "$py" -c 'from PySide6 import QtWidgets'
fi
cp -R allmachine site.json run.py run-worker.py "$d/"
cat > "$HOME/.local/share/applications/allmachine.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Allmachine
Exec="$py" "$d/run.py"
Icon=folder-remote
Categories=Development;
Terminal=false
EOF
echo "Installed Allmachine in your application menu."
""",
        )
        add(
            "README.txt",
            """Allmachine for Linux

Extract the ZIP and run "sh install.sh" from the Allmachine directory.
This adds a per-user menu entry. The installer uses your system PySide6
or installs PySide6 Essentials in a private Python environment using pip.
Python 3.11+, venv, xdg-utils and util-linux are required. If PySide6 is
already installed you can run "python3 run.py" directly.

Sign in with your dashboard account over HTTPS. For a private IP with
a self-signed certificate, select the verified certificate from Settings
→ This browser. A browser sign-in is separate from the launcher login.

Projects lists your configured storage. Choose Connect NFS to approve
an export on systemd Linux with polkit, iproute2 and nfs-utils/nfs-common.
Linux may request authorization after reboot. Use an existing mount for
SMB. Server-only folders open on the agent desktop. No files are synced.
On the road, connect your VPN first. Use Preferences to select a trusted
VPN interface if only the NAS is routed. Never expose NFS publicly.
Disconnect open files before leaving your private network.

Register a worker using an admin login or import a private worker config
from the dashboard. Select monitoring only or choose a mounted NAS and
approve individual tasks here. Commands from imported files are ignored.
The tray keeps the app active until Quit. Stop the worker before updating.

The launcher checks the original HTTPS server for newer versions. Use
Preferences to update or disable checks. Your settings are preserved.
The standalone run-worker.py still accepts a reviewed local worker.toml.
This archive contains no user passwords, enrollment tokens or worker keys.
""",
        )
    return data.getvalue()
