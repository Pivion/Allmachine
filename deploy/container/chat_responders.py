#!/usr/bin/python3 -I
"""Keeps this desktop's chat responders running as its settings say.

An administrator sets them for the desktop in the dashboard: a name, the
command it starts when the name is mentioned in the chat, the groups, and who
besides people may trigger it. This service asks for that list now and then
and starts, restarts or stops `allmachine chat respond` to match, so a change
takes effect without recreating the desktop. It decides nothing itself.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SOCKET = "/opt/allmachine/workspace/agent.sock"
TOOL = "/usr/local/bin/allmachine-chat"
EVERY = 15
RETRY = 30


def wanted(path=SOCKET):
    """The enabled responders, by name. None when the server cannot be asked."""
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(10)
            conn.connect(path)
            request = dict(
                action="chat", op="responders", desktop_id=os.environ.get("DESKTOP_ID", "main")
            )
            conn.sendall(json.dumps(request).encode() + b"\n")
            reply = json.loads(conn.makefile("rb").read())
        return {item["name"]: item for item in reply["responders"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def command(item, tool=TOOL):
    args = [tool, "respond", "--as", item["name"], "--run", item["run"]]
    args += ["--max-per-hour", str(item["max_per_hour"])]
    for group in item["groups"]:
        args += ["--group", group]
    for who in item["allow"]:
        args += ["--allow", who]
    if item.get("notes") is False:
        args.append("--no-notes")
    return args


def stop(process):
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            process.terminate()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)


def reconcile(running, target, start, now):
    """Stop what is no longer wanted or changed, start what is missing."""
    for name, (process, item, _) in list(running.items()):
        if target.get(name) != item:
            stop(process)
            del running[name]
    for name, item in target.items():
        known = running.get(name)
        if known and known[0].poll() is None:
            continue
        # One that ended by itself is tried again, but not in a tight loop.
        if known and now - known[2] < RETRY:
            continue
        running[name] = (start(item), item, now)


def main(path=SOCKET, tool=TOOL, rounds=None, sleep=time.sleep):
    home = Path.home()
    folder = home / "Projects" if (home / "Projects").is_dir() else home
    logs = home / ".local/state/allmachine"
    logs.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, PATH=f"{home}/.local/bin:" + os.environ.get("PATH", ""))
    # This service has no screen, but an agent's app is opened on the desktop's.
    environment["DISPLAY"] = environment.get("DISPLAY") or ":20"

    def start(item):
        log = open(logs / f"responder-{item['name']}.log", "ab")  # noqa: SIM115
        try:
            return subprocess.Popen(
                command(item, tool), cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
        finally:
            log.close()

    running = {}
    try:
        while rounds is None or rounds > 0:
            target = wanted(path)
            if target is not None:
                reconcile(running, target, start, time.monotonic())
            if rounds is not None:
                rounds -= 1
            sleep(EVERY)
    finally:
        for process, _, _ in running.values():
            stop(process)
    return running


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    main()
