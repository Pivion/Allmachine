"""Unprivileged SFTP subsystem. Only the already-open storage directory is passed in.

On Linux the folder arrives as an open directory and every request is
resolved from it, one name at a time, without following links. Windows has no
such way of opening files, so there the folder arrives as a path and a
request is held inside it differently: names Windows would read as something
else are refused, no link or junction is passed through, and where an opened
file really lives is checked on its handle before it is used.
"""

import errno
import os
import stat
import struct
import sys
import threading
from contextlib import contextmanager
from functools import wraps

from paramiko import SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface
from paramiko.message import Message
from paramiko.sftp import (
    CMD_EXTENDED,
    CMD_INIT,
    CMD_OPEN,
    CMD_OPENDIR,
    CMD_VERSION,
    SFTP_FAILURE,
    SFTP_OK,
    SFTP_OP_UNSUPPORTED,
)

WINDOWS = os.name == "nt"
DIRECTORY = 0 if WINDOWS else os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
LIMIT = 256 * 1024
PERSONAL = __name__ == "__main__" and sys.argv[2:] == ["personal"]


# The server's mark that a folder is a chosen project location (see storage.py).
# People sharing or mounting the folder neither see it nor can remove it.
HIDDEN = ".allmachine-location"


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}") as info:
        return next(line for line in info if line.startswith("mnt_id:"))


def within_folder(parent, child):
    if PERSONAL and mount_id(parent) != mount_id(child):
        raise PermissionError(errno.EACCES, "Nested mount")


def operation(fn):
    @wraps(fn)
    def request(*args):
        try:
            result = fn(*args)
            return SFTP_OK if result is None else result
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno)

    return request


def permitted(info):
    return stat.S_ISDIR(info.st_mode) or (
        stat.S_ISREG(info.st_mode) and (not PERSONAL or info.st_nlink == 1)
    )


def attributes(info, name=None):
    if not permitted(info):
        raise PermissionError(errno.EACCES, "Unsupported file")
    return SFTPAttributes.from_stat(info, name)


def update(fd, attr):
    if attr.st_uid is not None or attr.st_gid is not None:
        return SFTP_OP_UNSUPPORTED
    if attr.st_size is not None:
        os.ftruncate(fd, attr.st_size)
    if attr.st_mode is not None:
        os.fchmod(fd, attr.st_mode & (0o700 if PERSONAL else 0o777))
    if attr.st_atime is not None:
        os.utime(fd, (attr.st_atime, attr.st_mtime))


class File(SFTPHandle):
    def __init__(self, fd):
        super().__init__()
        self.fd = fd

    def close(self):
        os.close(self.fd)

    @operation
    def read(self, offset, length):
        return os.pread(self.fd, min(length, LIMIT), offset)

    @operation
    def write(self, offset, data):
        while data:
            written = os.pwrite(self.fd, data, offset)
            if not written:
                return SFTP_FAILURE
            offset += written
            data = data[written:]

    @operation
    def stat(self):
        return attributes(os.fstat(self.fd))

    @operation
    def chattr(self, attr):
        return update(self.fd, attr)


class Folder(SFTPServerInterface):
    def __init__(self, server, root):
        super().__init__(server)
        self.root = root

    @contextmanager
    def parent(self, path):
        parts = [s for s in path.split("/") if s and s != "."]
        if (
            ".." in parts
            or HIDDEN in parts
            or len(parts) > 256
            or len(path) > 4096
            or "\0" in path
        ):
            raise PermissionError(errno.EACCES, "Invalid path")
        fd = os.dup(self.root)
        try:
            for part in parts[:-1]:
                child = os.open(part, DIRECTORY, dir_fd=fd)
                try:
                    within_folder(fd, child)
                except BaseException:
                    os.close(child)
                    raise
                os.close(fd)
                fd = child
            yield fd, parts[-1] if parts else "."
        finally:
            os.close(fd)

    @operation
    def list_folder(self, path):
        with self.parent(path) as (parent, name):
            fd = os.open(name, DIRECTORY, dir_fd=parent)
        try:
            within_folder(self.root, fd)
            result = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        entry.name.encode("utf-8")
                    except (FileNotFoundError, UnicodeError):
                        continue
                    if permitted(info) and entry.name != HIDDEN:
                        result.append(attributes(info, entry.name))
            return result
        finally:
            os.close(fd)

    @operation
    def stat(self, path):
        with self.parent(path) as (parent, name):
            return attributes(os.stat(name, dir_fd=parent, follow_symlinks=False))

    lstat = stat

    @staticmethod
    def created(parent, fd, mode):
        if PERSONAL:
            os.fchmod(fd, mode & 0o700)
            return
        # Keep new project files editable by the desktop's shared project group.
        gid = os.fstat(parent).st_gid
        if gid in os.getgroups() and os.fstat(fd).st_gid != gid:
            os.fchown(fd, -1, gid)
        os.fchmod(fd, mode & 0o777)

    @operation
    def open(self, path, flags, attr):
        with self.parent(path) as (parent, name):
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
            mode = (attr.st_mode if attr.st_mode is not None else 0o664) & 0o777
            new = False
            if flags & os.O_CREAT:
                try:
                    fd = os.open(name, flags | os.O_EXCL, 0o600, dir_fd=parent)
                    new = True
                except FileExistsError:
                    if flags & os.O_EXCL:
                        raise
            if not new:
                if not stat.S_ISREG(
                    os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
                ):
                    raise PermissionError(errno.EACCES, "Unsupported file")
                fd = os.open(name, flags & ~(os.O_CREAT | os.O_TRUNC), dir_fd=parent)
            try:
                within_folder(parent, fd)
                attributes(os.fstat(fd))
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise PermissionError(errno.EACCES, "Unsupported file")
                if not new and flags & os.O_TRUNC:
                    os.ftruncate(fd, 0)
                if new:
                    self.created(
                        parent, fd, mode | (0o020 if mode & 0o240 == 0o240 else 0)
                    )
                return File(fd)
            except BaseException:
                os.close(fd)
                raise

    @operation
    def chattr(self, path, attr):
        with self.parent(path) as (parent, name):
            if name == ".":
                raise PermissionError(errno.EACCES, "Cannot change storage root")
            flags = os.O_WRONLY if attr.st_size is not None else os.O_RDONLY
            fd = os.open(
                name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=parent
            )
            try:
                within_folder(parent, fd)
                attributes(os.fstat(fd))
                return update(fd, attr)
            finally:
                os.close(fd)

    @operation
    def remove(self, path):
        with self.parent(path) as (parent, name):
            if PERSONAL:
                attributes(os.stat(name, dir_fd=parent, follow_symlinks=False))
            os.unlink(name, dir_fd=parent)

    @operation
    def rmdir(self, path):
        with self.parent(path) as (parent, name):
            os.rmdir(name, dir_fd=parent)

    @operation
    def mkdir(self, path, attr):
        with self.parent(path) as (parent, name):
            os.mkdir(name, 0o700, dir_fd=parent)
            fd = os.open(name, DIRECTORY, dir_fd=parent)
            try:
                mode = attr.st_mode if attr.st_mode is not None else 0o775
                within_folder(parent, fd)
                self.created(parent, fd, mode | (0o020 if mode & 0o250 == 0o250 else 0))
            finally:
                os.close(fd)

    @operation
    def rename(self, old, new, replace=False):
        with self.parent(old) as (src, a), self.parent(new) as (dst, b):
            if PERSONAL:
                attributes(os.stat(a, dir_fd=src, follow_symlinks=False))
                if replace:
                    try:
                        attributes(os.stat(b, dir_fd=dst, follow_symlinks=False))
                    except FileNotFoundError:
                        pass
            if not replace:
                try:
                    os.stat(b, dir_fd=dst, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    return SFTP_FAILURE
            os.rename(a, b, src_dir_fd=src, dst_dir_fd=dst)

    def posix_rename(self, old, new):
        return self.rename(old, new, True)


# Names Windows gives to devices, whatever folder they are asked for in.
DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}  # fmt: skip
LINK = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: a symlink, a junction, a cloud placeholder.


def windows_name(part):
    """Whether Windows reads this name as exactly one plain file or folder name."""
    return bool(
        part
        and part not in (".", "..")
        and part != HIDDEN
        and len(part) <= 255
        # A colon names another stream of a file, a backslash another folder.
        and not any(c in part for c in '<>:"|?*\\/')
        and all(ord(c) >= 32 for c in part)
        # Windows drops trailing dots and spaces, so two names would be one file.
        and part == part.rstrip(" .")
        and part.split(".")[0].upper() not in DEVICES
    )


def final_path(fd):
    """Where an open file really is, after every link Windows followed to get there."""
    import ctypes
    import msvcrt

    kernel = ctypes.windll.kernel32
    kernel.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint]  # fmt: skip
    buffer = ctypes.create_unicode_buffer(32768)
    if not kernel.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buffer, 32768, 0):
        raise PermissionError(errno.EACCES, "Unknown location")
    return buffer.value


def open_shared(path, flags, *, new=False):
    """Open a file the way a reader expects from a shared folder.

    Python's own open forbids removing or renaming a file while it is open,
    which a folder mounted elsewhere does all the time: an editor saves by
    renaming over a file it still holds. This opens with that allowed, and
    never follows a link standing in the file's place.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]  # fmt: skip
    mode = flags & (os.O_RDONLY | os.O_WRONLY | os.O_RDWR)
    access = {os.O_RDONLY: 0x80000000, os.O_WRONLY: 0x40000000}.get(mode, 0xC0000000)
    handle = kernel.CreateFileW(
        "\\\\?\\" + path,
        access,
        0x7,  # Others may read, write and delete meanwhile.
        None,
        1 if new else 3,  # Only a new file, or only an existing one.
        0x80 | 0x00200000,  # A normal file; a link is opened as itself.
        None,
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return msvcrt.open_osfhandle(handle, os.O_BINARY | (flags & os.O_APPEND))


def replace_open(source, target):
    """Rename over a file that may be open elsewhere, as an editor's save does.

    The ordinary rename refuses when the file being replaced is open, even
    by someone who allows it to be deleted. Windows has a rename that
    behaves like the one on Linux; it is asked for by handle.
    """
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]  # fmt: skip
    kernel.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]  # fmt: skip
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    # DELETE access is what a rename needs; folders need the backup flag to open.
    handle = kernel.CreateFileW(
        "\\\\?\\" + source, 0x00010000, 0x7, None, 3, 0x02000000 | 0x00200000, None
    )
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # This call hands the name to the kernel as it is, which wants its
        # own spelling of a full path.
        name = "\\??\\" + target

        class Rename(ctypes.Structure):
            _fields_ = [
                ("flags", wintypes.DWORD),
                ("root", wintypes.HANDLE),
                ("length", wintypes.DWORD),
                ("name", ctypes.c_wchar * (len(name) + 1)),
            ]

        # 1 replaces an existing file, 2 asks for the Linux-like behaviour.
        # The length is in bytes, two for every character.
        info = Rename(0x1 | 0x2, None, len(name) * 2, name)
        if not kernel.SetFileInformationByHandle(handle, 22, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def plain(value):
    """A path as Windows compares paths: one spelling, one case."""
    value = os.path.normcase(os.path.normpath(value))
    return value[4:] if value.startswith("\\\\?\\") else value


class WindowsFile(SFTPHandle):
    def __init__(self, fd):
        super().__init__()
        self.fd = fd
        # One position per open file here, so reads and writes take turns.
        self.turn = threading.Lock()

    def close(self):
        os.close(self.fd)

    @operation
    def read(self, offset, length):
        with self.turn:
            os.lseek(self.fd, offset, os.SEEK_SET)
            return os.read(self.fd, min(length, LIMIT))

    @operation
    def write(self, offset, data):
        with self.turn:
            os.lseek(self.fd, offset, os.SEEK_SET)
            while data:
                written = os.write(self.fd, data)
                if not written:
                    return SFTP_FAILURE
                data = data[written:]

    @operation
    def stat(self):
        return attributes(os.fstat(self.fd))

    @operation
    def chattr(self, attr):
        if attr.st_uid is not None or attr.st_gid is not None:
            return SFTP_OP_UNSUPPORTED
        if attr.st_size is not None:
            os.ftruncate(self.fd, attr.st_size)
        # Modes mean nothing here, and times are set by name, below.


class WindowsFolder(SFTPServerInterface):
    """The same folder service where files are reached by path."""

    def __init__(self, server, root):
        super().__init__(server)
        self.root = plain(os.path.realpath(root))

    def locate(self, path):
        """The full path of a request, refused unless it stays in the folder."""
        parts = [s for s in path.split("/") if s and s != "."]
        if len(parts) > 256 or len(path) > 4096 or not all(windows_name(p) for p in parts):
            raise PermissionError(errno.EACCES, "Invalid path")
        full = self.root
        for index, part in enumerate(parts):
            full = os.path.join(full, part)
            try:
                info = os.lstat(full)
            except FileNotFoundError:
                if index < len(parts) - 1:
                    raise
                break
            if info.st_file_attributes & LINK:
                raise PermissionError(errno.EACCES, "Links are not followed")
            if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "Not a folder")
        return full, bool(parts)

    def inside(self, where):
        where = plain(where)
        if where != self.root and not where.startswith(self.root.rstrip("\\") + "\\"):
            raise PermissionError(errno.EACCES, "Outside the shared folder")

    @operation
    def list_folder(self, path):
        full, _ = self.locate(path)
        # Checked again as Windows resolves it, in case a folder on the way
        # was swapped for a link after the look above.
        self.inside(os.path.realpath(full))
        result = []
        with os.scandir(full) as entries:
            for entry in entries:
                try:
                    # Asked by name: a folder listing on Windows leaves out
                    # how many names a file has, which the rule below needs.
                    info = os.lstat(entry.path)
                    entry.name.encode("utf-8")
                except (OSError, UnicodeError):
                    continue
                if info.st_file_attributes & LINK or not windows_name(entry.name):
                    continue
                if permitted(info):
                    result.append(attributes(info, entry.name))
        return result

    @operation
    def stat(self, path):
        full, _ = self.locate(path)
        return attributes(os.lstat(full))

    lstat = stat

    @operation
    def open(self, path, flags, attr):
        full, named = self.locate(path)
        if not named:
            raise PermissionError(errno.EACCES, "Unsupported file")
        new = False
        if flags & os.O_CREAT:
            try:
                fd = open_shared(full, flags, new=True)
                new = True
            except FileExistsError:
                if flags & os.O_EXCL:
                    raise
        if not new:
            if not stat.S_ISREG(os.lstat(full).st_mode):
                raise PermissionError(errno.EACCES, "Unsupported file")
            fd = open_shared(full, flags)
        try:
            self.inside(final_path(fd))
            attributes(os.fstat(fd))
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise PermissionError(errno.EACCES, "Unsupported file")
            if not new and flags & os.O_TRUNC:
                os.ftruncate(fd, 0)
            return WindowsFile(fd)
        except BaseException:
            os.close(fd)
            raise

    @operation
    def chattr(self, path, attr):
        full, named = self.locate(path)
        if not named:
            raise PermissionError(errno.EACCES, "Cannot change storage root")
        if attr.st_uid is not None or attr.st_gid is not None:
            return SFTP_OP_UNSUPPORTED
        attributes(os.lstat(full))
        self.inside(os.path.realpath(full))
        if attr.st_size is not None:
            os.truncate(full, attr.st_size)
        if attr.st_atime is not None:
            os.utime(full, (attr.st_atime, attr.st_mtime))

    @operation
    def remove(self, path):
        full, named = self.locate(path)
        info = os.lstat(full)
        if not named or not stat.S_ISREG(info.st_mode):
            raise PermissionError(errno.EACCES, "Unsupported file")
        attributes(info)
        os.unlink(full)

    @operation
    def rmdir(self, path):
        full, named = self.locate(path)
        if not named:
            raise PermissionError(errno.EACCES, "Cannot remove storage root")
        os.rmdir(full)

    @operation
    def mkdir(self, path, attr):
        full, named = self.locate(path)
        if not named:
            raise FileExistsError(errno.EEXIST, "Exists")
        os.mkdir(full)

    @operation
    def rename(self, old, new, replace=False):
        source, a = self.locate(old)
        target, b = self.locate(new)
        if not a or not b:
            raise PermissionError(errno.EACCES, "Cannot move storage root")
        attributes(os.lstat(source))
        if os.path.lexists(target):
            if not replace:
                return SFTP_FAILURE
            attributes(os.lstat(target))
            try:
                replace_open(source, target)
            except OSError:
                # A file system without that rename: the ordinary one, which
                # fails only while the replaced file is open.
                os.replace(source, target)
        else:
            os.rename(source, target)

    def posix_rename(self, old, new):
        return self.rename(old, new, True)


class Stdio:
    """Paramiko channel surface for a single authenticated binary pipe."""

    def get_transport(self):
        return self

    def get_log_channel(self):
        return "allmachine"

    def get_hexdump(self):
        return False

    def get_name(self):
        return "share"

    def recv(self, n):
        return os.read(0, min(n, 65536))

    def send(self, data):
        return os.write(1, data)


class Subsystem(SFTPServer):
    def _read_packet(self):
        (length,) = struct.unpack(">I", self._read_all(4))
        if not 1 <= length <= LIMIT:
            raise EOFError
        packet = self._read_all(length)
        return packet[0], packet[1:]

    def _send_server_version(self):
        kind, data = self._read_packet()
        if kind != CMD_INIT or data[:4] != struct.pack(">I", 3):
            raise EOFError
        message = Message()
        message.add_int(3)
        message.add_string("posix-rename@openssh.com")
        message.add_string("1")
        self._send_packet(CMD_VERSION, message)

    def _process(self, kind, number, msg):
        if (
            kind in (CMD_OPEN, CMD_OPENDIR)
            and len(self.file_table) + len(self.folder_table) >= 256
        ):
            return self._send_status(number, SFTP_FAILURE)
        if kind == CMD_EXTENDED:
            if msg.get_text() != "posix-rename@openssh.com":
                return self._send_status(number, SFTP_OP_UNSUPPORTED)
            msg.rewind()
            msg.get_int()
        return super()._process(kind, number, msg)


if __name__ == "__main__":
    channel = Stdio()
    if WINDOWS:
        import msvcrt

        # Bytes as they are: no translation of line endings on the pipes.
        msvcrt.setmode(0, os.O_BINARY)
        msvcrt.setmode(1, os.O_BINARY)
        server = Subsystem(channel, "sftp", None, WindowsFolder, sys.argv[1])
    else:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        server = Subsystem(channel, "sftp", None, Folder, int(sys.argv[1]))
    os.write(1, b"ready\n")
    try:
        server.start_subsystem("sftp", channel, channel)
    except (BrokenPipeError, EOFError):
        pass
