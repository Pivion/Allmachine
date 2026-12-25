#!/usr/bin/python3 -I
"""Starts the allmachine commands of a cloud desktop.

The server puts its current ones into the shared workspace folder, which this
desktop cannot write, so they are up to date without recreating the desktop.
Where there are none, such as in a desktop with a separate home, those of this
desktop's image run. ALLMACHINE_BUILTIN=1 asks for these, should a published
command be broken. Root only ever runs what is in the image.
"""

import os
import sys
from pathlib import Path

PUBLISHED = Path("/opt/allmachine/workspace/tools/current/deploy/container")
OWN = Path("/opt/allmachine/container")


def chosen(called, uid, environment):
    """The program behind the name this was called by, such as allmachine-vm."""
    name = (os.path.basename(called).removeprefix("allmachine").lstrip("-") or "agent") + ".py"
    if uid and environment.get("ALLMACHINE_BUILTIN") != "1" and (PUBLISHED / name).is_file():
        return PUBLISHED / name
    return OWN / name


if __name__ == "__main__":
    program = str(chosen(sys.argv[0], os.getuid(), os.environ))
    os.execv("/usr/bin/python3", ["/usr/bin/python3", "-I", program, *sys.argv[1:]])
