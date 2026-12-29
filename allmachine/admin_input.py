"""Input for windows with administrator rights on a Windows computer.

Windows takes no input for such a window from the client, which has ordinary
rights. A helper with administrator rights on that computer hands it on
(deploy/windows/admin/helper.c). It cannot trust the client: every program of
the same user reads the client's files and key and can speak in its place. So
the helper takes only events signed here, with a key that never leaves the data
folder, and the client merely carries them.

Nothing is signed until an administrator asked for it, with their password, in
the viewer that is open. It ends with that viewer.
"""

import asyncio
import base64
import hashlib
import os
import struct
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

BEGIN, POINTER, KEY, END = 1, 2, 3, 4
# See helper.c, which reads it: "AMI1", kind, buttons, x, y, keysym, counter,
# tick, two zero bytes, session, computer.
EVENT = struct.Struct(">4sBBHHIQI2x16s16s")
SETUP = Path(__file__).resolve().parents[1] / "admin-input" / "setup.exe"
WAIT = 20  # seconds the computer may take to start its helper
LONGEST = 1024 * 1024 + 8
ENDED = {
    "1": "",
    "2": "Somebody stopped it at that computer.",
    "3": "It ended because it was not used.",
    "4": "The connection was too slow: input arrived late.",
    "5": "The helper refused an input.",
    "6": "The connection to the helper ended.",
    "7": "The helper could not go on.",
    "8": "The helper did not start.",
}


class Signer:
    """The dashboard's key for this. Made when it is first needed."""

    def __init__(self, folder):
        self.path = Path(folder) / "admin-input.key"
        self.made, self.making = None, threading.Lock()

    def key(self):
        with self.making:
            return self._key()

    def _key(self):
        if self.made is None:
            try:
                made = serialization.load_pem_private_key(self.path.read_bytes(), None)
            except FileNotFoundError:
                made = ec.generate_private_key(ec.SECP256R1())
                data = made.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
                # Never replaces one: the computers know only the first.
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
            self.made = made
        return self.made

    def public(self):
        """The public key as the helper keeps it: x and y, 64 bytes."""
        numbers = self.key().public_key().public_numbers()
        return numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")

    def fingerprint(self):
        """What a person compares, the same as the setup program shows."""
        text = hashlib.sha256(self.public()).hexdigest()[:32]
        return " ".join(text[i : i + 4] for i in range(0, 32, 4))

    def sign(self, data):
        r, s = decode_dss_signature(self.key().sign(data, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")


class Session:
    """Signs the input of one viewer for one run of one computer's helper."""

    def __init__(self, signer, machine, session):
        self.signer = signer
        self.machine = hashlib.sha256(machine.encode()).digest()[:16]
        self.session, self.counter, self.tick = session, 0, 0

    def event(self, kind, mask=0, x=0, y=0, keysym=0):
        self.counter += 1
        data = EVENT.pack(b"AMI1", kind, mask, x, y, keysym, self.counter, self.tick, self.session, self.machine)
        return "admin-event:" + base64.b64encode(data + self.signer.sign(data)).decode()


class Viewer:
    """Tells a viewer's messages apart, so that its input can be taken out.

    Whole messages only. One it does not know ends that for good: everything
    is passed on as it is then, and nothing can be signed.
    """

    def __init__(self):
        self.pending, self.greeting, self.lost = b"", [12, 1, 1], False

    def length(self):
        """How long the message at the start is, None when more is needed to tell."""
        if self.greeting:
            return self.greeting[0]
        data = self.pending
        fixed = {0: 20, 3: 10, 4: 8, 5: 6, 150: 10}.get(data[0])
        if fixed:
            return fixed
        if data[0] == 2:
            return 4 + 4 * int.from_bytes(data[2:4], "big") if len(data) >= 4 else None
        if data[0] == 6:
            return 8 + abs(int.from_bytes(data[4:8], "big", signed=True)) if len(data) >= 8 else None
        if data[0] == 248:
            return 9 + data[8] if len(data) >= 9 else None
        return 0

    def split(self, data):
        """The whole messages there are now."""
        if self.lost:
            return [data]
        self.pending += data
        found = []
        while self.pending:
            size = self.length()
            if size is None:
                break
            if not 0 < size <= LONGEST:
                self.lost = True
                found.append(self.pending)
                self.pending = b""
                break
            if len(self.pending) < size:
                break
            greeted = bool(self.greeting)
            if greeted:
                self.greeting.pop(0)
            found.append(self.pending[:size])
            self.pending = self.pending[size:]
        return found

    def input(self, message):
        """(kind, mask, x, y, keysym) of a key or pointer message, or None."""
        if self.greeting or self.lost:
            return None
        if message[0] == 4 and len(message) == 8:
            return KEY, int(bool(message[1])), 0, 0, int.from_bytes(message[4:8], "big")
        if message[0] == 5 and len(message) == 6:
            return POINTER, message[1], *struct.unpack(">HH", message[2:6]), 0
        return None


class Passage:
    """What goes from one viewer to one Windows computer, signed while that is on."""

    def __init__(self, signer, machine):
        self.signer, self.machine = signer, machine
        self.viewer = Viewer()
        self.asked = None  # when an administrator allowed it, until the helper answers
        self.session = None
        self.turn = asyncio.Lock()  # what is signed first has to be sent first

    def ask(self):
        if self.viewer.lost or self.viewer.greeting:
            raise ValueError("This viewer cannot do that. Reload the page.")
        self.asked = time.monotonic()

    def out(self, data):
        """The messages for the computer: bytes as they came, or signed texts."""
        found = []
        for message in self.viewer.split(data):
            event = self.session and self.viewer.input(message)
            found.append(self.session.event(*event) if event else message)
        return found

    def heard(self, text):
        """A text from the computer: (for the computer, for the viewer), each None or a text."""
        kind, _, value = text.partition(":")
        if kind == "admin-session":
            if self.session or not self.asked or time.monotonic() - self.asked > WAIT:
                return None, None  # Not asked for, or too late.
            self.asked = None
            if len(value) != 32:
                raise ValueError("Not a session.")
            self.session = Session(self.signer, self.machine, bytes.fromhex(value))
            return self.session.event(BEGIN), "admin-on"
        if kind == "admin-tick":
            if self.session and value.isascii() and value.isdigit() and len(value) < 11:
                self.session.tick = max(self.session.tick, min(int(value), 2**32 - 1))
            return None, None
        if kind == "admin-end" and value in ENDED:
            self.session = self.asked = None
            return None, "admin-off:" + value
        raise ValueError("Not a known text.")

    def stop(self):
        """The viewer has enough. The computer answers with admin-end."""
        return self.session.event(END) if self.session else None
