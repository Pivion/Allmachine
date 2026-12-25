"""Files that travel with a command: sent along to the computer, and brought back.

A command's arguments and output are small and kept with the job. A document or
a scan is neither, so it goes beside them: whoever starts the command puts the
file here in pieces, the computer fetches it with its own key for that one job,
and what the command wrote takes the same way back. Nothing here is kept: an
input goes when the computer has it or the job is over, a result an hour after
it was last used, and all of it when the dashboard starts.
"""

import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from .common import PIECE, job_file_name

EACH = 200 * 1024 * 1024  # bytes of one file
OWN = 400 * 1024 * 1024  # bytes one app, or all desktops together, may have here
ALL = 1024 * 1024 * 1024
MANY = 16  # files with one command, each way
FILES = 1000  # files one owner may have here, however small
SPARE = 512 * 1024 * 1024  # bytes that stay free on the disk
KEEP = 3600


class Full(ValueError):
    """There is no room for this now."""


class JobFiles:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.RLock()
        self.files = {}  # key: owner, size, used, done
        self.jobs = {}  # job ID: owner, machine, send, names, back, begun, ended
        # What an earlier run left belongs to jobs nobody can fetch it for any more.
        shutil.rmtree(self.folder, ignore_errors=True)

    def path(self, key):
        return self.folder / key

    def drop(self, key):
        if self.files.pop(key, None):
            self.path(key).unlink(missing_ok=True)

    def sweep(self):
        now = time.monotonic()
        with self.lock:
            for key, item in list(self.files.items()):
                if now - item["used"] > KEEP:
                    self.drop(key)
            for job, item in list(self.jobs.items()):
                if item["ended"] and now - item["ended"] > KEEP and not any(
                    key in self.files for key in item["back"].values()
                ):
                    del self.jobs[job]

    def add(self, owner, data, key=None, at=None, quota=None):
        """One piece of a file: the first makes it, the others name it and go to its end.

        quota: whose allowance it takes, if not the owner's. What a computer
        brings back takes its own, so that it cannot use up everybody else's.
        """
        quota = quota or owner
        if not isinstance(data, bytes) or len(data) > 2 * PIECE:
            raise ValueError("Send a file in pieces of at most 1 MB.")
        with self.lock:
            self.sweep()
            if key is None:
                key = "f" + secrets.token_hex(16)
                item = dict(owner=owner, quota=quota, size=0, used=time.monotonic(), done=False)
            else:
                item = self.files.get(key) if isinstance(key, str) else None
                if not item or item["owner"] != owner or item["done"]:
                    raise ValueError("There is no such file to add to. Start again.")
            if at is not None and at != item["size"]:
                # A piece that is here already, sent again after a lost answer.
                if at + len(data) == item["size"]:
                    return dict(file=key, size=item["size"])
                raise ValueError("A piece of the file is missing.")
            if key not in self.files and sum(f["quota"] == quota for f in self.files.values()) >= FILES:
                raise Full("Too many files are on their way. Try again later.")
            mine = sum(f["size"] for f in self.files.values() if f["quota"] == quota)
            every = sum(f["size"] for f in self.files.values())
            if item["size"] + len(data) > EACH:
                raise ValueError(f"A file can have at most {EACH // 1024 ** 2} MB.")
            # The computers together leave room for what is sent to them.
            back = sum(f["size"] for f in self.files.values() if f["quota"].startswith("computer "))
            full = quota.startswith("computer ") and back + len(data) > ALL - OWN
            if full or mine + len(data) > OWN or every + len(data) > ALL:
                raise Full("Too many files are on their way. Try again later.")
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if shutil.disk_usage(self.folder).free < SPARE + len(data):
                raise Full("The server has too little free space for this file.")
            self.files[key] = item
            with self.path(key).open("ab") as target:
                self.path(key).chmod(0o600)
                target.truncate(item["size"])
                target.write(data)
            item["size"] += len(data)
            item["used"] = time.monotonic()
            return dict(file=key, size=item["size"])

    def piece(self, key, at):
        """(bytes, size of the whole) from one place on."""
        with self.lock:
            item = self.files.get(key)
            if not item:
                raise ValueError("The file is not here any more.")
            if type(at) is not int or not 0 <= at <= item["size"]:
                raise ValueError("Ask for a place inside the file.")
            item["used"] = time.monotonic()
            with self.path(key).open("rb") as source:
                source.seek(at)
                return source.read(PIECE), item["size"]

    # With a command

    def plan(self, owner, send, back):
        """What a command wants to have along and bring back, checked. None for neither."""
        send, back = send or {}, back or []
        if (
            not isinstance(send, dict)
            or not isinstance(back, list)
            or max(len(send), len(back)) > MANY
            or not all(job_file_name(name) for name in [*send, *back])
            or len({name.lower() for name in send}) != len(send)
            or len({name.lower() for name in back}) != len(back)
        ):
            raise ValueError(f"Name up to {MANY} files to send and to bring back, without folders.")
        with self.lock:
            for key in send.values():
                item = self.files.get(key) if isinstance(key, str) else None
                if not item or item["owner"] != owner:
                    raise ValueError("A file to send is not here any more. Send it again.")
            if not send and not back:
                return None
            for key in send.values():
                self.files[key].update(done=True, used=time.monotonic())
        return dict(owner=owner, send=dict(send), names=list(back), back={}, begun=False, ended=None)

    def attach(self, job, machine, plan):
        with self.lock:
            self.jobs[job] = dict(plan, machine=machine)

    def told(self, job):
        """What the computer is told of the files of its job."""
        with self.lock:
            item = self.jobs.get(job)
            if not item:
                return {}
            if any(key not in self.files for key in item["send"].values()):
                return None
            item["begun"] = True
            return dict(
                files=[dict(name=name, size=self.files[key]["size"]) for name, key in item["send"].items()],
                returns=item["names"],
            )

    def end(self, job):
        """The command is over: what was sent along is not needed any more."""
        with self.lock:
            item = self.jobs.get(job)
            if item and not item["ended"]:
                item["ended"] = time.monotonic()
                for key in item["send"].values():
                    self.drop(key)
                for key in item["back"].values():
                    if not self.files.get(key, {}).get("done"):
                        self.drop(key)

    def end_all(self, machine, keep=()):
        """The computer has none of the jobs it began any more, but those to keep. Waiting ones stay."""
        with self.lock:
            for job, item in list(self.jobs.items()):
                if item["machine"] == machine and item["begun"] and job not in keep:
                    self.end(job)

    def forget(self, owner):
        with self.lock:
            for key, item in list(self.files.items()):
                if item["owner"] == owner:
                    self.drop(key)

    # The computer's side. The caller has checked its key and that the job runs there.

    def given(self, job, machine, number, at):
        with self.lock:
            item = self.jobs.get(job)
            if not item or item["machine"] != machine or item["ended"] or not 0 <= number < len(item["send"]):
                raise ValueError("This job has no such file.")
            return self.piece(list(item["send"].values())[number], at)

    def taken(self, job, machine, number, at, data, last):
        with self.lock:
            item = self.jobs.get(job)
            if not item or item["machine"] != machine or item["ended"] or not 0 <= number < len(item["names"]):
                raise ValueError("This job brings back no such file.")
            name = item["names"][number]
            key = item["back"].get(name)
            if key and self.files.get(key, {}).get("done"):
                return
            if not key and at:
                raise ValueError("A piece of the file is missing.")
            key = self.add(item["owner"], data, key, at, "computer " + machine)["file"]
            item["back"][name] = key
            self.files[key]["done"] = last

    # The side that started it

    def results(self, job, owner):
        """Names and sizes of what has come back in full."""
        with self.lock:
            item = self.jobs.get(job) if type(job) is int else None
            if not item or item["owner"] != owner:
                return {}
            return {
                name: self.files[key]["size"]
                for name, key in item["back"].items()
                if self.files.get(key, {}).get("done")
            }

    def result(self, job, owner, name, at):
        with self.lock:
            if not isinstance(name, str) or name not in self.results(job, owner):
                raise ValueError("The command brought back no such file, or it is gone after an hour.")
            return self.piece(self.jobs[job]["back"][name], at)


def number(value, most=2**53):
    """A whole number from the address of a request."""
    if not re.fullmatch("[0-9]{1,16}", value or "") or int(value) > most:
        raise ValueError("Expected a number.")
    return int(value)
