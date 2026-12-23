"""Apply a validated application selection to this desktop's disposable layer."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from allmachine.applications import (
    BASE,
    BUNDLED,
    UBUNTU,
    installed_packages,
    validate_packages,
    validate_user_packages,
)
from allmachine.desktop_spec import BRIDGE

MARKER = Path("/var/lib/allmachine/installed-apps.json")


def report(text):
    tmp = BRIDGE / "install.tmp"
    tmp.write_text(text)
    tmp.replace(BRIDGE / "install.txt")
    print(text, flush=True)


# Packages installed from inside this desktop. The copy in this container wins
# over the environment, which is as old as the container.
STATE = Path("/var/lib/allmachine/user-packages.json")
# The software helper sets this to follow a package operation line by line.
OUTPUT = None
ENVIRONMENT = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/root",
    "LC_ALL": "C.UTF-8",
    "DEBIAN_FRONTEND": "noninteractive",
    "NEEDRESTART_MODE": "a",
}


def run(*command):
    if OUTPUT is None:
        subprocess.run(command, check=True, timeout=700, cwd="/", env=ENVIRONMENT)
        return
    proc = subprocess.Popen(
        command,
        cwd="/",
        env=ENVIRONMENT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    timer = threading.Timer(700, proc.kill)
    timer.start()
    try:
        for line in proc.stdout:
            OUTPUT(line.rstrip()[:300])
        code = proc.wait()
    finally:
        timer.cancel()
    if code:
        raise subprocess.CalledProcessError(code, command)


def selection():
    """This desktop's catalog apps and added Ubuntu packages, as two sorted lists.

    Changes made from inside the desktop are kept in this container, so a plain
    restart does not fall back to the lists the container was created with.
    """
    try:
        data = json.loads(STATE.read_text())
        return (
            validate_packages(data["apps"]),
            validate_user_packages(data["packages"]),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return (
            validate_packages(json.loads(os.environ["DESKTOP_APPS"])),
            validate_user_packages(
                json.loads(os.environ.get("DESKTOP_PACKAGES", "[]"))
            ),
        )


def save_selection(apps, packages):
    """Record both lists here and where the dashboard reads them to mirror them."""
    data = dict(
        apps=validate_packages(sorted(apps)),
        packages=validate_user_packages(sorted(packages)),
    )
    for path in (STATE, BRIDGE / "packages.json"):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.chmod(0o644)
        tmp.replace(path)
    MARKER.write_text(json.dumps(data["apps"]))
    return data


def install_user_packages(names):
    """Reinstall what was installed from inside the desktop. Never fails the desktop."""
    names = set(names)
    if not names:
        return
    report("Installing your packages: " + ", ".join(sorted(names))[:200])
    try:
        install(names)
        return
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    # One package that Ubuntu no longer carries must not take the others with it.
    skipped = []
    for name in sorted(names):
        try:
            install({name})
        except (OSError, ValueError, subprocess.SubprocessError):
            skipped.append(name)
    if skipped:
        print("Skipped unavailable packages:", ", ".join(skipped), flush=True)


def vendor_source(folder, name, key_url, fingerprint, url, suite):
    key = folder / (name + ".asc")
    run(
        "curl",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--retry",
        "2",
        "-fsSL",
        key_url,
        "-o",
        str(key),
    )
    result = subprocess.check_output(
        ["gpg", "--batch", "--show-keys", "--with-colons", str(key)], text=True
    )
    records = result.splitlines()
    if (
        sum(s.startswith("pub:") for s in records) != 1
        or next(s.split(":")[9] for s in records if s.startswith("fpr:")) != fingerprint
    ):
        raise ValueError("Unexpected package signing key")
    key.chmod(0o644)
    (folder / (name + ".list")).write_text(
        f"deb [arch=amd64 signed-by={key}] {url} {suite} main\n"
    )


ZONES = Path("/usr/share/zoneinfo")
CLOCK = Path("/etc/localtime")


def set_clock():
    """The server's time zone for everything here, also for what does not read TZ.

    Without one the image's stays, which is UTC."""
    zone = os.environ.get("TZ", "")
    file = ZONES / zone
    if ".." in file.parts or not file.is_relative_to(ZONES) or not file.is_file():
        return
    try:
        new = CLOCK.with_name("localtime.new")
        new.unlink(missing_ok=True)
        new.symlink_to(file)
        new.replace(CLOCK)
        CLOCK.with_name("timezone").write_text(zone + "\n")
    except OSError as exc:  # A wrong clock is no reason not to start.
        print("Time zone not set:", type(exc).__name__, flush=True)


CHROME = Path("/opt/google/chrome/google-chrome")
CHROME_FLAGS = Path("/usr/share/selkies/google-chrome.sh")


def fit_chrome():
    """Have Google's launcher start Chrome with what it needs in a container.

    The desktop image keeps those options in a file that the launcher reads
    just before it starts the browser. A package from Google, new or updated,
    comes with a launcher that does not.
    """
    if not CHROME.is_file() or not CHROME_FLAGS.is_file():
        return
    text = CHROME.read_text()
    start = 'exec -a "$0" "$HERE/chrome" "$@"'
    if str(CHROME_FLAGS) in text:
        return
    if text.count(start) != 1:
        print("Chrome's launcher has changed. It may not start in this desktop.", flush=True)
        return
    new = CHROME.with_name("google-chrome.new")
    new.write_text(
        text.replace(
            start,
            f'. {CHROME_FLAGS}\nexec -a "$0" "$HERE/chrome" "${{SELKIES_CHROME_FLAGS[@]}}" "$@"',
        )
    )
    new.chmod(0o755)
    new.replace(CHROME)


def install(missing):
    with tempfile.TemporaryDirectory(prefix="desktop-packages-", dir="/var/tmp") as tmp:
        folder = Path(tmp)
        folder.chmod(0o755)
        shutil.copyfile(UBUNTU, folder / "ubuntu.sources")
        # Browser repositories and their trust anchors come from the image.
        # Ubuntu's firefox transitional snap package cannot run in this desktop.
        for package, source in (
            ("google-chrome-stable", "google-linux.sources"),
            ("firefox", "mozilla.sources"),
        ):
            if package in missing:
                shutil.copyfile(Path(UBUNTU).with_name(source), folder / source)
        args = sorted(missing)
        if "code" in missing:
            vendor_source(
                folder,
                "vscode",
                "https://packages.microsoft.com/keys/microsoft.asc",
                "BC528686B50D79E339D3721CEB3E94ADBE1229CF",
                "https://packages.microsoft.com/repos/code",
                "stable",
            )
        if "claude-desktop" in missing:
            vendor_source(
                folder,
                "claude",
                "https://downloads.claude.ai/claude-desktop/key.asc",
                "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE",
                "https://downloads.claude.ai/claude-desktop/apt/stable",
                "stable",
            )
        if "chatgpt" in missing:
            archive = folder / "chatgpt.deb"
            run(
                "curl",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--retry",
                "2",
                "-fsSL",
                "https://persistent.oaistatic.com/codex-app-prod/linux/deb/latest/chatgpt_amd64.deb",
                "-o",
                str(archive),
            )
            if (
                subprocess.check_output(
                    ["dpkg-deb", "-f", archive, "Package"], text=True
                ).strip()
                != "chatgpt"
            ):
                raise ValueError("Unexpected Codex package")
            args[args.index("chatgpt")] = str(archive)
        sources = folder / "sources"
        sources.mkdir()
        for source in [*folder.glob("*.list"), *folder.glob("*.sources")]:
            source.rename(sources / source.name)
        opts = [
            "apt-get",
            "-o",
            "Dir::Etc::sourcelist=-",
            "-o",
            "Dir::Etc::sourceparts=" + str(sources),
            "-o",
            "Acquire::Retries=2",
            "-o",
            "Acquire::http::Timeout=30",
        ]
        run(*opts, "update", "--error-on=any")
        # Never pass unchecked package expressions (including apt's regex fallback).
        for name in missing - {"chatgpt"}:
            cache = subprocess.check_output(
                ["apt-cache", *opts[1:], "show", "--no-all-versions", name],
                text=True,
                errors="replace",
            )
            if name == "firefox" and (
                "snapd" in cache or "transitional package" in cache.lower()
            ):
                raise ValueError("Mozilla Firefox package unavailable")
            if "Package: " + name not in cache.splitlines():
                raise ValueError("Package unavailable")
        run(*opts, "install", "--no-install-recommends", "--no-remove", "-y", *args)
        run("apt-get", "clean")
        if "google-chrome-stable" in missing:
            fit_chrome()


def plan(apps, installed):
    wanted = set(validate_packages(apps))
    removable = (BASE | BUNDLED) - {"hermes"}
    remove = (installed & removable) - wanted
    if "vim" in remove:
        remove.update(installed & {"vim-common", "vim-runtime"})
    missing = wanted - installed - {"hermes"}
    if "hermes" in wanted:
        missing.update(
            {"build-essential", "git", "pkg-config", "libsecret-1-0"} - installed
        )
    return remove, missing


def update_hermes(desk):
    # The Hermes installation belongs to the desktop user. Never execute
    # programs from a persistent home with the setup process's privileges.
    program = Path(desk["cwd"]) / ".local/bin/hermes"
    if not program.is_file():
        return  # The normal first-run installer handles a new home.
    if desk["user"] != 1000 or desk["group"] != 1000:
        raise ValueError("Expected the desktop user.")
    report("Updating Hermes Desktop")
    env = dict(
        desk["env"],
        MAKEFLAGS="-j2",
        PATH=str(program.parent) + ":/usr/local/bin:/usr/bin:/bin",
    )
    for args in (["update", "--yes"], ["desktop", "--build-only"]):
        subprocess.run(
            [str(program), *args],
            check=True,
            stdin=subprocess.DEVNULL,
            timeout=420,
            **dict(desk, env=env),
        )


def configure(desk):
    choices, packages = selection()
    refresh = os.environ.get("DESKTOP_UPDATE_APPS") == "1"
    if not (MARKER.is_file() and json.loads(MARKER.read_text()) == choices):
        remove, missing = plan(choices, installed_packages())
        if remove:
            report("Removing unselected applications")
            run("dpkg", "--remove", *sorted(remove))
        if refresh:
            missing.update(set(choices) - {"hermes"})
        if missing:
            report(
                ("Updating " if refresh else "Installing ")
                + ", ".join(sorted(missing))[:220]
            )
            install(missing)
        if any(plan(choices, installed_packages())):
            raise RuntimeError("The chosen applications require conflicting packages")
        if refresh and "hermes" in choices:
            update_hermes(desk)
        install_user_packages(
            packages if refresh else set(packages) - installed_packages()
        )
    else:
        install_user_packages(set(packages) - installed_packages())
    save_selection(choices, packages)
    report("Ready")
