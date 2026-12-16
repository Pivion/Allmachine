"""Generate private config files once. Never print keys or overwrite an existing file."""

import argparse
import os
import re
import secrets
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(
        description="Generate Allmachine deployment settings"
    )
    parser.add_argument(
        "--dashboard", required=True, help="Dashboard hostname, without scheme"
    )
    parser.add_argument(
        "--desktop", required=True, help="Selkies hostname, without scheme"
    )
    parser.add_argument("--source", required=True, help="Exact findmnt NFS source")
    args = parser.parse_args()
    if not all(
        re.fullmatch(r"[a-zA-Z0-9.-]+", x) for x in (args.dashboard, args.desktop)
    ):
        parser.error("Use hostnames only")
    if args.desktop == args.dashboard or not re.fullmatch(
        r"[a-zA-Z0-9_.-]+:/[a-zA-Z0-9_./-]+", args.source
    ):
        parser.error(
            "Use distinct names and an NFS source like truenas.lan:/mnt/tank/projects"
        )
    os.umask(0o077)
    here = Path(__file__).resolve().parent
    private = here.parent / "local"
    private.mkdir(exist_ok=True)
    (here.parent / "state").mkdir(exist_ok=True)
    changes = {
        "work.example.com": args.dashboard,
        "agents.example.com": args.desktop,
        "truenas.lan:/mnt/tank/projects": args.source,
        "CHANGE_dashboard_key": secrets.token_urlsafe(36),
        "CHANGE_desktop_token": secrets.token_urlsafe(36),
        "CHANGE_vm_token": secrets.token_urlsafe(36),
    }

    def template(name):
        text = (here / (name + ".example.toml")).read_text()
        if name == "worker":
            text = text.split("# Only tasks")[0] + "[tasks]" + chr(10)
        return re.sub("|".join(map(re.escape, changes)), lambda m: changes[m[0]], text)

    worker = template("worker")
    files = {
        "server.toml": template("server"),
        "client.toml": template("client"),
        "worker.toml": worker,
        "vm.toml": worker.replace('machine = "desktop"', 'machine = "vm"').replace(
            changes["CHANGE_desktop_token"], changes["CHANGE_vm_token"]
        ),
        "desktop.env": f"""SELKIES_ENABLE_HTTPS=false
SELKIES_BASIC_AUTH_USER=ubuntu
SELKIES_BASIC_AUTH_PASSWORD={secrets.token_urlsafe(36)}
PASSWD={secrets.token_urlsafe(36)}
""",
    }
    if any((private / f).exists() for f in files):
        parser.error("Configuration already exists. Edit local files in place.")
    for name, text in files.items():
        with (private / name).open("x") as f:
            f.write(text)
    print("Created private settings under local/ with no job commands enabled.")


if __name__ == "__main__":
    main()
