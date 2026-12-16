"""Run in the isolated test image with dbus-run-session. No display is connected."""

import os
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
ROOT = "/org/freedesktop/portal/desktop"


class Portal(dbus.service.Object):
    def __init__(self, bus):
        super().__init__(bus, ROOT)
        self.bus = bus
        self.finished = threading.Event()
        self.previous = None
        self.restored = []
        self.persist = True

    def reply(self, sender, options, data):
        client = sender[1:].replace(".", "_")
        path = f"{ROOT}/request/{client}/{options['handle_token']}"
        event = dbus.lowlevel.SignalMessage(
            path, "org.freedesktop.portal.Request", "Response"
        )
        event.append(0, data, signature="ua{sv}")
        self.bus.send_message(event)
        return path

    @dbus.service.method(REMOTE, "a{sv}", "o", sender_keyword="sender")
    def CreateSession(self, options, sender=None):
        return self.reply(sender, options, {"session_handle": ROOT + "/session/test"})

    @dbus.service.method(REMOTE, "oa{sv}", "o", sender_keyword="sender")
    def SelectDevices(self, session, options, sender=None):
        assert options["persist_mode"] == 2
        old = options.get("restore_token")
        assert old == self.previous
        self.restored.append(old is not None)
        return self.reply(sender, options, {})

    @dbus.service.method(CAST, "oa{sv}", "o", sender_keyword="sender")
    def SelectSources(self, session, options, sender=None):
        assert not options["multiple"]
        return self.reply(sender, options, {})

    @dbus.service.method(REMOTE, "osa{sv}", "o", sender_keyword="sender")
    def Start(self, session, parent, options, sender=None):
        result = {
            "devices": dbus.UInt32(3),
            "streams": dbus.Array([(42, {})], signature="(ua{sv})"),
        }
        if self.persist:
            self.previous = str(uuid.uuid4())
            result["restore_token"] = self.previous
        return self.reply(sender, options, result)

    @dbus.service.method(CAST, "oa{sv}", "h")
    def OpenPipeWireRemote(self, session, options):
        # The portal handoff is complete. Never open a real video source.
        self.finished.set()
        raise dbus.exceptions.DBusException("Test complete")


def connect(portal, state, viewers=1):
    address = str(state / "display")
    with subprocess.Popen(
        [
            "/helper/w0vncserver",
            "-rfbport",
            "-1",
            "-rfbunixpath",
            address,
            "-rfbunixmode",
            "0600",
            "-SecurityTypes",
            "None",
            "-RememberDisplayChoice=Always",
        ],
        env=dict(os.environ, HOME=str(state), XDG_STATE_HOME=str(state)),
        umask=0o077,
        stderr=subprocess.DEVNULL,  # OpenPipeWireRemote ends at the stub.
    ) as helper:
        try:
            for _ in range(viewers):
                portal.finished.clear()
                with socket.socket(socket.AF_UNIX) as viewer:
                    viewer.settimeout(4)
                    for _ in range(100):
                        assert helper.poll() is None
                        if Path(address).is_socket():
                            break
                        time.sleep(0.03)
                    viewer.connect(address)
                    assert viewer.recv(12, socket.MSG_WAITALL) == b"RFB 003.008\n"
                    viewer.sendall(b"RFB 003.008\n")
                    count = viewer.recv(1)[0]
                    assert b"\x01" in viewer.recv(count, socket.MSG_WAITALL)
                    viewer.sendall(b"\x01")
                    assert portal.finished.wait(5)
                    while viewer.recv(1024):
                        pass
        finally:
            helper.terminate()
            helper.wait(timeout=4)


def exercise(portal):
    with tempfile.TemporaryDirectory() as folder:
        state = Path(folder)
        portal.persist = False
        connect(portal, state)
        portal.persist = True
        connect(portal, state, viewers=2)
        connect(portal, state)
        connect(portal, state)
        assert portal.restored == [False, False, True, True, True]
        print(
            "Allow once prompted again. Always allow restored twice across helper restarts."
        )


if __name__ == "__main__":
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = dbus.service.BusName(
        "org.freedesktop.portal.Desktop", bus, do_not_queue=True
    )
    portal = Portal(bus)
    loop = GLib.MainLoop()
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(exercise, portal)
        job.add_done_callback(lambda _: GLib.idle_add(loop.quit))
        loop.run()
        job.result()
