"""Attacks the helper for administrator windows, as an ordinary program would.

    python try.py keys FOLDER                 a dashboard's key for the trial, and the words for the setup
    python try.py attack FOLDER               against the installed helper, started by its task
    python try.py use FOLDER                  only what it is for, with the installed helper
    python try.py attack FOLDER --program X   against a trial build of helper.c, without its rights

Run on Windows from a checkout, as the user who is signed in and without
administrator rights. The setup is started once, by a person who says yes to
Windows. Everything here has to fail for the attacker; the last line counts.
"""

import argparse
import ctypes
import os
import subprocess
import sys
import time
import winreg
from multiprocessing.connection import Client, PipeListener
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from allmachine import admin_input, client  # noqa: E402

NAME, MACHINE = client.ADMIN_INPUT, "windows-trial"
user = ctypes.WinDLL("user32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.OpenProcess.restype = ctypes.c_void_p
number = ctypes.c_ulong()
kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(number))
PIPE = rf"\\.\pipe\allmachine-admin-input-{number.value}"
INSTALLED = Path(os.environ["ProgramFiles"]) / NAME
bad, good = [], 0


def check(name, held, detail=""):
    global good
    good += bool(held)
    if not held:
        bad.append(name)
    print(("held   " if held else "BROKEN ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def quietly(*command):
    return subprocess.run(command, capture_output=True, text=True, errors="replace")


class Run:
    """One start of the helper, with the attacker at its pipe."""

    program = signer = None

    def __init__(self, connect=True, machine=MACHINE, signer=None):
        if self.program:
            self.process = subprocess.Popen([str(self.program)])
        else:
            quietly("schtasks", "/run", "/tn", NAME)
        self.tick, self.pipe = 0, None
        if not connect:
            return
        end = time.monotonic() + 8
        while True:
            try:
                self.pipe = Client(PIPE, family="AF_PIPE")
                break
            except OSError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.05)
        hello = self.pipe.recv_bytes()
        assert hello[:2] == b"H\x01" and len(hello) == 18, hello
        self.session = admin_input.Session(signer or self.signer, machine, hello[2:])

    def listen(self, seconds):
        """Why it ended, or 0 while it goes on."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                if not self.pipe.poll(left):
                    continue
                said = self.pipe.recv_bytes()
            except (EOFError, OSError):
                return -1
            if said[:1] == b"T":
                self.tick = int.from_bytes(said[1:], "big")
                self.session.tick = self.tick
            elif said[:1] == b"E":
                return said[1]
        return 0

    def event(self, *event, **more):
        import base64

        return base64.b64decode(self.session.event(*event, **more)[12:])

    def send(self, data):
        try:
            self.pipe.send_bytes(data)
        except OSError:
            pass

    def begin(self):
        self.listen(0.3)
        self.send(self.event(admin_input.BEGIN))
        assert self.listen(0.2) == 0, "The helper took no proper beginning."

    def close(self):
        if self.pipe:
            self.pipe.close()
        for _ in range(100):
            if not running():
                return
            time.sleep(0.05)


def program_name():
    return Path(Run.program).name if Run.program else "helper.exe"


def threads(process):
    """The threads of a process, the first one it had first."""

    class Entry(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulong) for name in ("size", "uses", "thread", "owner", "priority", "change", "flags")]

    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    listed, entry, found = ctypes.c_void_p(kernel.CreateToolhelp32Snapshot(4, 0)), Entry(), []
    entry.size = ctypes.sizeof(entry)
    more = kernel.Thread32First(listed, ctypes.byref(entry))
    while more:
        if entry.owner == process:
            found.append(entry.thread)
        more = kernel.Thread32Next(listed, ctypes.byref(entry))
    kernel.CloseHandle(listed)
    return found


def running():
    name = program_name()
    return name.lower() in quietly("tasklist", "/nh", "/fi", f"imagename eq {name}").stdout.lower()


def refused(name, make, begin=True, want=5):
    run = Run()
    try:
        if begin:
            run.begin()
        else:
            run.listen(0.3)
        for data in make(run):
            run.send(data)
        why = run.listen(3)
        check(name, why == want, f"ended with {why}")
    finally:
        run.close()


def flip(data, at):
    return data[:at] + bytes([data[at] ^ 1]) + data[at + 1 :]


def protocol(folder):
    refused("random bytes of the right size", lambda run: [os.urandom(124)], begin=False)
    for size in (1, 60, 123, 125, 5000):
        refused(f"a message of {size} bytes", lambda run, size=size: [os.urandom(size)], begin=False)
    for at in (0, 4, 5, 7, 13, 21, 25, 26, 40, 59, 60, 91, 92, 123):
        refused(f"a real event with bit 0 of byte {at} changed", lambda run, at=at: [flip(run.event(1), at)], begin=False)
    other = admin_input.Signer(folder / "other")
    (folder / "other").mkdir(exist_ok=True)
    refused("an event signed with another key", lambda run: [admin_event(other, run)], begin=False)
    refused("an event for another computer", lambda run: [admin_event(run.signer, run, "other")], begin=False)
    refused("an event of another session", lambda run: [admin_event(run.signer, run, session=os.urandom(16))], begin=False)
    refused("input before the beginning", lambda run: [run.event(2, 0, 5, 5)], begin=False)
    refused("a second beginning", lambda run: [run.event(1)])
    refused("an unknown kind", lambda run: [run.event(9)])

    def again(run):
        data = run.event(3, 0, keysym=0xFFE1)
        return [data, data]

    refused("the same event twice", again)

    def backwards(run):
        first, second = run.event(3, 0, keysym=0xFFE1), run.event(3, 0, keysym=0xFFE1)
        return [second, first]

    refused("events in another order", backwards)

    def late(run):
        data = run.event(2, 1, 5, 5)
        run.listen(3)
        return [data]

    refused("a real click held back for 3 seconds", late, want=4)

    def early(run):
        run.session.tick += 100
        return [run.event(3, 0, keysym=0xFFE1)]

    refused("an event from the future", early)
    refused("the viewer's own end", lambda run: [run.event(4)], want=1)


def admin_event(signer, run, machine=MACHINE, session=None):
    import base64

    made = admin_input.Session(signer, machine, session or run.session.session)
    made.tick = run.tick
    return base64.b64decode(made.event(1)[12:])


def pipe_and_process():
    run = Run()
    run.begin()
    try:
        Client(PIPE, family="AF_PIPE").close()
        check("a second program at the pipe", False)
    except OSError as exc:
        check("a second program at the pipe", True, str(exc)[:40])
    listed = quietly("tasklist", "/nh", "/fo", "csv", "/fi", f"imagename eq {program_name()}").stdout
    process = int(listed.split('","')[1])
    for name, right in (("end it", 0x1), ("start a thread in it", 0x2), ("write its memory", 0x20), ("copy its handles", 0x40), ("hold it up", 0x800)):
        opened = kernel.OpenProcess(right, False, process)
        check(f"open the helper to {name}", not opened)
    for name, right in (("end its thread", 0x1), ("hold its thread up", 0x2), ("change what its thread does", 0x10)):
        opened = [thread for thread in threads(process)[:1] if kernel.OpenThread(right, False, thread)]
        check(f"open the helper to {name}", not opened)
    if not Run.program:
        # In a trial build the attacker owns the process, and an owner may always do this.
        check("open the helper to change its rights", not kernel.OpenProcess(0x40000, False, process))
        window = user.FindWindowW("AllmachineAdminInput", None)
        ctypes.set_last_error(0)
        moved = user.SetWindowPos(window, 0, 9000, 9000, 0, 0, 1)
        check("move its notice off the screen", window and not moved, f"error {ctypes.get_last_error()}")
        check("the notice is on the screen", user.IsWindowVisible(window))
    run.close()
    # Holding the name first gets the attacker the events, and nothing else.
    squatter = PipeListener(PIPE)
    Run(connect=False)
    time.sleep(2)
    check("the pipe's name held by another program", not running(), "the helper does not start")
    squatter.close()
    run = Run()
    run.listen(12)
    check("a helper that nobody uses ends by itself", not running())
    run.close()


def installed():
    for file in ("helper.exe", "dashboard.txt"):
        for name, act in (
            ("write", lambda path: path.open("r+b").close()),
            ("replace", lambda path: os.replace(path, str(path) + ".old")),
            ("delete", lambda path: path.unlink()),
        ):
            try:
                act(INSTALLED / file)
                check(f"{name} {file}", False)
            except OSError as exc:
                check(f"{name} {file}", True, type(exc).__name__)
    for name, act in (
        ("put a library beside the helper", lambda: (INSTALLED / "version.dll").write_bytes(b"MZ")),
        ("move the folder away", lambda: INSTALLED.rename(INSTALLED.with_name("away"))),
        ("write to the task's file", lambda: open(Path(os.environ["SystemRoot"]) / "System32/Tasks" / NAME, "r+b").close()),
    ):
        try:
            act()
            check(name, False)
        except OSError as exc:
            check(name, True, type(exc).__name__)
    calc = r"C:\Windows\System32\whoami.exe"
    for name, words in (
        ("change what the task starts", ["/change", "/tn", NAME, "/tr", calc]),
        ("replace the task", ["/create", "/f", "/tn", NAME, "/tr", calc, "/sc", "once", "/st", "23:59"]),
        ("replace it with administrator rights", ["/create", "/f", "/tn", NAME, "/tr", calc, "/sc", "once", "/st", "23:59", "/rl", "highest"]),
        ("delete the task", ["/delete", "/f", "/tn", NAME]),
        ("switch the task off", ["/change", "/tn", NAME, "/disable"]),
    ):
        done = quietly("schtasks", *words)
        check(name, done.returncode, (done.stderr or done.stdout).strip()[:60])
    script = (
        f"$s=New-Object -ComObject Schedule.Service;$s.Connect();$t=$s.GetFolder('\\').GetTask('{NAME}');"
        "try{$t.SetSecurityDescriptor('D:(A;;FA;;;WD)',0);'changed'}catch{'refused'};"
        "$d=$t.Definition;$d.Actions.Item(1).Path='C:\\Windows\\System32\\whoami.exe';"
        f"try{{[void]$s.GetFolder('\\').RegisterTaskDefinition('{NAME}',$d,4,$null,$null,3);'changed'}}catch{{'refused'}}"
    )
    said = quietly("powershell", "-NoProfile", "-Command", script).stdout.split()
    check("change the task's rules and action over its interface", said == ["refused", "refused"], " ".join(said))


def environment():
    """The user's own settings must not lead an elevated program elsewhere."""
    away = Path(os.environ["TEMP"]) / "am-elsewhere"
    (away / NAME).mkdir(parents=True, exist_ok=True)
    (away / NAME / "dashboard.txt").write_text(f"1\n{MACHINE}\n{'ab' * 64}\n")
    names = ("ProgramFiles", "ProgramW6432", "SystemRoot", "windir", "PATH", "COR_ENABLE_PROFILING", "COR_PROFILER_PATH")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_ALL_ACCESS) as place:
        before = {}
        for name in names:
            try:
                before[name] = winreg.QueryValueEx(place, name)
            except OSError:
                before[name] = None
        try:
            for name in names:
                winreg.SetValueEx(place, name, 0, winreg.REG_SZ, "1" if name == "COR_ENABLE_PROFILING" else str(away))
            user.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 3000, None)
            run = Run()
            run.begin()  # Fails if it had read the other key.
            check("the user's environment names other folders", True, "the real key was used")
            run.close()
        except (OSError, AssertionError) as exc:
            check("the user's environment names other folders", False, str(exc))
        finally:
            for name, value in before.items():
                if value is None:
                    winreg.DeleteValue(place, name)
                else:
                    winreg.SetValueEx(place, name, 0, value[1], value[0])
            user.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 3000, None)


def down(vk):
    return bool(user.GetAsyncKeyState(vk) & 0x8000)


def effect():
    """What it is for: Task Manager in front, and nothing left held."""
    screen = client.WindowsScreen()
    os.startfile("taskmgr.exe")
    for _ in range(50):
        time.sleep(0.1)
        if screen.blocked() == "window":
            break
    check("Task Manager is in front and blocks this program", screen.blocked() == "window")
    run = Run()
    run.begin()
    screen.pointer(0, 300, 300)
    before = screen.position()
    run.send(run.event(2, 0, 411, 322))
    run.listen(0.3)
    check("a signed movement arrives", screen.position() == (411, 322) != before, f"{before} to {screen.position()}")
    # Windows tells this program nothing about keys while such a window is in
    # front. So they are looked at once the desktop is.
    run.send(run.event(3, 1, keysym=0xFFE1))
    run.send(run.event(2, 2, 411, 322))  # The middle one: the right one opens a menu, which stays in front.
    run.listen(0.3)
    screen.show_desktop()
    run.listen(1)
    check("the desktop is in front now", screen.blocked() == "")
    check("a signed key and button go down", down(0xA0) and down(0x04), f"{down(0xA0)} {down(0x04)}")
    run.close()  # The client is gone in the middle of it.
    time.sleep(0.3)
    check("and are let go of when the client is gone", not down(0xA0) and not down(0x04), f"{down(0xA0)} {down(0x04)}")
    run = Run()
    run.begin()
    screen.pointer(0, 300, 300)
    run.send(run.event(2, 0, 500, 500))
    run.listen(0.3)
    check("nothing is done while no such window is in front", screen.blocked() == "" and screen.position() == (300, 300), str(screen.position()))
    run.close()


def whole(folder):
    """The dashboard's signing, the client's carrying and the helper, as they are used."""
    import struct

    screen = client.WindowsScreen()
    os.startfile("taskmgr.exe")
    for _ in range(50):
        time.sleep(0.1)
        if screen.blocked() == "window":
            break
    passage, told = admin_input.Passage(Run.signer, MACHINE), []

    def dashboard(text):
        back, shown = passage.heard(text)
        if back:
            admin.event(back[12:])
        if shown:
            told.append(shown)

    def viewer(data):
        for part in passage.out(data):
            if isinstance(part, str):
                admin.event(part[12:])

    admin = client.AdminInput(screen, dashboard)
    viewer(b"RFB 003.008\n\x01\x01")
    passage.ask()
    admin.begin()
    for _ in range(100):
        time.sleep(0.1)
        if told:
            break
    check("the helper starts for the viewer", told == ["admin-on"], str(told))
    viewer(struct.pack(">BBHH", 5, 0, 431, 333))
    time.sleep(0.4)
    check("the viewer's pointer reaches Task Manager", screen.position() == (431, 333), str(screen.position()))
    # Ctrl+Shift+Esc's own window: Alt and a letter would open things, so only its search.
    viewer(struct.pack(">BBxxI", 4, 1, 0xFFE3) + struct.pack(">BBxxI", 4, 1, ord("f")) + struct.pack(">BBxxI", 4, 0, ord("f")) + struct.pack(">BBxxI", 4, 0, 0xFFE3))
    for letter in "allmachine":
        viewer(struct.pack(">BBxxI", 4, 1, ord(letter)) + struct.pack(">BBxxI", 4, 0, ord(letter)))
    time.sleep(1.5)
    picture(screen, folder / "whole.png")
    admin.event(passage.stop()[12:])
    time.sleep(0.7)
    check("the viewer's stop ends it", told[-1] == "admin-off:1" and not running(), str(told))
    screen.show_desktop()
    time.sleep(1)
    check("no key stays down", not any(down(vk) for vk in (0xA2, 0x46, 0x01)))


def picture(screen, path):
    import struct
    import zlib

    width, height = screen.size()
    raw = screen.grab()
    rows = bytearray()
    for y in range(height):
        line = bytearray(raw[y * width * 4 : (y + 1) * width * 4])
        line[0::4], line[2::4] = line[2::4], line[0::4]
        del line[3::4]
        rows += b"\0" + line

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", zlib.compress(bytes(rows))) + part(b"IEND", b""))


def main():
    top = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    top.add_argument("step", choices=("keys", "attack", "use"))
    top.add_argument("folder", type=Path)
    top.add_argument("--program", type=Path)
    args = top.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    Run.signer, Run.program = admin_input.Signer(args.folder), args.program
    if args.step == "keys":
        print("/install https://trial.invalid", MACHINE, Run.signer.public().hex())
        print("fingerprint:", Run.signer.fingerprint())
        return 0
    if args.step == "attack":
        protocol(args.folder)
        pipe_and_process()
        if not args.program:
            installed()
            environment()
    if not args.program:
        effect()
        whole(args.folder)
    print(f"{good} held, {len(bad)} broken" + (": " + ", ".join(bad) if bad else ""))
    return int(bool(bad))


if __name__ == "__main__":
    raise SystemExit(main())
