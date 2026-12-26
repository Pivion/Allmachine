"""Build a Linux download from an explicit source allowlist. No server state is bundled."""

import base64
import hashlib
import io
import json
import platform
import re
import textwrap
from functools import lru_cache
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import windows_setup
from .release import client_build
from .updates import COSMIC_HELPER, MODULES, VERSION


@lru_cache(maxsize=1)
def wayland_helper():
    path = Path(__file__).resolve().parents[1] / "wayland-helper.zip"
    if not path.is_file():
        return None, None
    payload = path.read_bytes()
    return dict(
        version=COSMIC_HELPER,
        architecture=platform.machine(),
        sha256=hashlib.sha256(payload).hexdigest(),
    ), payload


def desktop_command():
    """Bundle the local controls in the existing six-file graphical update."""
    root = Path(__file__).parent
    data = io.BytesIO()
    data.write(b"#!/usr/bin/env python3\n")
    with ZipFile(data, "w") as archive:
        archive.writestr(
            ZipInfo("__main__.py"),
            """import sys
from pathlib import Path
archive=Path(sys.argv[0]).resolve()
sys.path.insert(0,str(archive.parent))
import allmachine
allmachine.__path__.append(str(archive/"allmachine"))
from allmachine.desktop_cli import main
sys.exit(main())
""",
        )
        for file in ("desktop_cli.py", "headless.py", "console_menu.py"):
            archive.writestr(
                ZipInfo("allmachine/" + file),
                (root / file).read_bytes(),
                compress_type=ZIP_DEFLATED,
            )
    return data.getvalue()


def launcher_source(name):
    root = Path(__file__).parent
    data = (root / name).read_bytes()
    if name == "updates.py" and client_build():
        data = data.replace(b"\nBUILD = 0\n", b"\nBUILD = %d\n" % client_build(), 1)
    if name == "linux.py":
        data += (
            b"\nCOMMAND_ARCHIVE = " + repr(desktop_command()).encode("ascii") + b"\n"
        )
    if name == "__init__.py":
        # Previously installed clients accept exactly six filenames. Keep their
        # update contract, with lazy imports for the optional SFTP subprocess.
        data += (
            b"\nif __name__ == '__main__':\n"
            b"    import sys\n"
            b"    if sys.argv[-1] == 'terminal':\n"
            + textwrap.indent(
                (root / "terminal_host.py").read_text(), "        "
            ).encode()
            + b"\n    else:\n"
            + textwrap.indent((root / "share_fs.py").read_text(), "        ").encode()
        )
    return data


@lru_cache(maxsize=1)
def launcher_update():
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for name in MODULES:
            archive.writestr(
                ZipInfo(name),
                launcher_source(name),
                compress_type=ZIP_DEFLATED,
            )
    payload = data.getvalue()
    return numbered(payload), payload


def numbered(payload):
    """The manifest of a client package. A client before 0.31.0 reads only the
    version, and is offered a build together with the next one."""
    build = client_build()
    return dict(
        version=VERSION,
        sha256=hashlib.sha256(payload).hexdigest(),
        **(dict(build=build) if build else {}),
    )


def licence():
    """The licence text that travels with every copy of the client."""
    path = Path(__file__).resolve().parent.parent / "LICENSE"
    try:
        return path.read_bytes()
    except OSError:
        return b""


def client_zip(origin, desktop, updates_url=None):
    if desktop and desktop.startswith("/"):
        desktop = origin + desktop
    data = io.BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as z:

        def add(name, content):
            z.writestr("Allmachine/" + name, content)

        for part in MODULES:
            add("allmachine/" + part, launcher_source(part))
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
        if licence():
            add("LICENSE", licence())
        add(
            "run-worker.py",
            "from allmachine.worker import serve\nfrom allmachine.common import load\nimport sys\nserve(load(sys.argv[1]))\n",
        )
        add(
            "install.sh",
            """#!/bin/sh
set -eu
cd "$(dirname "$0")"
# Installation is per user. Only system packages require OS approval.
install_os() {
    if [ "$(id -u)" = 0 ]; then "$@"
    elif command -v sudo >/dev/null; then sudo "$@"
    else pkexec "$@"
    fi
}
python_support() {
    if [ -x /usr/bin/apt-get ]; then install_os /usr/bin/apt-get install -y python3 python3-venv
    elif [ -x /usr/bin/dnf ]; then install_os /usr/bin/dnf install -y python3 python3-pip
    elif [ -x /usr/bin/pacman ]; then install_os /usr/bin/pacman -S --needed --noconfirm python python-pip
    elif [ -x /usr/bin/zypper ]; then install_os /usr/bin/zypper --non-interactive install python3 python3-pip
    elif [ -x /sbin/apk ]; then install_os /sbin/apk add python3 py3-pip
    else echo "Your distribution needs Python 3.11+ with venv and pip."; exit 1
    fi
}
if ! command -v python3 >/dev/null; then python_support; fi
python3 -c 'import tomllib' || { echo "Install Python 3.11 or newer."; exit 1; }
d="$HOME/.local/share/allmachine"
mkdir -p "$d" "$HOME/.local/share/applications"
py="$(command -v python3)"
if ! "$py" -c 'from PySide6 import QtWidgets' 2>/dev/null; then
    echo "Setting up Qt for Python in a private environment."
    "$py" -m venv "$d/venv" || { python_support; "$py" -m venv "$d/venv"; }
    py="$d/venv/bin/python"
    "$py" -m pip install --disable-pip-version-check 'PySide6-Essentials>=6.6,<7' 'websockets==15.0.1'
    "$py" -c 'from PySide6 import QtWidgets'
fi
"$py" -c 'from allmachine.client import requirements, setup_tools
missing = requirements()
if missing:
    print("Setting up shared folders with " + ", ".join(missing), flush=True)
    setup_tools(missing, terminal=True)' || echo "Folder setup is incomplete. You can retry from Folders."
cp -R allmachine site.json run.py run-worker.py "$d/"
if [ -f LICENSE ]; then cp LICENSE "$d/"; fi
(cd "$d" && "$py" -c 'from allmachine.linux import install_command; print("CLI installed at", install_command())')
cat > "$HOME/.local/share/applications/allmachine.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Allmachine
Exec="$py" "$d/run.py"
Icon=$d/allmachine.svg
StartupWMClass=Allmachine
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
This adds a per-user application menu entry. The installer checks Python,
Qt, SSHFS, FUSE, WebSockets and desktop utilities. Linux may ask for
permission to install missing packages. Use Folders → Check connection
tools to retry. Python 3.11+ and a desktop with FUSE support are required.

The allmachine command uses this GUI's registration. Run allmachine status
or allmachine config-menu from a terminal. Look in ~/.local/bin if needed.
If another command already uses that name, try allmachine-gui.

Set the server in Preferences → Connection. Sign in under Login.
Keep me signed in restores folder access after updates and restarts.
Revoke saved sign-ins in Settings → My account on the HTTPS dashboard.
Remember password is optional and uses the Linux keyring across updates.
Leave the password blank to use it or select Forget password to remove it.

Use the public HTTPS address for automatic access at home and
away. The app checks the LAN certificate and uses a direct connection when
available. If signing in to a private IP, select the verified certificate
from Settings → This browser. The browser has a separate sign-in.

Choose Folders → Connect folder once per location. Allmachine remembers
your choices and reconnects after sign-in. Find connected folders under
~/allmachine-mounts/ by default. Change the location and folder name in
Preferences → Folder shortcuts. Files stay on their source machine.
To share a local folder, register this PC in Preferences → Registration,
then choose Folders
→ Add local folder → Share folder. People with folder access can edit or
delete these files. Only check the desktop option if everyone on the server
desktop should have that access. Stay signed in while sharing. Choose Stop
sharing to disconnect others and keep the folder private.
With Remote configuration on, admins can connect shared folders in
Home → Machines → Folders. To let them share existing subfolders
from this machine, use Folders → Approved parents locally.
Keep the app running and close files before signing out. After a network
interruption, reopen affected files and verify unsaved changes.

Register the computer in Preferences → Registration or import a private
registration.
Use Remote terminal to install its tools and explicitly enable a browser
shell. Under Preferences → Machine, choose automatic startup, remote
configuration and remote updates independently. Remote configuration lets
dashboard admins turn on all services, even when initially disabled.
Use Remote desktop → Install VNC tools to prepare this computer for desktop
sharing. On Pop!_OS and Ubuntu Wayland the installer can download a verified
TigerVNC helper just for your user. On COSMIC, run Install VNC tools again
after upgrading from 0.5.5 or earlier. When COSMIC asks, select one display
and choose Always allow to remember it or Allow once for a single connection.
Enable remote desktop allows dashboard access now and on future sign-ins
with this account. Disable it in the client or tray to keep it off.
Use Run checks and the activity log to diagnose problems.

A registered PC shows as online in the dashboard whenever this client is
running. In Agent commands, Allow agent commands lets anyone on the shared
cloud desktop run any command as your Linux user, including outside project
folders. Only grant this on a trusted server. Sign in for automatic
project mounts. Preferences → Client controls whether usage is reported.
Set Command time limit to 0 for no limit. In the HTTPS dashboard,
use Active jobs → Cancel job to stop a command. Right-click the tray
icon to control agent commands and remote desktop independently.

The client waits for active work and pauses affected services before
asking you to confirm actions such as installing an update. A remote
viewer will disconnect before the prompt appears on this PC. Canceling
resumes previously active services.

The client renews its session while connected if the server allows it.
If your session expires, open Login and sign in again. Agent commands keep
working while you reconnect. Renewal does not require saving a password.

The client checks the original HTTPS server for newer versions. Open
Updates to see the change log, check and install. Turn startup checks
off in Preferences. Your settings are preserved.
Set System, Light or Dark under Preferences → Client → Appearance.
The standalone run-worker.py still accepts a reviewed local registration
file. This archive contains no user passwords, enrollment tokens or
machine keys. Allmachine is free software under the GNU Affero General
Public License, version 3; see the LICENSE file.
""",
        )
    return data.getvalue()


def cli_package(origin, desktop=False):
    """A Python zip application. Only an HTTPS address is personalized.

    desktop keeps the desktop sharing part of the client, for a temporary
    machine, which runs from this one file and may share its screen.
    """
    data = io.BytesIO()
    data.write(b"#!/usr/bin/env python3\n")
    with ZipFile(data, "w") as archive:

        def add(name, body):
            archive.writestr(ZipInfo(name), body, compress_type=ZIP_DEFLATED)

        if licence():
            add("LICENSE", licence())
        add(
            "__main__.py",
            """import sys
if sys.version_info < (3,11):
    sys.exit("Install Python 3.11 or newer.")
if len(sys.argv)==3 and sys.argv[1].isdigit() and sys.argv[2] in ("personal","terminal"):
    import runpy
    runpy.run_module("allmachine.__init__",run_name="__main__")
else:
    from allmachine.headless import main
    sys.exit(main())
""",
        )
        for name in (
            "__init__.py",
            "common.py",
            "updates.py",
            "worker.py",
            "client.py",
            "headless.py",
            "console_menu.py",
        ):
            source = launcher_source(name)
            if name == "client.py":
                if not desktop:
                    source = source.split(b"# Desktop sharing only.")[0]
                source = (
                    source[: source.index(b"def launch(config):")]
                    + source[source.index(b"def private_json(") :]
                )
                source = (
                    source[: source.index(b"def prepare_graphical_tools(")]
                    + source[source.index(b"def terminal_requirements(") :]
                )
            add("allmachine/" + name, source)
        add("allmachine/site.json", json.dumps(dict(url=origin)))
    return data.getvalue()


def install_script(kind, payload, config=None, approved=False):
    """One response, no second token. Verify all bytes before running setup.

    approved is for a guest Allmachine itself created and registers: nobody
    sits at its terminal, so the settings are approved on the command line
    instead of being typed there.
    """
    if kind == "windows":
        return windows_install_script(payload, config, WINDOWS_RUNTIME)
    if kind == "temporary-windows":
        return windows_temporary_script(payload, config, WINDOWS_RUNTIME)
    encoded = base64.encodebytes(payload).decode("ascii")
    digest = hashlib.sha256(payload).hexdigest()
    stage = (
        """python3 -I client.pyz install"""
        if kind == "cli"
        # Runs from the temporary folder until it ends. Nothing is installed.
        else """python3 -I client.pyz temporary"""
        if kind == "temporary"
        else """python3 -I -m zipfile -e client.pyz .
    cd Allmachine
    sh install.sh"""
    )
    profile = ""
    if config:
        blob = base64.b64encode(json.dumps(config).encode()).decode()
        profile = f"""python3 -I -c 'import base64,pathlib,sys;pathlib.Path("setup.json").write_bytes(base64.b64decode(sys.stdin.read()))' <<'ALLMACHINE_PROFILE'
{blob}
ALLMACHINE_PROFILE"""
        if kind in ("cli", "temporary"):
            stage += " --profile setup.json"
            if approved and kind == "cli":
                stage += " --approved"
        else:
            stage += """
    python3 -c 'from allmachine.client import setup_gui;setup_gui("../setup.json")'"""
    return f"""#!/bin/sh
set -eu
umask 077
install_allmachine() {{
    if [ "$(id -u)" = 0 ]; then
        echo 'Run this installer as the Linux user that will use Allmachine.' >&2
        exit 1
    fi
    lock="$HOME/.config/allmachine/launcher.lock"
    if [ "{kind}" = client ] && [ -f "$lock" ]; then
        # The lock file outlives a client that crashed or was killed.
        pid=$(head -n 1 "$lock" 2>/dev/null || true)
        case "$pid" in ''|*[!0-9]*) pid= ;; esac
        if [ -n "$pid" ] && tr '\\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'allmachine/run.py'; then
            echo 'Quit Allmachine first with "allmachine quit", then copy a fresh install command.' >&2
            exit 1
        fi
    fi
    if ! command -v python3 >/dev/null || ! python3 -I -c 'import tomllib' 2>/dev/null; then
        echo 'Install Python 3.11 or newer, then copy a fresh install command.' >&2
        exit 1
    fi
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    # Ctrl+C or a closed terminal still ends through the line above, after
    # the program has finished on its own.
    trap 'exit 130' INT TERM HUP
    cd "$work"
    python3 -I -c 'import base64,hashlib,pathlib,sys
data=base64.b64decode("".join(sys.stdin.read().split()),validate=True)
if hashlib.sha256(data).hexdigest()!="{digest}": sys.exit("Incomplete Allmachine download")
pathlib.Path("client.pyz").write_bytes(data)' <<'ALLMACHINE_PAYLOAD'
{encoded}ALLMACHINE_PAYLOAD
    {profile}
    {stage}
}}
install_allmachine
"""


# The published Windows runtime: a Python with everything the client needs,
# built by .github/workflows/windows-runtime.yml from deploy/windows/runtime/.
# With one recorded in windows.json, a Windows PC needs no Python and installs nothing
# from PyPI; the client's own files still come from this server. None means
# the installer sets up Python and the packages itself, which it also does
# where the runtime cannot be fetched.
WINDOWS_RUNTIME = windows_setup.published()["runtime"]


def checked_runtime(runtime):
    runtime = runtime or dict(url="", sha256="")
    if runtime["url"] and (
        not re.fullmatch(r"https://[A-Za-z0-9._~/-]+", runtime["url"])
        or not re.fullmatch(r"[0-9a-f]{64}", runtime["sha256"])
    ):
        raise ValueError("The Windows runtime needs an HTTPS address and a SHA-256.")
    return runtime


def windows_install_script(payload, config=None, runtime=None):
    """The same installation for Windows, as a PowerShell script.

    Per user, without administrator rights: the client goes to
    %LOCALAPPDATA%\\Allmachine with a Python environment of its own. All
    bytes are verified before anything is unpacked.
    """
    runtime = checked_runtime(runtime)
    encoded = base64.encodebytes(payload).decode("ascii")
    digest = hashlib.sha256(payload).hexdigest()
    profile = ""
    if config:
        profile = base64.b64encode(json.dumps(config).encode()).decode()
    return f"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Install-Allmachine {{
    function Test-Python($exe) {{
        if (-not $exe -or -not (Test-Path $exe) -or $exe -like '*\\WindowsApps\\*') {{ return $false }}
        & $exe -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>$null
        return $LASTEXITCODE -eq 0
    }}
    function Find-Python {{
        $found = @()
        foreach ($name in 'python.exe', 'python3.exe') {{
            $found += @(Get-Command $name -All -ErrorAction SilentlyContinue | ForEach-Object {{ $_.Source }})
        }}
        foreach ($root in "$env:LOCALAPPDATA\\Programs\\Python", $env:ProgramFiles) {{
            $found += @(Get-ChildItem "$root\\Python3*\\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object {{ $_.FullName }})
        }}
        foreach ($exe in $found) {{ if (Test-Python $exe) {{ return $exe }} }}
        return $null
    }}
    function Get-Python {{
        $python = Find-Python
        if ($python) {{ return $python }}
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {{
            throw 'Install Python 3.11 or newer from python.org, then copy a fresh install command.'
        }}
        Write-Host 'Python 3.11 or newer is needed. Installing Python 3.12 for this user with winget.'
        winget install --id Python.Python.3.12 -e --source winget --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Null
        $python = Find-Python
        if (-not $python) {{ throw 'Python could not be installed. Install Python 3.11 or newer, then copy a fresh install command.' }}
        return $python
    }}
    function Install-Runtime($app, $work) {{
        # The ready-made runtime, where one is published: no Python, no PyPI.
        # False when it cannot be had, and the installer sets up Python itself.
        $url = '{runtime["url"]}'
        $want = '{runtime["sha256"]}'
        $scripts = Join-Path $app 'venv\\Scripts'
        $mark = Join-Path $app 'venv\\runtime.txt'
        # Installed from a runtime before: it has everything, whatever is offered now.
        if (-not $url) {{ return (Test-Path $mark) }}
        # An environment made from Python earlier stays what it is.
        if ((Test-Path (Join-Path $scripts 'python.exe')) -and -not (Test-Path $mark)) {{ return $false }}
        if ((Test-Path $mark) -and ((Get-Content $mark -TotalCount 1) -eq $want)) {{ return $true }}
        try {{
            Write-Host 'Downloading the Allmachine runtime.'
            $zip = Join-Path $work 'runtime.zip'
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
            if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne $want) {{ throw 'The runtime download is not the published one.' }}
            $fresh = Join-Path $work 'runtime'
            Expand-Archive -Path $zip -DestinationPath $fresh
            if (-not (Test-Path (Join-Path $fresh 'python.exe'))) {{ throw 'The runtime is incomplete.' }}
        }} catch {{
            if (Test-Path $mark) {{ throw }}
            Write-Host ('The runtime could not be fetched: ' + $_.Exception.Message)
            return $false
        }}
        if (Test-Path $scripts) {{
            try {{ Remove-Item $scripts -Recurse -Force }} catch {{ throw 'Quit Allmachine first, then run the install command again.' }}
        }}
        New-Item -ItemType Directory -Force -Path (Join-Path $app 'venv') | Out-Null
        Move-Item $fresh $scripts
        Set-Content -Path $mark -Value $want -Encoding ascii
        return $true
    }}
    $payload = @'
{encoded}'@
    $bytes = [Convert]::FromBase64String(($payload -replace '\\s', ''))
    $sha = [Security.Cryptography.SHA256]::Create()
    $hash = ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLower()
    if ($hash -ne '{digest}') {{ throw 'Incomplete Allmachine download' }}
    $app = Join-Path $env:LOCALAPPDATA 'Allmachine'
    $work = Join-Path $env:TEMP ('allmachine-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    try {{
        [IO.File]::WriteAllBytes("$work\\client.zip", $bytes)
        Expand-Archive -Path "$work\\client.zip" -DestinationPath $work
        $source = Join-Path $work 'Allmachine'
        New-Item -ItemType Directory -Force -Path $app | Out-Null
        Copy-Item (Join-Path $source 'allmachine') $app -Recurse -Force
        foreach ($name in 'site.json', 'run.py', 'LICENSE') {{
            if (Test-Path (Join-Path $source $name)) {{ Copy-Item (Join-Path $source $name) $app -Force }}
        }}
        $own = Join-Path $app 'venv\\Scripts\\python.exe'
        if (-not (Install-Runtime $app $work)) {{
            if (-not (Test-Path $own)) {{
                $python = Get-Python
                Write-Host 'Setting up Qt for Python in a private environment.'
                & $python -m venv (Join-Path $app 'venv')
                if ($LASTEXITCODE -ne 0) {{ throw 'The Python environment could not be created.' }}
            }}
            & $own -m pip install --quiet --disable-pip-version-check 'PySide6-Essentials>=6.6,<7' 'websockets==15.0.1' 'terminado==0.19.0' 'paramiko==5.1.0'
            if ($LASTEXITCODE -ne 0) {{ throw 'Qt for Python could not be installed. Check the internet connection and try again.' }}
        }}
        $windowed = Join-Path $app 'venv\\Scripts\\pythonw.exe'
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut((Join-Path $env:APPDATA 'Microsoft\\Windows\\Start Menu\\Programs\\Allmachine.lnk'))
        $link.TargetPath = $windowed
        $link.Arguments = '"' + (Join-Path $app 'run.py') + '"'
        $link.WorkingDirectory = $app
        $link.Description = 'Allmachine'
        $link.Save()
        # A folder Windows already searches for commands, in this user's profile.
        $command = Join-Path $env:LOCALAPPDATA 'Microsoft\\WindowsApps\\allmachine.cmd'
        if (Test-Path (Split-Path $command)) {{
            Set-Content -Path $command -Encoding ascii -Value ('@"' + $own + '" "' + (Join-Path $app 'run.py') + '" %*')
        }}
        Write-Host 'Installed Allmachine in your Start menu.'
        $profile64 = '{profile}'
        Push-Location $app
        try {{
            if ($profile64) {{
                $setup = Join-Path $work 'setup.json'
                [IO.File]::WriteAllBytes($setup, [Convert]::FromBase64String($profile64))
                $env:ALLMACHINE_SETUP = $setup
                & $own -c 'import os; from allmachine.client import setup_gui; setup_gui(os.environ[''ALLMACHINE_SETUP''])'
                if ($LASTEXITCODE -ne 0) {{ throw 'This computer was not registered. The client is installed; register it under Preferences.' }}
            }} else {{
                Start-Process -FilePath $windowed -ArgumentList ('"' + (Join-Path $app 'run.py') + '"') -WorkingDirectory $app
                Write-Host 'Allmachine started. Register this computer under Preferences.'
            }}
        }} finally {{
            Pop-Location
            Remove-Item Env:ALLMACHINE_SETUP -ErrorAction SilentlyContinue
        }}
    }} finally {{
        Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
    }}
}}
Install-Allmachine
"""


def windows_temporary_script(payload, config, runtime=None):
    """A temporary machine on Windows: runs from one folder, which goes with it.

    The folder gets the client and a Python that has all it needs: the
    published runtime, or packages beside a Python the computer already has.
    Nothing is installed for it, so without either it says what is missing.
    """
    runtime = checked_runtime(runtime)
    encoded = base64.encodebytes(payload).decode("ascii")
    digest = hashlib.sha256(payload).hexdigest()
    profile = base64.b64encode(json.dumps(config).encode()).decode()
    screen = " 'PySide6-Essentials>=6.6,<7'" if config["settings"]["desktop"] else ""
    return f"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
function Start-TemporaryMachine {{
    function Get-Runtime($work) {{
        $url = '{runtime["url"]}'
        if (-not $url) {{ return $null }}
        try {{
            Write-Host 'Fetching what this session needs into its own folder. About 60 MB.'
            $zip = Join-Path $work 'runtime.zip'
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
            if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne '{runtime["sha256"]}') {{ throw 'This is not the published file.' }}
            Expand-Archive -Path $zip -DestinationPath (Join-Path $work 'python')
            Remove-Item $zip
            return (Join-Path $work 'python\\python.exe')
        }} catch {{
            Write-Host ('It could not be fetched: ' + $_.Exception.Message)
            return $null
        }}
    }}
    function Get-OwnPython($work) {{
        $found = @(Get-Command 'python.exe', 'python3.exe' -All -ErrorAction SilentlyContinue | ForEach-Object {{ $_.Source }})
        foreach ($root in "$env:LOCALAPPDATA\\Programs\\Python", $env:ProgramFiles) {{
            $found += @(Get-ChildItem "$root\\Python3*\\python.exe" -ErrorAction SilentlyContinue | ForEach-Object {{ $_.FullName }})
        }}
        foreach ($exe in $found) {{
            if ($exe -like '*\\WindowsApps\\*') {{ continue }}
            & $exe -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>$null
            if ($LASTEXITCODE -ne 0) {{ continue }}
            Write-Host 'Fetching packages into this session''s folder.'
            & $exe -m venv (Join-Path $work 'python') | Out-Null
            $own = Join-Path $work 'python\\Scripts\\python.exe'
            if (-not (Test-Path $own)) {{ continue }}
            & $own -m pip install --quiet --no-cache-dir --disable-pip-version-check 'websockets==15.0.1' 'terminado==0.19.0'{screen} | Out-Null
            if ($LASTEXITCODE -eq 0) {{ return $own }}
        }}
        throw 'This needs the published runtime, which could not be fetched, or Python 3.11 or newer on this computer. Nothing was installed.'
    }}
    $payload = @'
{encoded}'@
    $bytes = [Convert]::FromBase64String(($payload -replace '\\s', ''))
    $sha = [Security.Cryptography.SHA256]::Create()
    $hash = ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLower()
    if ($hash -ne '{digest}') {{ throw 'Incomplete Allmachine download' }}
    $work = Join-Path $env:TEMP ('allmachine-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $work | Out-Null
    # A closed window ends this script at once. This removes the folder then.
    $clean = "Wait-Process -Id $PID -ErrorAction SilentlyContinue; foreach (`$i in 1..30) {{ Start-Sleep 1; Remove-Item -LiteralPath '" + ($work -replace "'", "''") + "' -Recurse -Force -ErrorAction SilentlyContinue; if (-not (Test-Path -LiteralPath '" + ($work -replace "'", "''") + "')) {{ break }} }}"
    $clean = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($clean))
    $after = Start-Process -FilePath (Get-Process -Id $PID).Path -ArgumentList '-NoProfile', '-NonInteractive', '-EncodedCommand', $clean -WindowStyle Hidden -WorkingDirectory $env:SystemRoot -PassThru
    Push-Location $work
    try {{
        [IO.File]::WriteAllBytes("$work\\client.pyz", $bytes)
        [IO.File]::WriteAllBytes("$work\\setup.json", [Convert]::FromBase64String('{profile}'))
        $python = Get-Runtime $work
        if (-not $python) {{ $python = Get-OwnPython $work }}
        & $python -c 'import zipfile; zipfile.ZipFile(''client.pyz'').extractall(''client'')'
        if ($LASTEXITCODE -ne 0) {{ throw 'The session could not be prepared.' }}
        & $python "$work\\client\\__main__.py" temporary --profile setup.json
    }} finally {{
        Pop-Location
        foreach ($i in 1..20) {{
            Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
            if (-not (Test-Path -LiteralPath $work)) {{ break }}
            Start-Sleep -Milliseconds 500
        }}
        # Still there: the helper goes on once this window is closed.
        if (-not (Test-Path -LiteralPath $work)) {{ Stop-Process -Id $after.Id -Force -ErrorAction SilentlyContinue }}
    }}
}}
Start-TemporaryMachine
"""
