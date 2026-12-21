"""Start the right service for this container.

One image plays three parts. A cloud desktop and the dashboard are started by
the manager with their own entry points. This is what runs when a person
starts the image themselves: with the Docker socket and a /config folder it
is the manager of a single-container installation; otherwise it is the
dashboard of the older two-service layout.
"""

import os
import runpy
from pathlib import Path


def role():
    chosen = os.environ.get("ALLMACHINE_ROLE", "")
    if chosen in ("dashboard", "manager"):
        return chosen
    if Path("/var/run/docker.sock").is_socket() and Path("/config").is_dir():
        return "manager"
    return "dashboard"


if __name__ == "__main__":
    module = "container.manager" if role() == "manager" else "container.start"
    runpy.run_module(module, run_name="__main__")
