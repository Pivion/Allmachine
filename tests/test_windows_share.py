"""Sharing a folder from a Windows PC: nothing a reader asks for leaves the folder.

The name rules are checked everywhere. The file server itself only exists on
Windows, so those tests run there: they start the real helper process and
talk to it as a reader's sshfs would.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from allmachine import share_fs

WINDOWS = os.name == "nt"


class Names(unittest.TestCase):
    def test_only_names_windows_reads_one_way_are_accepted(self):
        for good in ("notes.txt", "My Project", ".gitignore", "a.b.c", "über", "x" * 255):
            self.assertTrue(share_fs.windows_name(good), good)
        for bad in (
            "", ".", "..", share_fs.HIDDEN,
            "file.txt:secret",  # another stream of the same file
            "a\\b", "a/b",  # another folder
            "trailing.", "trailing ",  # Windows drops these: two names, one file
            "CON", "nul.txt", "COM1", "lpt9.log",  # devices, in any folder
            "what?", "star*", 'quo"te', "pipe|", "<x>", "tab\tname", "x" * 256,
        ):  # fmt: skip
            self.assertFalse(share_fs.windows_name(bad), repr(bad))

    def test_paths_are_compared_the_way_windows_compares_them(self):
        if WINDOWS:
            self.assertEqual(share_fs.plain("\\\\?\\C:\\Users\\Dev\\Share"), share_fs.plain("c:/users/dev/share"))


class Pipe:
    """What paramiko needs to talk SFTP over a helper's pipes."""

    def __init__(self, proc):
        self.proc = proc

    def get_transport(self):
        return self

    def get_log_channel(self):
        return "test"

    def get_hexdump(self):
        return False

    def get_name(self):
        return "test"

    def settimeout(self, value):
        pass

    def recv(self, count):
        return self.proc.stdout.read(count) if count else b""

    def send(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()
        return len(data)

    def close(self):
        pass


@unittest.skipUnless(WINDOWS, "The Windows file server runs on Windows")
class WindowsServer(unittest.TestCase):
    def setUp(self):
        from paramiko import SFTPClient

        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(os.path.realpath(base.name))
        self.root = self.base / "Shared"
        self.root.mkdir()
        (self.base / "outside.txt").write_text("private")
        (self.root / "project").mkdir()
        (self.root / "project" / "notes.txt").write_text("hello")
        (self.root / share_fs.HIDDEN).write_text("marker")
        self.proc = subprocess.Popen(
            [sys.executable, "-I", share_fs.__file__, str(self.root), "personal"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )  # fmt: skip
        self.addCleanup(self.stop)
        self.assertEqual(self.proc.stdout.readline(), b"ready\n")
        self.sftp = SFTPClient(Pipe(self.proc))

    def stop(self):
        self.proc.kill()
        self.proc.wait()
        self.proc.stdin.close()
        self.proc.stdout.close()

    def test_ordinary_work_in_the_folder(self):
        sftp = self.sftp
        # The server's own marker file is never shown.
        self.assertEqual(sftp.listdir("."), ["project"])
        self.assertEqual(sftp.listdir("project"), ["notes.txt"])
        with sftp.open("project/notes.txt", "r") as f:
            self.assertEqual(f.read(), b"hello")
        with sftp.open("project/new.bin", "w") as f:
            f.write(b"line one\r\nline two\n" * 1000)
        # Bytes arrive as they were sent: no line ending is rewritten.
        self.assertEqual((self.root / "project" / "new.bin").read_bytes(), b"line one\r\nline two\n" * 1000)
        self.assertEqual(sftp.stat("project/new.bin").st_size, 19000)
        with sftp.open("project/new.bin", "r+") as f:
            f.seek(5)
            f.write(b"ONE")
            f.seek(0)
            self.assertEqual(f.read(8), b"line ONE")
        sftp.truncate("project/new.bin", 4)
        self.assertEqual((self.root / "project" / "new.bin").read_bytes(), b"line")
        sftp.mkdir("project/sub")
        sftp.rename("project/new.bin", "project/sub/moved.bin")
        sftp.posix_rename("project/notes.txt", "project/sub/moved.bin")
        self.assertEqual((self.root / "project" / "sub" / "moved.bin").read_text(), "hello")
        sftp.remove("project/sub/moved.bin")
        sftp.rmdir("project/sub")
        self.assertEqual(sftp.listdir("project"), [])

    def test_a_file_can_be_replaced_or_removed_while_someone_has_it_open(self):
        sftp = self.sftp
        held = sftp.open("project/notes.txt", "r")
        # An editor saves by writing beside the file and renaming over it.
        with sftp.open("project/notes.tmp", "w") as f:
            f.write(b"saved")
        sftp.posix_rename("project/notes.tmp", "project/notes.txt")
        self.assertEqual((self.root / "project" / "notes.txt").read_text(), "saved")
        again = sftp.open("project/notes.txt", "r")
        sftp.remove("project/notes.txt")
        held.close()
        again.close()
        self.assertFalse((self.root / "project" / "notes.txt").exists())

    def test_nothing_reaches_outside_the_folder(self):
        sftp = self.sftp
        outside = self.base / "outside.txt"
        for path in (
            "../outside.txt",
            "project/../../outside.txt",
            "..",
            str(outside),
            str(outside).replace("\\", "/"),
            "project\\..\\..\\outside.txt",
            share_fs.HIDDEN,
            "project/notes.txt:stream",
            "CON",
            "project/nul",
        ):
            for attempt in (sftp.stat, lambda p: sftp.open(p, "r"), lambda p: sftp.open(p, "w")):
                with self.assertRaises(OSError, msg=path):
                    attempt(path)
        self.assertEqual(outside.read_text(), "private")
        with self.assertRaises(OSError):
            sftp.rename("project/notes.txt", "../stolen.txt")
        with self.assertRaises(OSError):
            sftp.rmdir(".")
        with self.assertRaises(OSError):
            sftp.symlink("project/notes.txt", "project/link")
        self.assertTrue((self.root / "project" / "notes.txt").exists())

    def test_a_junction_out_of_the_folder_is_not_followed_or_shown(self):
        target = self.base / "Elsewhere"
        target.mkdir()
        (target / "secret.txt").write_text("secret")
        made = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(self.root / "project" / "door"), str(target)],
            capture_output=True,
        )
        self.assertEqual(made.returncode, 0, made.stderr)
        sftp = self.sftp
        self.assertEqual(sftp.listdir("project"), ["notes.txt"])
        for attempt in (
            lambda: sftp.listdir("project/door"),
            lambda: sftp.stat("project/door/secret.txt"),
            lambda: sftp.open("project/door/secret.txt", "r"),
            lambda: sftp.open("project/door/new.txt", "w"),
            lambda: sftp.remove("project/door/secret.txt"),
        ):
            with self.assertRaises(OSError):
                attempt()
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["secret.txt"])

    def test_a_file_with_a_second_name_elsewhere_is_left_alone(self):
        # A hard link makes one file appear in two places. Changing it here
        # would change it there, so a personal share does not offer it.
        os.link(self.base / "outside.txt", self.root / "project" / "twin.txt")
        self.assertEqual(self.sftp.listdir("project"), ["notes.txt"])
        with self.assertRaises(OSError):
            self.sftp.open("project/twin.txt", "w")
        self.assertEqual((self.base / "outside.txt").read_text(), "private")


@unittest.skipUnless(WINDOWS, "Approved parents on Windows are checked on Windows")
class ApprovedParents(unittest.TestCase):
    def test_only_plain_subfolders_of_the_approved_parent_are_accepted(self):
        from unittest.mock import patch

        from allmachine import client

        # Under the profile's Documents: temporary folders live in AppData,
        # which is never shared.
        base = Path.home() / "Documents" / ("allmachine-test-" + os.urandom(4).hex())
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))
        root = base / "Work"
        (root / "team" / "project").mkdir(parents=True)
        outside = base / "Private"
        outside.mkdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "door"), str(outside)], capture_output=True, check=True)
        parent = dict(path=str(root), directory=client.local_folder(root))
        path, directory = client.child_directory(parent, "team/project")
        self.assertEqual(path, root / "team" / "project")
        self.assertEqual(directory, client.local_folder(root / "team" / "project"))
        for bad in ("door", "missing", "team/../team", "team/project:stream", "team/project."):
            with self.assertRaises((ValueError, OSError), msg=bad):
                client.child_directory(parent, bad)
        # A parent swapped for another folder is no longer the approved one.
        with patch.dict(parent, directory=[1, 2]), self.assertRaises(ValueError):
            client.child_directory(parent, "team")


if __name__ == "__main__":
    unittest.main()
