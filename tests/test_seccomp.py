"""The system calls a cloud desktop may use."""

import json
import unittest
from pathlib import Path

PROFILE = Path(__file__).resolve().parents[1] / "deploy/chromium-seccomp.json"
# Older than openat2 and not allowed. io_uring has had many flaws in the kernel, and
# what goes through it is not seen by this list. Docker's own profile leaves it out too.
BETWEEN = "pidfd_send_signal io_uring_setup io_uring_enter io_uring_register open_tree move_mount fsopen fsconfig fsmount fspick pidfd_open clone3 close_range".split()


class Profile(unittest.TestCase):
    def rules(self, name):
        """What applies to a desktop, which has none of the special capabilities."""
        rules = json.loads(PROFILE.read_text())["syscalls"]
        return [r for r in rules if name in r["names"] and not (r.get("includes") or {}).get("caps")]

    def test_tar_can_unpack_folders(self):
        self.assertEqual([(r["action"], r["args"]) for r in self.rules("openat2")], [("SCMP_ACT_ALLOW", [])])

    def test_what_is_older_than_the_newest_known_call_still_counts_as_missing(self):
        # Docker answers "no such call" only for calls newer than any the profile
        # names, and "forbidden" for the rest. Told that clone3 is forbidden, no
        # program could start a thread any more.
        for name in BETWEEN:
            self.assertEqual([(r["action"], r.get("errnoRet")) for r in self.rules(name)], [("SCMP_ACT_ERRNO", 38)], name)
