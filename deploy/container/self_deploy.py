"""Rebuild and replace the dashboard and manager from one source commit.

The manager starts this in a short-lived container when a cloud desktop with
the Development control level asks for a deployment, and only on a host whose
operator set SELF_DEPLOY_SOURCE. It follows the manual release procedure: back
up the running release, unpack the commit, build, replace the two containers
and wait for them to be healthy. If they are not, it puts the previous release
back. Cloud desktops are never touched.

It runs with the Docker socket, the host's own docker and compose programs,
the release folder at its host path and the source storage read-only.
"""

import base64
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

STATUS = Path("/run/allmachine-desktops/deploy.json")
state = dict(state="running", step="Starting", log=[])


def report(step=None, **more):
    if step:
        state["step"] = step
        print(step, flush=True)
    state.update(more)
    tmp = STATUS.with_name("deploy.tmp")
    tmp.write_text(json.dumps(dict(state, log=state["log"][-40:])))
    tmp.chmod(0o644)
    tmp.replace(STATUS)


def run(*command, cwd=None, reader=None, capture=False, timeout=1800):
    """Run one program. reader carries the account that may read the source."""
    result = subprocess.run(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=None if capture else subprocess.STDOUT,
        timeout=timeout,
        **(reader or {}),
    )
    if not capture:
        lines = result.stdout.decode(errors="replace").splitlines()
        state["log"].extend(line[:240] for line in lines[-25:])
        report()
    if result.returncode:
        raise RuntimeError(Path(command[0]).name + " failed")
    return result.stdout


def tracked(source, commit, reader):
    out = run(
        "git", "-c", "safe.directory=*", "-C", source, "ls-tree", "-r", "--name-only",
        "-z", commit, reader=reader, capture=True,
    )  # fmt: skip
    return [name for name in out.decode().split("\0") if name]


def unpack(source, commit, target, reader, owner):
    """Put the commit's files into target, owned like the release folder."""
    archive = run(
        "git", "-c", "safe.directory=*", "-C", source, "archive", "--format=tar",
        commit, reader=reader, capture=True,
    )  # fmt: skip
    with tarfile.open(fileobj=io.BytesIO(archive)) as pack:
        # The data filter refuses links and paths that leave the folder.
        pack.extractall(target, filter="data")
    for name in tracked(source, commit, reader):
        path = target / name
        for item in (path, *path.parents):
            if item == target:
                break
            os.chown(item, *owner, follow_symlinks=False)


def compose(workdir, *args, timeout=1800):
    run("docker", "compose", *args, cwd=workdir, timeout=timeout)


def keep(workdir, owner, backup, names, tag):
    """Copy the running release's files and job database, and tag its image."""
    for name in dict.fromkeys(names):
        path = workdir / name
        if path.is_file() and not path.is_symlink():
            (backup / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup / name)
    run(
        "docker", "exec", "allmachine", "python3", "-c",
        "import sqlite3; s=sqlite3.connect('/var/lib/allmachine/jobs.sqlite');"
        " d=sqlite3.connect('/tmp/jobs-backup.sqlite'); s.backup(d); d.close()",
    )  # fmt: skip
    run("docker", "cp", "-q", "allmachine:/tmp/jobs-backup.sqlite", str(backup / "jobs.sqlite"))
    run("docker", "exec", "allmachine", "rm", "-f", "/tmp/jobs-backup.sqlite")
    for root, folders, files in os.walk(backup):
        for name in (*folders, *files):
            os.chown(Path(root) / name, *owner, follow_symlinks=False)
    os.chown(backup, *owner)
    run("chmod", "-R", "go-rwx", str(backup))
    run("docker", "tag", "allmachine:local", tag)


def replace(workdir, owner, backup, tag, build):
    """Start the new release. If it does not become healthy, put the old one back."""
    try:
        if build:
            report("Building the image")
            compose(workdir, "build", "-q")
        report("Replacing the dashboard and manager")
        compose(workdir, "up", "-d", "--no-build", "--wait", timeout=600)
    except (RuntimeError, subprocess.TimeoutExpired):
        report("Putting the previous release back")
        run("docker", "tag", tag, "allmachine:local")
        for path in backup.rglob("*"):
            name = path.relative_to(backup)
            if path.is_file() and str(name) != "jobs.sqlite":
                shutil.copy2(path, workdir / name)
                os.chown(workdir / name, *owner)
        try:
            compose(workdir, "up", "-d", "--no-build", "--wait", timeout=600)
        except (RuntimeError, subprocess.TimeoutExpired):
            report(
                "The previous release did not start either. Repair it on the host.",
                state="failed",
                finished=int(time.time()),
            )
            raise SystemExit(2) from None
        report(
            "The new release failed. The previous one is running again.",
            state="rolled back",
            finished=int(time.time()),
        )
        raise SystemExit(1) from None
    report("Deployed", state="succeeded", finished=int(time.time()))


def settings(workdir):
    """The host's .env as a dictionary, for the two values that shape the image."""
    values = {}
    try:
        for line in (workdir / ".env").read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                values[key.strip()] = value.strip().strip("\"'")
    except OSError:
        pass
    return values


def update():
    """Install a published release: a signed manifest naming one image by digest."""
    from allmachine import selfupdate

    workdir = Path(os.environ["DEPLOY_WORKDIR"])
    if not workdir.is_absolute():
        raise SystemExit("Invalid update request.")
    # Checked again here with the keys in this image. The dashboard faces the
    # network and is not trusted to name an image.
    release = selfupdate.verify(
        base64.b64decode(os.environ["UPDATE_MANIFEST"]),
        base64.b64decode(os.environ["UPDATE_SIGNATURE"]),
    )
    version, image = release["version"], release["image"]
    report("Checking the release", version=version, started=int(time.time()))
    if not selfupdate.newer(version):
        # A signed but older release is still not a way to go backwards.
        report(
            "Version " + version + " is not newer than the running one.",
            state="failed",
            finished=int(time.time()),
        )
        raise SystemExit(4)
    host = settings(workdir)
    if host.get("DESKTOP_PROFILE", "clean") not in ("", "clean") or host.get("APT_PACKAGES"):
        report(
            "This installation builds its own image (DESKTOP_PROFILE or APT_PACKAGES). Update it from source.",
            state="failed",
            finished=int(time.time()),
        )
        raise SystemExit(4)
    info = workdir.stat()
    owner = (info.st_uid, info.st_gid)
    backup = Path(tempfile.mkdtemp(prefix=f"before-update-{version}.", dir=workdir))
    tag = "allmachine:before-update-" + version.replace("-", "_")
    report("Backing up the running release", backup=backup.name)
    keep(
        workdir,
        owner,
        backup,
        ["RELEASE", ".env", "compose.override.yaml", "compose.yaml"],
        tag,
    )
    report("Downloading version " + version)
    run("docker", "pull", "-q", image)
    run("docker", "tag", image, "allmachine:local")
    # The release's own service definition travels inside its image.
    holder = run("docker", "create", image, capture=True).decode().strip()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run("docker", "cp", "-q", holder + ":/opt/allmachine/compose.yaml", tmp + "/compose.yaml")
            shutil.copyfile(tmp + "/compose.yaml", workdir / "compose.yaml")
    finally:
        run("docker", "rm", "-f", holder)
    marker = workdir / "RELEASE"
    marker.write_text(f"v{version} {image}\n")
    for path in (marker, workdir / "compose.yaml"):
        os.chown(path, *owner)
    replace(workdir, owner, backup, tag, build=False)


def main():
    commit = os.environ["DEPLOY_COMMIT"]
    source = os.environ["DEPLOY_SOURCE"]
    workdir = Path(os.environ["DEPLOY_WORKDIR"])
    if not re.fullmatch("[0-9a-f]{40}", commit) or not workdir.is_absolute():
        raise SystemExit("Invalid deployment request.")
    info = workdir.stat()
    owner = (info.st_uid, info.st_gid)
    # Shared storage may refuse root. Read it as the account desktops use.
    reader = (
        dict(
            user=1000,
            group=1000,
            extra_groups=[int(os.environ.get("PROJECT_GID", "1000"))],
        )
        if os.getuid() == 0
        else {}
    )
    report("Checking the commit", commit=commit, started=int(time.time()))
    run(
        "git", "-c", "safe.directory=*", "-C", source, "cat-file", "-e",
        commit + "^{commit}", reader=reader,
    )  # fmt: skip
    marker = workdir / "RELEASE"
    previous = marker.read_text().strip() if marker.is_file() else ""
    backup = Path(tempfile.mkdtemp(prefix=f"before-deploy-{commit[:8]}.", dir=workdir))
    tag = "allmachine:before-deploy-" + commit[:8]
    report("Backing up the running release", backup=backup.name)
    names = ["RELEASE", ".env", "compose.override.yaml"]
    if re.fullmatch("[0-9a-f]{40}", previous):
        try:
            names += tracked(source, previous, reader)
        except RuntimeError:
            pass  # The previous revision is unknown here. Settings are still kept.
    keep(workdir, owner, backup, names, tag)
    report("Unpacking the new source")
    unpack(source, commit, workdir, reader, owner)
    marker.write_text(commit + "\n")
    os.chown(marker, *owner)
    replace(workdir, owner, backup, tag, build=True)


if __name__ == "__main__":
    try:
        update() if os.environ.get("UPDATE_MANIFEST") else main()
    except SystemExit:
        raise
    except Exception as exc:
        report(
            "Stopped: " + type(exc).__name__ + ". The running containers were not replaced.",
            state="failed",
            finished=int(time.time()),
        )
        raise SystemExit(3) from None
