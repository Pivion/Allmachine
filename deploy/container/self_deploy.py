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

import ast
import base64
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from allmachine import deploys, tools, updates
from allmachine.desktop_spec import WORKSPACE, valid_id

STATUS = Path("/run/allmachine-desktops/deploy.json")
BUILD = "allmachine/BUILD"  # the number of a version that is not published
state = dict(state="running", step="Starting", log=[])
BACK = "Putting the previous release back"


# Refresh a short lease even during a long pull, build or rollback. The bus
# itself is private. Each desktop sees only the marker in its own bridge.
switch_after = 0.0


def mark_deployment(bus, active):
    for folder in [bus, *(p for p in bus.iterdir() if valid_id(p.name))]:
        # A bridge can contain untrusted names. Never follow links, open
        # files for writing or remove anything other than an empty directory.
        with suppress(OSError):
            parent = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if not active:
                    os.rmdir("deploying", dir_fd=parent)
                    continue
                try:
                    os.mkdir("deploying", mode=0o755, dir_fd=parent)
                except FileExistsError:
                    fd = os.open("deploying", os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    try:
                        os.utime(fd)
                    finally:
                        os.close(fd)
            finally:
                os.close(parent)


@contextmanager
def announcement():
    global switch_after
    stop = threading.Event()

    def refresh():
        while not stop.wait(15):
            with suppress(OSError):
                mark_deployment(STATUS.parent, True)

    with suppress(OSError):
        mark_deployment(STATUS.parent, True)
    switch_after = time.monotonic() + 20
    thread = threading.Thread(target=refresh, daemon=True)
    thread.start()
    try:
        yield
    finally:
        switch_after = 0.0
        stop.set()
        thread.join()
        with suppress(OSError):
            mark_deployment(STATUS.parent, False)


def wait_for_clients():
    # Build and download time count towards the notice period.
    if switch_after:
        remaining = switch_after - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)


def history(change, *args):
    """Change the history of deployments. Nothing about it may stop one."""
    try:
        change(STATUS.parent, *args)
    except Exception as exc:
        print("The history of deployments was not written:", type(exc).__name__, flush=True)


def report(step=None, **more):
    state.setdefault("started", int(time.time()))
    if step:
        state["step"] = step
        print(step, flush=True)
    state.update(more)
    if step and state["state"] == "running" and step != BACK:
        # Kept apart from the last words of one that fails.
        state["at"] = step
    tmp = STATUS.with_name("deploy.tmp")
    tmp.write_text(json.dumps(dict(state, log=state["log"][-40:])))
    tmp.chmod(0o644)
    tmp.replace(STATUS)
    history(deploys.note, state)


# Git is only ever run with this environment: no user or system settings, no
# replacement objects, no prompts, and no transport but local files.
GIT = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/nonexistent",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "file",
    "LC_ALL": "C",
}


def run(*command, cwd=None, reader=None, capture=False, timeout=1800, stdin=None):
    """Run one program. reader carries the account that may read the source."""
    source = open(stdin, "rb") if stdin else None
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=GIT if command[0] == "git" else None,
            stdin=source or subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=None if capture else subprocess.STDOUT,
            timeout=timeout,
            **(reader or {}),
        )
    finally:
        if source:
            source.close()
    return finish(command, result, capture)


def finish(command, result, capture):
    if not capture:
        lines = result.stdout.decode(errors="replace").splitlines()
        state["log"].extend(line[:240] for line in lines[-25:])
        report()
    if result.returncode:
        raise RuntimeError(Path(command[0]).name + " failed")
    return result.stdout


def private(source, wanted, reader, also=()):
    """Copy the wanted commit into a repository of our own and return its path.

    The checkout lives on storage that every workspace desktop can write to,
    and git obeys a repository's own settings: replacement refs, filters and
    attributes there can make a commit hash produce other content. So nothing
    is read from the checkout in place. The commit is fetched into an empty
    repository, where every object is checked against its hash as it arrives,
    and everything after that works on the copy.
    """
    folder = Path(tempfile.mkdtemp(prefix="allmachine-source-"))
    if reader:
        os.chown(folder, reader["user"], reader["group"])
    repo = str(folder / "repo")
    run("git", "init", "-q", "--bare", repo, reader=reader, capture=True)

    def fetch(*what):
        run(
            "git", "-C", repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head",
            "file://" + str(source), *what, reader=reader, capture=True, timeout=900,
        )  # fmt: skip

    def have(commit):
        try:
            run("git", "-C", repo, "cat-file", "-e", commit + "^{commit}", reader=reader, capture=True)
            return True
        except RuntimeError:
            return False

    for commit in (wanted, *also):
        try:
            fetch(commit)
        except RuntimeError:
            pass  # Some servers only give out branch tips. Try those below.
    if not have(wanted):
        try:
            fetch("+refs/heads/*:refs/copied/*")
        except RuntimeError:
            pass
    if not have(wanted):
        raise RuntimeError("The commit was not found in the checkout.")
    return repo


def described(source, commit, reader):
    """What a commit is, from the verified copy. Empty where it is not known."""

    def git(*args):
        return run("git", "-C", source, *args, reader=reader, capture=True, timeout=30).decode(
            "utf-8", "replace"
        )

    try:
        whole, _, subject = git("log", "-1", "--format=%H%n%s", commit, "--").partition("\n")
        result = dict(commit=whole, change=deploys.tidy(subject.strip()))
    except (RuntimeError, subprocess.TimeoutExpired):
        return {}
    try:
        found = re.search(
            r'^SERVER_VERSION = "([0-9A-Za-z.+-]{1,40})"',
            git("show", whole + ":allmachine/release.py"),
            re.M,
        )
        result["version"] = numbered(source, whole, reader).partition("\n")[0] or (
            found[1] if found else ""
        )
    except (RuntimeError, subprocess.TimeoutExpired):
        pass  # From before the server had a version of its own.
    return result


def constants(text, *names):
    """Plain values a module sets at its top level. Nothing of it is run."""
    found = {}
    for node in ast.parse(text).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in names:
                found[node.targets[0].id] = ast.literal_eval(node.value)
    return found


def numbered(source, commit, reader):
    """What allmachine/BUILD says in an image made from a commit: the last version
    with the number of commits up to this one, and the same for the client while
    it has changes that are in no version. Empty for a commit from before builds
    had numbers, or where they cannot be told: that must not stop a deployment.
    """

    def git(*args):
        return run("git", "-C", source, *args, reader=reader, capture=True, timeout=60).decode()

    try:
        server = constants(
            git("show", commit + ":allmachine/release.py"), "SERVER_VERSION", "SERVER_NEXT"
        )
        client = constants(git("show", commit + ":allmachine/updates.py"), "NEXT")
        if "SERVER_NEXT" not in server or not re.fullmatch(
            r"\d+\.\d+\.\d+", str(server.get("SERVER_VERSION")), re.A
        ):
            return ""
        text = f"{server['SERVER_VERSION']} build {int(git('rev-list', '--count', commit, '--'))}\n"
        if client.get("NEXT"):
            files = ["allmachine/" + name for name in updates.PARTS]
            last = git("log", "-1", "--format=%H", commit, "--", *files).strip()
            text += f"client {int(git('rev-list', '--count', last, '--'))}\n"
        return text
    except (RuntimeError, subprocess.TimeoutExpired, SyntaxError, ValueError):
        return ""


def remember(source, commit, reader, backups, prefix=""):
    """Note what is being deployed, and complete what the history lacks."""
    report(**dict(described(source, commit, reader), commit=commit))
    history(deploys.seed, backups, prefix)
    history(deploys.fill, lambda past: described(source, past, reader))


def tracked(source, commit, reader):
    out = run(
        "git", "-C", source, "ls-tree", "-r", "--name-only",
        "-z", commit, reader=reader, capture=True,
    )  # fmt: skip
    return [name for name in out.decode().split("\0") if name]


def unpack(source, commit, target, reader, owner):
    """Put the commit's files into target, owned like the release folder."""
    archive = run(
        "git", "-C", source, "archive", "--format=tar",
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
        wait_for_clients()
        report("Replacing the dashboard and manager")
        compose(workdir, "up", "-d", "--no-build", "--wait", timeout=600)
    except (RuntimeError, subprocess.TimeoutExpired):
        report(BACK)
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
    report(
        "Checking the release",
        version=version,
        change=deploys.tidy((release["notes"] or [""])[0]),
        started=int(time.time()),
    )
    if not selfupdate.newer(version):
        # A signed but older release is still not a way to go backwards.
        report(
            "Version " + version + " is not newer than the running one.",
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


def image_id(name):
    return run(
        "docker", "inspect", "--format", "{{.Id}}", name, capture=True, timeout=30
    ).decode().strip()  # fmt: skip


def healthy(name, image, seconds=240):
    """Wait for a container to be running the given image and report healthy."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            out = run(
                "docker", "inspect", "--format", "{{.Image}} {{.State.Health.Status}}",
                name, capture=True, timeout=30,
            )  # fmt: skip
            if out.decode().split() == [image, "healthy"]:
                return True
        except (RuntimeError, subprocess.TimeoutExpired):
            pass  # Not created yet, or being replaced.
        time.sleep(3)
    return False


def single_backup(workdir, label):
    """Copy the compose files and the database aside. Returns the backup's name."""
    folder = Path("/config/backups")
    folder.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=label + ".", dir=folder))
    report("Backing up the running release", backup="backups/" + backup.name)
    for name in ("compose.yaml", "compose.override.yaml", ".env"):
        if (workdir / name).is_file():
            shutil.copy2(workdir / name, backup / name)
    database = Path("/config/data/jobs.sqlite")
    if database.is_file():
        origin = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        copy = sqlite3.connect(backup / "jobs.sqlite")
        with copy:
            origin.backup(copy)
        copy.close()
        origin.close()


def single_switch(workdir, image, dashboard, tag, previous, done, marker):
    """Start the manager from the image now under its name; go back if that fails.

    Compose starts the manager again, and the new manager replaces the
    dashboard. If the dashboard is not healthy afterwards, the previous image
    is put back under the name and started the same way.
    """
    try:
        wait_for_clients()
        report("Replacing the manager and the dashboard")
        compose(workdir, "up", "-d", "--wait", timeout=600)
        # The old dashboard is healthy too until the new manager replaces it.
        if not healthy(dashboard, image_id(image)):
            raise RuntimeError("dashboard not healthy")
    except (RuntimeError, subprocess.TimeoutExpired):
        report(BACK)
        run("docker", "tag", tag, image)
        try:
            compose(workdir, "up", "-d", "--wait", timeout=600)
            if not healthy(dashboard, previous):
                raise RuntimeError("dashboard not healthy")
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
    # Written last, so a release that was put back is never recorded as running.
    (Path("/config") / "RELEASE").write_text(marker + "\n")
    report(done, state="succeeded", finished=int(time.time()))


def single_update():
    """Install a published release in a single-container installation.

    The signed manifest names one image by digest. It is pulled and given the
    name the manager was started from, and Compose starts the manager again.
    """
    from allmachine import selfupdate

    image = os.environ["DEPLOY_IMAGE"]
    dashboard = os.environ["DEPLOY_DASHBOARD"]
    workdir = Path(os.environ["DEPLOY_WORKDIR"])
    if not workdir.is_absolute():
        raise SystemExit("Invalid update request.")
    # Checked again here with the keys in this image. The dashboard faces the
    # network and is not trusted to name an image.
    release = selfupdate.verify(
        base64.b64decode(os.environ["UPDATE_MANIFEST"]),
        base64.b64decode(os.environ["UPDATE_SIGNATURE"]),
    )
    version, published = release["version"], release["image"]
    report(
        "Checking the release",
        version=version,
        change=deploys.tidy((release["notes"] or [""])[0]),
        started=int(time.time()),
    )
    if not selfupdate.newer(version):
        # A signed but older release is still not a way to go backwards.
        report(
            "Version " + version + " is not newer than the running one.",
            state="failed",
            finished=int(time.time()),
        )
        raise SystemExit(4)
    label = version.replace("-", "_")
    single_backup(workdir, "before-update-" + label)
    tag = "allmachine:before-update-" + label
    previous = image_id(image)
    run("docker", "tag", image, tag)
    report("Downloading version " + version)
    try:
        # By digest: the registry cannot hand over anything else under it.
        run("docker", "pull", "-q", published)
    except RuntimeError:
        report(
            "The release could not be downloaded. Nothing was changed.",
            state="failed",
            finished=int(time.time()),
        )
        raise SystemExit(3) from None
    run("docker", "tag", published, image)
    single_switch(
        workdir,
        image,
        dashboard,
        tag,
        previous,
        "Updated to " + version,
        f"v{version} {published}",
    )


def single():
    """Redeploy a single-container installation from one commit.

    Builds the image the manager was started from, under the same name, and
    has Compose start the manager again. The new manager replaces the
    dashboard. If the dashboard is not healthy afterwards, the previous image
    is put back the same way.
    """
    commit = os.environ["DEPLOY_COMMIT"]
    source = os.environ["DEPLOY_SOURCE"]
    image = os.environ["DEPLOY_IMAGE"]
    dashboard = os.environ["DEPLOY_DASHBOARD"]
    workdir = Path(os.environ["DEPLOY_WORKDIR"])
    if not re.fullmatch("[0-9a-f]{40}", commit) or not workdir.is_absolute():
        raise SystemExit("Invalid deployment request.")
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
    source = private(source, commit, reader)
    remember(source, commit, reader, Path("/config/backups"), "backups/")
    single_backup(workdir, "before-deploy-" + commit[:8])
    tag = "allmachine:before-deploy-" + commit[:8]
    previous = image_id(image)
    run("docker", "tag", image, tag)
    report("Building the image")
    archive = run(
        "git", "-C", source, "archive", "--format=tar",
        commit, reader=reader, capture=True,
    )  # fmt: skip
    with tempfile.NamedTemporaryFile(suffix=".tar") as pack:
        pack.write(archive)
        pack.flush()
        if text := numbered(source, commit, reader).encode():
            with tarfile.open(pack.name, "a:") as more:
                entry = tarfile.TarInfo("allmachine/BUILD")
                entry.size, entry.mode = len(text), 0o644
                more.addfile(entry, io.BytesIO(text))
        run("docker", "build", "-q", "-t", image, "-f", "Dockerfile", "-", stdin=pack.name)
    single_switch(workdir, image, dashboard, tag, previous, "Deployed", commit)


def main():
    if os.environ.get("DEPLOY_SINGLE") == "1":
        return single()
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
    marker = workdir / "RELEASE"
    previous = marker.read_text().strip() if marker.is_file() else ""
    older = [previous] if re.fullmatch("[0-9a-f]{40}", previous) else []
    source = private(source, commit, reader, older)
    remember(source, commit, reader, workdir)
    backup = Path(tempfile.mkdtemp(prefix=f"before-deploy-{commit[:8]}.", dir=workdir))
    tag = "allmachine:before-deploy-" + commit[:8]
    report("Backing up the running release", backup=backup.name)
    names = ["RELEASE", ".env", "compose.override.yaml", BUILD]
    if re.fullmatch("[0-9a-f]{40}", previous):
        try:
            names += tracked(source, previous, reader)
        except RuntimeError:
            pass  # The previous revision is unknown here. Settings are still kept.
    keep(workdir, owner, backup, names, tag)
    report("Unpacking the new source")
    unpack(source, commit, workdir, reader, owner)
    # Never the one of the deployment before, which no commit replaces.
    (workdir / BUILD).unlink(missing_ok=True)
    if text := numbered(source, commit, reader):
        (workdir / BUILD).write_text(text)
        os.chown(workdir / BUILD, *owner)
    marker.write_text(commit + "\n")
    os.chown(marker, *owner)
    replace(workdir, owner, backup, tag, build=True)


def only_tools():
    """Publish the allmachine command of one commit to running desktops.

    Nothing is built or replaced, and this container has no Docker socket for
    it. Every command has to start before a desktop gets to see it.
    """
    commit = os.environ["DEPLOY_COMMIT"]
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise SystemExit("Invalid deployment request.")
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
    source = private(os.environ["DEPLOY_SOURCE"], commit, reader)
    known = described(source, commit, reader)
    report(
        commit=commit,
        version=known.get("version", ""),
        change="Only the command of cloud desktops: " + known.get("change", ""),
    )
    with tempfile.TemporaryDirectory(prefix="allmachine-command-") as folder:
        os.chmod(folder, 0o755)
        root = Path(folder) / "files"
        root.mkdir()
        for name in tools.FILES:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(
                run("git", "-C", source, "cat-file", "blob", f"{commit}:{name}", reader=reader, capture=True)
            )
        run("chmod", "-R", "a+rX", str(root))
        report("Trying the commands")
        home = Path(folder) / "home"
        home.mkdir()
        for words in (*([name, "--help"] for name in tools.COMMANDS), ["agent", "agents", "--help"]):
            # As a desktop runs them: its account, nothing of this container's settings.
            subprocess.run(
                ["/usr/bin/python3", "-I", str(root / "deploy/container" / (words[0] + ".py")), *words[1:]],
                cwd="/", env=dict(HOME=str(home), PATH="/usr/bin:/bin"), check=True, timeout=30,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **reader,
            )  # fmt: skip
        report("Publishing the command")
        about = dict(commit=commit, version=known.get("version", ""), change=known.get("change", ""), by=state.get("by", ""))
        # As the dashboard's account, which owns the folder: root would follow
        # whatever link that account can place there.
        dashboard = dict(user=19001, group=19001, extra_groups=[]) if os.getuid() == 0 else {}
        subprocess.run(
            [sys.executable, "-m", "allmachine.tools", str(root), WORKSPACE], input=json.dumps(about).encode(),
            cwd=Path(tools.__file__).resolve().parents[1], check=True, timeout=120, **dashboard,
        )  # fmt: skip
    report("Published. Desktops use it with their next command.", state="succeeded", finished=int(time.time()))


def start():
    """Do the one thing this container was started for."""
    if os.environ.get("DEPLOY_BY"):
        state["by"] = os.environ["DEPLOY_BY"]
    if os.environ.get("DEPLOY_TOOLS") == "1":
        return only_tools()
    with announcement():
        if not os.environ.get("UPDATE_MANIFEST"):
            return main()
        if os.environ.get("DEPLOY_SINGLE") == "1":
            return single_update()
        return update()


if __name__ == "__main__":
    try:
        start()
    except SystemExit:
        raise
    except Exception as exc:
        report(
            "Stopped: " + type(exc).__name__ + ". The running containers were not replaced.",
            state="failed",
            finished=int(time.time()),
        )
        raise SystemExit(3) from None
