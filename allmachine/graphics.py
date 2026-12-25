"""Selkies DRM settings shared by the container supervisor and the dashboard."""

import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

REPORT = Path("/opt/allmachine/graphics-status.json")


def devices():
    result = {}
    for path in sorted(Path("/dev/dri").glob("renderD*")):
        if not re.fullmatch(r"renderD[0-9]{3}", path.name):
            continue
        info = path.lstat()
        if stat.S_ISCHR(info.st_mode) and os.major(info.st_rdev) == 226:
            result[str(path)] = info.st_gid
    return result


def valid(values, nodes):
    return (
        isinstance(values, dict)
        and set(values) == {"node", "render", "encode"}
        and isinstance(values["node"], str)
        and values["node"] in nodes
        and type(values["render"]) is bool
        and type(values["encode"]) is bool
    )


def read_settings(path, nodes):
    default = next(iter(nodes), "")
    try:
        # Only read the two flags and a mapped render node from dashboard state.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                values = json.loads(f.read(512))
                if valid(values, nodes):
                    return values
                print("Saved graphics device unavailable. Starting in software mode.")
                return dict(node=default, render=False, encode=False)
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        print("Cannot read graphics settings. Starting in software mode.")
        return dict(node=default, render=False, encode=False)
    return dict(node=default, render=bool(default), encode=bool(default))


def environment(values):
    node = values["node"]
    # The first is the default, the others can be chosen in the stream's sidebar.
    # Only one would lock the choice, and leave Selkies nothing to change to in
    # a browser that cannot decode it.
    options = dict(
        SELKIES_AUTO_GPU="false", SELKIES_ENCODER="h264enc,vp9enc,av1enc,jpeg"
    )
    if node and values["render"]:
        options["SELKIES_RENDER_DRI"] = node
    else:
        options["LIBGL_ALWAYS_SOFTWARE"] = "1"
        if node and Path("/usr/share/vulkan/icd.d/lvp_icd.json").exists():
            options["VK_DRIVER_FILES"] = "/usr/share/vulkan/icd.d/lvp_icd.json"
    if node and values["encode"]:
        options["SELKIES_ENCODE_DRI"] = node
    else:
        options["SELKIES_GPU_ID"] = "-1"
    return options


def measure(values, desk):
    """Run probes as the desktop user, keeping GPU access out of the web service."""

    def probe(*args):
        try:
            return subprocess.run(
                args,
                **desk,
                capture_output=True,
                text=True,
                timeout=10,
                errors="replace",
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    vaapi = False
    if values["encode"]:
        va = probe("/usr/bin/vainfo", "--display", "drm", "--device", values["node"])
        vaapi = bool(re.search(r"VAProfileH264.*VAEntrypointEncSlice", va))
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        if Path("/tmp/.X11-unix/X20").is_socket():
            gl = probe("/usr/bin/glxinfo", "-B")
            renderer = re.search(r"^OpenGL renderer string: (.+)", gl, re.M)
            if renderer:
                REPORT.write_text(
                    json.dumps(
                        dict(
                            renderer=renderer[1][:160],
                            accelerated="Accelerated: yes" in gl,
                            vaapi=vaapi,
                        )
                    )
                )
                return
        time.sleep(1)
    REPORT.write_text(json.dumps(dict(renderer=None, accelerated=False, vaapi=vaapi)))


class Graphics:
    def __init__(self, path, active, nodes, restart):
        self.path = path
        self.active = active
        self.nodes = nodes
        self.restart = restart
        self.restarting = False

    def describe(self):
        try:
            probe = json.loads(REPORT.read_text())
        except (OSError, ValueError):
            probe = None
        return dict(active=self.active, nodes=self.nodes, probe=probe)

    def save(self, body, db_path):
        from starlette.exceptions import HTTPException

        from .accounts import transaction

        values = body.get("values")
        if body.get("restart") is not True or not valid(values, self.nodes):
            raise HTTPException(400, "Select a mapped GPU and confirm the restart.")
        with transaction(db_path) as db:
            if (
                self.restarting
                or db.execute(
                    "SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"
                ).fetchone()
            ):
                raise HTTPException(
                    409, "Wait for active jobs or the current restart to finish."
                )
            if values == self.active:
                return False
            with tempfile.NamedTemporaryFile(
                "w", dir=self.path.parent, delete=False
            ) as out:
                try:
                    json.dump(values, out)
                    out.flush()
                    os.replace(out.name, self.path)
                finally:
                    Path(out.name).unlink(missing_ok=True)
            self.restarting = True
        return True
