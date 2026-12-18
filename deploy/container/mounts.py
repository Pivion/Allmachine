"""Mount a pre-authorized outbound folder stream for the desktop, inside the container."""

import ctypes
import os
import re
import socket
import struct
import subprocess
import threading
from contextlib import suppress
from pathlib import Path

from allmachine.client import mount_info
from allmachine.common import label

SOCKET = Path("/run/allmachine-folders.sock")
ROOT = Path("/opt/allmachine/machine-folders")
libc = ctypes.CDLL(None, use_errno=True)
limit = threading.BoundedSemaphore(16)


def mount(peer):
    # The dashboard sends a display label, never a path, executable or mount flags.
    name = b""
    peer.settimeout(8)
    while len(name) <= 240:
        byte = peer.recv(1)
        if not byte:
            return
        if byte == b"\n":
            break
        name += byte
    title = name.decode("utf-8")
    if (
        len(name) > 240
        or not label(title)
        or not re.fullmatch(r".+ · [a-z0-9][a-z0-9_-]{0,47}", title)
    ):
        return
    peer.settimeout(None)
    target = ROOT / title
    target.mkdir(mode=0o000)
    attached = False
    try:
        # Only this small helper invokes mount(2). Neither SSHFS nor the agent
        # desktop needs capabilities. The kernel restricts access to uid 1000.
        fd = os.open("/dev/fuse", os.O_RDWR)
        try:
            options = f"fd={fd},rootmode=40000,user_id=1000,group_id=1000".encode()
            if (
                libc.mount(b"allmachine", bytes(target), b"fuse.sshfs", 6, options) != 0
            ):  # MS_NOSUID | MS_NODEV
                raise OSError(ctypes.get_errno(), "Cannot mount desktop folder")
            attached = True
            proc = subprocess.Popen(
                [
                    "/usr/bin/sshfs",
                    "-f",
                    "-o",
                    "passive,uid=1000,gid=1000,dir_cache=no,sshfs_sync",
                    ":/",
                    f"/dev/fd/{fd}",
                ],
                stdin=peer,
                stdout=peer,
                pass_fds=(fd,),
                user=1000,
                group=1000,
                extra_groups=[],
                cwd="/",
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                umask=0o077,
            )
        finally:
            os.close(fd)
        proc.wait()
    finally:
        if attached:
            libc.umount2(bytes(target), 2)  # MNT_DETACH
        with suppress(OSError):
            target.rmdir()


def handle(peer):
    with peer:
        try:
            mount(peer)
        except (OSError, ValueError) as error:
            print("Desktop folder disconnected", type(error).__name__, flush=True)
        finally:
            limit.release()


def serve():
    ROOT.mkdir(mode=0o755, exist_ok=True)
    info = ROOT.stat()
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise SystemExit("Use a dedicated root-owned directory for machine mounts.")
    # Clean up only empty mount points left on an abrupt container shutdown.
    for path in ROOT.iterdir():
        if not label(path.name) or " · " not in path.name:
            continue
        if mount_info(path) == ("fuse.sshfs", "allmachine"):
            libc.umount2(bytes(path), 2)
        if path.stat(follow_symlinks=False).st_mode & 0o777 == 0:
            with suppress(OSError):
                path.rmdir()
    with socket.socket(socket.AF_UNIX) as server:
        SOCKET.unlink(missing_ok=True)
        server.bind(str(SOCKET))
        SOCKET.chmod(0o600)
        os.chown(SOCKET, 19001, 19001)
        server.listen(16)
        while True:
            peer, _ = server.accept()
            _, uid, _ = struct.unpack(
                "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            if uid != 19001 or not limit.acquire(blocking=False):
                peer.close()
                continue
            threading.Thread(target=handle, args=(peer,), daemon=True).start()


if __name__ == "__main__":
    serve()
