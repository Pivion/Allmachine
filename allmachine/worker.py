"""A Linux worker only initiates outbound connections. Commands stay on the worker."""

import json
import os
import platform
import secrets
import shutil
import signal
import ssl
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from .common import PROTOCOL, PROTOCOL_HEADER, label, projects, web_url


def system_details():
    from .updates import VERSION

    try:
        system = platform.freedesktop_os_release()["PRETTY_NAME"]
    except (OSError, KeyError):
        system = platform.system()
    return dict(
        os=system[:120],
        architecture=platform.machine(),
        cpus=os.cpu_count() or 1,
        version=VERSION,
        session=session_type(),
    )


def session_type():
    """How this client runs: in a Wayland or Xorg session, or with no display."""
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "headless"


class Resources:
    """CPU, memory and system disk usage, as whole percentages."""

    def __init__(self):
        self.previous = None
        self.last = 0
        self.sample = {}

    def read(self):
        if time.monotonic() - self.last < 1:
            return dict(self.sample)
        data = {}
        try:
            values = list(
                map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9])
            )
            total, idle = sum(values), sum(values[3:5])
            if self.previous and total > self.previous[0]:
                data["cpu"] = max(
                    0,
                    min(
                        100,
                        round(
                            100
                            * (
                                1
                                - (idle - self.previous[1]) / (total - self.previous[0])
                            )
                        ),
                    ),
                )
            self.previous = total, idle
            mem = {
                line.split(":")[0]: int(line.split()[1])
                for line in Path("/proc/meminfo").read_text().splitlines()
                if line.startswith(("MemTotal:", "MemAvailable:"))
            }
            data["memory"] = round(100 * (1 - mem["MemAvailable"] / mem["MemTotal"]))
            disk = shutil.disk_usage("/")
            data["disk"] = round(100 * disk.used / disk.total)
        except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
            pass
        self.last = time.monotonic()
        self.sample = data
        return dict(data)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def tick(url, token, body, certificate=None):
    request = Request(
        url + "/api/worker",
        json.dumps(body, ensure_ascii=False).encode(),
        {
            "Content-Type": "application/json",
            "User-Agent": "Allmachine-Worker (Linux)",
            PROTOCOL_HEADER: str(PROTOCOL),
            "Authorization": "Bearer " + token,
        },
    )
    handlers = [NoRedirect()]
    if certificate:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=certificate)
        handlers += [ProxyHandler({}), HTTPSHandler(context=context)]
    with build_opener(*handlers).open(request, timeout=8) as response:
        return json.load(response)


def run_job(config, job, output, *, demo=False, exit_codes=None, cancel=None):
    """Keep only a bounded tail, independent of dashboard availability."""
    try:
        args = job.get("argv")
        if (
            not config.get("work_session")
            or job.get("work_session") != config["work_session"]
            or not isinstance(args, list)
            or not 1 <= len(args) <= 256
            or any(not isinstance(s, str) or "\0" in s for s in args)
            or not args[0]
            or len(json.dumps(args)) > 24000
        ):
            raise ValueError("This client did not enable agent commands.")
        location = job.get("location")
        if location is not None:
            if (
                not isinstance(location, dict)
                or not label(location.get("folder"))
                or not callable(config.get("mount_share"))
                or not callable(config.get("available_shares"))
                or location.get("share") not in config["available_shares"]()
            ):
                raise ValueError(
                    "The requested project share is not available on this PC."
                )
            place = config["mount_share"](location["share"])
            if place.get("kind") == "local":
                from .client import local_folder

                if local_folder(place["root"]) != place["publication"]["directory"]:
                    raise ValueError("The local project folder has changed.")
            cwd = projects(place, demo=place.get("kind") == "local")[location["folder"]]
        else:
            cwd = (
                projects(config, demo=demo)[job["project"]]
                if job["project"]
                else Path.home()
            )
        if cancel and cancel.is_set():
            raise ValueError("Job stopped before launch.")
        proc = subprocess.Popen(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={
                k: v
                for k, v in os.environ.items()
                if k
                in (
                    "PATH",
                    "HOME",
                    "LANG",
                    "USER",
                    "XDG_CACHE_HOME",
                    "XDG_RUNTIME_DIR",
                    "DISPLAY",
                    "WAYLAND_DISPLAY",
                    "XAUTHORITY",
                    "DBUS_SESSION_BUS_ADDRESS",
                )
            },
        )
        timed_out = threading.Event()

        def kill():
            timed_out.set()
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        finished = threading.Event()
        if cancel:

            def watch():
                while not finished.wait(0.2):
                    if cancel.is_set():
                        try:
                            os.killpg(proc.pid, signal.SIGTERM)
                            if not finished.wait(5):
                                os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        return

            threading.Thread(target=watch, daemon=True).start()
        limit = config.get("timeout", 1800)
        timer = threading.Timer(limit, kill) if limit != 0 else None
        if timer is not None:
            timer.start()
        try:
            with proc.stdout:
                while data := proc.stdout.read1(2048):
                    output.append(data)
            code = proc.wait()
        finally:
            finished.set()
            if timer is not None:
                timer.cancel()
        if exit_codes is not None:
            exit_codes.append(code)
        if cancel and cancel.is_set():
            output.append(b"\nCanceled by request.")
            return False
        if timed_out.is_set():
            output.append(b"\nTime limit reached")
            return False
        return code == 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        output.append(str(error).encode())
        return False


def serve(config, *, demo=False, stop=None, notify=None):
    config = dict(config)
    config.pop("work_session", None)
    if config.get("agent_work") is True and not demo:
        config["work_session"] = secrets.token_hex(24)
    url = web_url(config["url"], origin=True, demo=demo)
    if not label(config["machine"]) or len(config["token"]) < 32:
        raise ValueError("Check the machine ID and key")
    stop = stop or threading.Event()
    resources = Resources()
    details = system_details()
    job = None
    thread = None
    result = []
    exit_codes = []
    cancel = None
    output = deque(maxlen=32)

    def publish(text):
        if notify:
            notify(text)

    while not stop.is_set() or job:
        try:
            names = projects(config, demo=demo) if config.get("root") else {}
            offered = {p: [] for p in names}
            mounted = bool(config.get("root"))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print("Storage unavailable:", exc, flush=True)
            offered = {}
            mounted = False
        if stop.is_set() and not job:
            break
        body = dict(
            machine=config["machine"],
            projects=offered,
            mounted=mounted,
            monitoring=not bool(config.get("root")),
        )
        if config.get("work_session") and not stop.is_set():
            body["work_session"] = config["work_session"]
            if callable(config.get("available_shares")):
                body["shares"] = config["available_shares"]()
        if config.get("metrics", True):
            body["metrics"] = resources.read()
            body["system"] = details
            if mounted and label(config.get("name")):
                body["folder"] = config["name"]
        if job:
            status = (
                "running" if thread.is_alive() else ("success" if result else "failed")
            )
            tail = b"".join(output.copy())[-8192:].decode(errors="replace")
            body["report"] = dict(id=job["id"], status=status, log=tail)
            if exit_codes and status != "running":
                body["report"]["exit_code"] = exit_codes[0]
        try:
            reply = tick(url, config["token"], body, config.get("certificate"))
        except (OSError, ValueError) as exc:
            publish("Cannot connect · " + str(exc))
            print("Coordinator unavailable:", exc, flush=True)
            if stop.is_set():
                if not thread or not thread.is_alive():
                    break
                thread.join(1)
            else:
                stop.wait(0.5 if demo else 5)
            continue
        publish(
            "Online · Agents can run commands"
            if config.get("work_session")
            else "Online · Agent commands off"
            if not config.get("root")
            else ("Connected" if mounted else "Storage unavailable")
        )
        if job and cancel and reply.get("stop_job") == job["id"]:
            cancel.set()
        if job and status != "running":
            job = None
        elif not job and reply.get("job"):
            job = reply["job"]
            if stop.is_set():
                try:
                    tick(
                        url,
                        config["token"],
                        dict(
                            body,
                            report=dict(
                                id=job["id"],
                                status="failed",
                                log="The client stopped before launch.",
                            ),
                        ),
                        config.get("certificate"),
                    )
                except (OSError, ValueError):
                    pass
                break
            cancel = threading.Event()
            result.clear()
            exit_codes.clear()
            output.clear()

            def execute(job=job, cancel=cancel):
                if run_job(
                    config, job, output, demo=demo, exit_codes=exit_codes, cancel=cancel
                ):
                    result.append(True)

            thread = threading.Thread(target=execute)
            thread.start()
        if job:
            publish(
                "Running · "
                + (job["project"] or "Home")
                + " · "
                + job.get("task", "Agent command")
            )
        if stop.is_set() and job:
            thread.join(1)
        else:
            stop.wait(0.5 if demo else 3)

    if config.get("work_session") or (not demo and not config.get("root")):
        try:
            tick(
                url,
                config["token"],
                dict(
                    machine=config["machine"],
                    projects={},
                    mounted=False,
                    monitoring=True,
                    stopped=True,
                ),
                config.get("certificate"),
            )
        except (OSError, ValueError):
            pass
