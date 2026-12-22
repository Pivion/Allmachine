#!/usr/bin/env python3
"""A Windows 11 virtual machine on Proxmox that installs itself, the same way every time.

    devvm.py build  [--out FOLDER] [--account NAME] [--computer NAME] [--key FILE ...]
    devvm.py create NAME --windows ISO --drivers ISO [--storage local] [--cores N] ...

`build` renders the answer file and the first sign-in script from this folder
into a small ISO. `create` uploads that ISO to Proxmox, creates the virtual
machine with `allmachine vm`, starts it and waits until it answers. Run both
in a cloud desktop that was given the Proxmox permissions create, power and
full control.

The rendered answer file and the ISO hold the Windows account's password.
They are written outside the repository, readable by you only.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
OUT = Path.home() / ".local/share/allmachine/windows-vm"
# Microsoft's published generic keys: they install an edition without activating it.
EDITIONS = {
    "Windows 11 Pro": "VK7JG-NPHTM-C97JM-9MPGT-3V66T",
    "Windows 11 Home": "YTMG3-N6DKC-DKB77-7M9GH-8HVX7",
}
DRIVERS = ("vioscsi", "viostor", "NetKVM")
KEY = re.compile(r"(ssh-(ed25519|rsa)|ecdsa-sha2-nistp(256|384|521)) [A-Za-z0-9+/=]{40,8000}( [ -~]{0,200})?")


def driver_paths():
    """Where the VirtIO drivers are on the driver CD, for every letter it may get."""
    lines = []
    for letter in "DEFGH":
        for name in DRIVERS:
            key = f"{letter}{name}"
            lines.append(
                f'        <PathAndCredentials wcm:action="add" wcm:keyValue="{key}">'
                f"<Path>{letter}:\\{name}\\w11\\amd64</Path></PathAndCredentials>"
            )
    return "\n".join(lines)


def render(values):
    """The answer file with every placeholder filled in, values escaped for XML."""
    text = (HERE / "autounattend.xml").read_text()
    text = text.replace("{{DRIVER_PATHS}}", driver_paths())
    for name, value in values.items():
        text = text.replace("{{" + name + "}}", escape(str(value)))
    left = re.findall(r"\{\{[A-Z_]+\}\}", text)
    if left:
        raise SystemExit("Unfilled placeholders in the answer file: " + ", ".join(left))
    return text


def checked(args):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,19}", args.account) or args.account.lower() in (
        "administrator",
        "guest",
    ):
        raise SystemExit("Choose an account name of letters, digits, hyphens or underscores.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,14}", args.computer):
        raise SystemExit("Choose a computer name of at most 15 letters, digits or hyphens.")
    if not args.product_key and args.edition not in EDITIONS:
        raise SystemExit(
            "For this edition give --product-key. Known editions: " + ", ".join(EDITIONS)
        )
    keys = []
    for path in args.key or [Path.home() / ".ssh/id_ed25519.pub"]:
        try:
            lines = Path(path).read_text().splitlines()
        except OSError as exc:
            raise SystemExit(f"Cannot read the public key {path}: {exc.strerror}") from None
        for line in lines:
            if line.strip():
                if not KEY.fullmatch(line.strip()):
                    raise SystemExit(f"{path} is not a public SSH key. Never give a private key.")
                keys.append(line.strip())
    if not keys:
        raise SystemExit("Give at least one public SSH key with --key.")
    return keys


def build(args):
    keys = checked(args)
    tool = shutil.which("xorriso")
    if not tool:
        raise SystemExit("Install xorriso first: allmachine software install xorriso")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    out.chmod(0o700)
    secret = out / "password"
    if not secret.exists():
        # Made once and kept, so a rebuilt ISO matches a machine installed earlier.
        fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as file:
            file.write(secrets.token_urlsafe(18) + "\n")
    password = secret.read_text().strip()
    answers = render(
        dict(
            ACCOUNT=args.account,
            PASSWORD=password,
            COMPUTER=args.computer,
            EDITION=args.edition,
            PRODUCT_KEY=args.product_key or EDITIONS[args.edition],
            TIMEZONE=args.timezone,
            KEYBOARD=args.keyboard,
        )
    )
    image = out / "allmachine-unattend.iso"
    old = os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(dir=out) as folder:
            root = Path(folder)
            (root / "autounattend.xml").write_text(answers)
            shutil.copy(HERE / "allmachine-setup.ps1", root / "allmachine-setup.ps1")
            (root / "authorized_keys").write_text("\n".join(keys) + "\n")
            subprocess.run(
                [tool, "-as", "mkisofs", "-quiet", "-J", "-r", "-V", "ALLMACHINE", "-o", str(image), str(root)],
                check=True,
            )  # fmt: skip
    finally:
        os.umask(old)
    image.chmod(0o600)
    print(f"Built {image} ({image.stat().st_size // 1024} KB)")
    print(f"Account {args.account}, computer {args.computer}, {len(keys)} SSH key(s).")
    print(f"The account's password is in {secret}. It is not needed for SSH.")
    return image


def vm(*words, host=None, text=False):
    """Run allmachine vm and return its JSON reply."""
    command = ["allmachine", "vm", *(["--host", host] if host else []), *([] if text else ["--json"]), *words]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit((done.stderr or done.stdout).strip()[:800])
    return done.stdout if text else json.loads(done.stdout)


def create(args):
    image = Path(args.out) / "allmachine-unattend.iso"
    if not image.exists():
        raise SystemExit("Build the answer ISO first: devvm.py build")
    name = f"allmachine-unattend-{args.name}.iso"
    print("Uploading the answer ISO to", args.storage)
    uploaded = vm("upload", str(image), "--storage", args.storage, "--name", name, host=args.host)
    print("Creating", args.name)
    made = vm(
        "create", args.name, "--iso", args.windows, "--ostype", "win11",
        "--drivers", args.drivers, "--unattend", uploaded["image"],
        "--cores", str(args.cores), "--memory", str(args.memory), "--disk", str(args.disk),
        "--no-start", host=args.host,
    )  # fmt: skip
    guest, node = made["id"], made["node"]
    vm("start", str(guest), host=args.host)
    # The Windows CD asks for a key press before it boots. Nobody is there to
    # give one, so it is sent for the first seconds.
    for _ in range(15):
        vm("api", "PUT", f"/nodes/{node}/qemu/{guest}/sendkey", "key=ret", host=args.host)
        time.sleep(1)
    print(f"Guest {guest} is installing Windows. This takes 15 to 30 minutes.")
    deadline = time.monotonic() + args.wait * 60
    while time.monotonic() < deadline:
        time.sleep(30)
        found = vm("info", str(guest), host=args.host).get("addresses") or []
        address = next((a for a in found if "." in a and not a.startswith("169.254.")), None)
        if address:
            print(f"Windows is up at {address}. Sign in with: ssh {args.account}@{address}")
            return 0
    print(
        "Windows did not report an address in time. Look at the guest's console in Proxmox; "
        "C:\\allmachine-setup.log inside it says how far the setup got."
    )
    return 1


def parser():
    top = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    top.add_argument("--out", default=str(OUT), help="Folder for the ISO and the password")
    sub = top.add_subparsers(dest="action", required=True)
    p = sub.add_parser("build", help="Render the answer file and make the ISO")
    p.add_argument("--account", default="dev", help="Local administrator to create")
    p.add_argument("--computer", default="windows-dev")
    p.add_argument("--edition", default="Windows 11 Pro", help="Image name inside the Windows ISO")
    p.add_argument("--product-key", help="Instead of the generic key of a known edition")
    p.add_argument("--timezone", default="UTC", help="A Windows time zone name")
    p.add_argument("--keyboard", default="en-US")
    p.add_argument("--key", action="append", type=Path, help="Public SSH key file (default ~/.ssh/id_ed25519.pub)")
    p = sub.add_parser("create", help="Upload the ISO, create the virtual machine and wait for it")
    p.add_argument("name", help="Host name of the new virtual machine")
    p.add_argument("--windows", required=True, help="The Windows ISO, such as local:iso/Win11.iso")
    p.add_argument("--drivers", required=True, help="The virtio-win ISO, such as local:iso/virtio-win.iso")
    p.add_argument("--storage", default="local", help="Storage to upload the answer ISO to")
    p.add_argument("--host", help="Proxmox host, where this desktop may use several")
    p.add_argument("--account", default="dev", help="The account the ISO was built with")
    p.add_argument("--cores", type=int, default=4)
    p.add_argument("--memory", type=int, default=8192, help="In megabytes")
    p.add_argument("--disk", type=int, default=80, help="In gigabytes")
    p.add_argument("--wait", type=int, default=45, help="Minutes to wait for Windows to come up")
    return top


def main():
    args = parser().parse_args()
    if args.action == "build":
        build(args)
        return 0
    return create(args)


if __name__ == "__main__":
    sys.exit(main())
