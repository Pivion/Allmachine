"""Short-lived, folder-specific admission to a binary SFTP stream over WSS."""

import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.websockets import WebSocketDisconnect

from .common import label
from .machine_folders import CLOSED, Publication, Publications

DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


class Shares:
    def __init__(self, sites, storage, accounts, machines):
        self.sites = sites
        self.storage = storage
        self.accounts = accounts
        self.publications = Publications(self, machines)
        self.pending = {}
        self.active = 0

    def permitted(self, user):
        return self.sites.permits("client_access", user) and self.sites.permits(
            "share_access", user
        )

    def identity(self, item):
        # A renamed, replaced or moved share needs a new local approval.
        data = [self.storage.roots.get(item["kind"])] + [
            item[k] for k in ("name", "kind", "folder", "source", "filesystem")
        ]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()

    def location(self, identity):
        return next(
            (x for x in self.storage.locations if self.identity(x) == identity), None
        )

    def ticket(self, site, user, sid, body, *, publish=False):
        if not site.secure or not self.permitted(user):
            raise HTTPException(
                403, "Folder access requires an approved account over HTTPS."
            )
        target = body.get("origin")
        allowed = [site.origin]
        if self.sites.direct and self.sites.network["lan_enabled"]:
            allowed.append(self.sites.direct.origin)
        if target not in allowed:
            raise HTTPException(403, "Unexpected folder destination.")
        if publish:
            identity = self.publications.grant(user, body)
        else:
            identity = body.get("share")
            if not isinstance(identity, str) or not (
                self.location(identity) or identity in self.publications.online
            ):
                raise HTTPException(403, "Refresh the list of shared folders.")
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        if len(self.pending) >= 128:
            raise HTTPException(429, "Wait a few seconds before connecting again.")
        ticket = secrets.token_urlsafe(32)
        self.pending[ticket] = (now + 20, target, sid, identity)
        return {"ticket": ticket}

    def open_root(self, item):
        # Use the same mount and source checks as the dashboard. Pin each
        # directory without following links, including the configured subpath.
        path, _, _ = self.storage.resolve(item)
        fd = os.open("/", DIR)
        try:
            for part in path.parts[1:]:
                if not label(part):
                    raise ValueError("Invalid storage location")
                next_fd = os.open(part, DIR, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            if not os.path.samestat(os.fstat(fd), path.stat(follow_symlinks=False)):
                raise ValueError("Storage changed")
            return fd
        except BaseException:
            os.close(fd)
            raise

    async def tunnel(self, ws):
        site = self.sites.resolve(ws)
        if (
            not site
            or not site.secure
            or ws.headers.getlist("origin") != [site.origin]
            or self.active >= 32
        ):
            await ws.close(code=1008)
            return
        counted = False
        process = None
        tasks = []
        try:
            await ws.accept()
            first = await asyncio.wait_for(ws.receive(), timeout=6)
            key = first.get("text") or ""
            grant = self.pending.pop(key, None) if len(key) <= 64 else None
            if not grant:
                return
            expires, origin, sid, identity = grant
            if expires <= time.monotonic() or origin != site.origin or self.active >= 32:
                return
            # Only who brought a ticket takes one of the places.
            self.active += 1
            counted = True

            if isinstance(identity, Publication):

                async def authorized():
                    user = await run_in_threadpool(
                        self.accounts.user, sid, launcher=True
                    )
                    return (
                        self.permitted(user)
                        and self.sites.resolve(ws) == site
                        and self.publications.registered(identity)
                        and (
                            not identity.desktop
                            or self.sites.permits("desktop_access", user)
                        )
                    )

                if await authorized():
                    await self.publications.publish(ws, identity, authorized)
                return
            pub = self.publications.online.get(identity)

            async def allowed():
                user = await run_in_threadpool(self.accounts.user, sid, launcher=True)
                return (
                    self.permitted(user)
                    and self.sites.resolve(ws) == site
                    and (
                        pub
                        if pub and pub in self.publications.listings()
                        else self.location(identity)
                    )
                )

            item = await allowed()
            if not item:
                return
            if pub:
                await self.publications.relay(pub, ws, allowed)
                return
            root = await run_in_threadpool(self.open_root, item)
            try:
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("share_fs.py")),
                    str(root),
                    pass_fds=(root,),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    cwd="/",
                    env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                    umask=0o002,
                )
            finally:
                os.close(root)
            if (
                await asyncio.wait_for(process.stdout.readline(), timeout=10)
                != b"ready\n"
            ):
                return
            await ws.send_text("ready")

            async def upload():
                while True:
                    msg = await ws.receive()
                    packet = msg.get("bytes")
                    if not packet or len(packet) > 65536:
                        return
                    process.stdin.write(packet)
                    await process.stdin.drain()

            async def download():
                while data := await process.stdout.read(65536):
                    await ws.send_bytes(data)

            async def check():
                while True:
                    await asyncio.sleep(3)
                    if not await allowed():
                        return

            tasks = [asyncio.create_task(fn()) for fn in (upload, download, check)]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (HTTPException, *CLOSED, KeyError, RecursionError):
            pass
        finally:
            self.active -= counted
            for task in tasks:
                task.cancel()
            if process and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 2)
                except TimeoutError:
                    process.kill()
                    await process.wait()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await ws.close(code=1008)
            except (RuntimeError, WebSocketDisconnect, OSError):
                pass
