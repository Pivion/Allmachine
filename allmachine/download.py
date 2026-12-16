"""Build a Linux download from an explicit source allowlist. No server state is bundled."""

import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def client_zip(origin, desktop):
    root = Path(__file__).parent
    if desktop and desktop.startswith("/"):
        desktop = origin + desktop
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as z:

        def add(name, content):
            z.writestr("Allmachine/" + name, content)

        for part in ("__init__.py", "common.py", "client.py", "worker.py", "linux.py"):
            add("allmachine/" + part, (root / part).read_bytes())
        add(
            "site.json",
            json.dumps({"url": origin, "desktop": desktop or origin + "/desktop/"}),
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
python3 -c 'import tkinter,tomllib' || { echo "Install Python 3.11+ with Tk first."; exit 1; }
d="$HOME/.local/share/allmachine"
mkdir -p "$d" "$HOME/.local/share/applications"
cp -R allmachine site.json run.py run-worker.py "$d/"
cat > "$HOME/.local/share/applications/allmachine.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Allmachine
Exec=python3 "$d/run.py"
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

Extract the ZIP. Install Python 3.11+, Tk (python3-tk or python3-tkinter),
xdg-utils and util-linux. Run "python3 run.py" in the extracted folder.
For a menu shortcut run "sh install.sh". No administrator password is needed.
Your first launch offers a local folder or a mounted NAS share. Select the
project parent directory. Only use a local folder for files on that PC.
The launcher never copies project files. Access to the server uses your browser.
On a remote laptop use Dashboard or Agent desktop without mounting anything.

For optional worker registration ask the administrator for a separate, private
worker.toml. Review the approved task commands and use a restricted account.
Run "python3 run-worker.py /path/to/worker.toml" to enable the worker.
This archive contains no user passwords, enrollment tokens or worker keys.
""",
        )
    return data.getvalue()
