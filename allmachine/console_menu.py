"""The client's menu in a terminal, also over SSH: everything that can be set on this computer.

This file draws the pages and reads the keys. What a row does is up to the
client it is given, `Local` in headless.py or in desktop_cli.py. Those use the
same functions as the commands, so a step that asks for a yes or a password
there asks for it here as well, outside the drawn page.
"""

import curses
import subprocess
import textwrap
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# The services first, in the order of the graphical client's sidebar. A client
# is shown those it has. Changes here wait for Save, as they can end sessions.
OPTIONS = (
    (
        "folders",
        "Folders",
        "Connect shared folders and share folders of this PC. What was connected is remembered.",
    ),
    (
        "commands",
        "Allow agent commands",
        "Anyone on the shared cloud desktop can run commands as your Linux user.",
    ),
    ("timeout", "Command time limit", "Use 0 for no limit, or 1 to 86400 seconds."),
    (
        "terminal",
        "Remote terminal",
        "Authorized dashboard users can control a shell as your Linux user.",
    ),
    (
        "terminal_sudo",
        "Allow sudo in terminal",
        "Use this account's Linux privilege policy in the terminal. Agent commands stay restricted. Local setting only.",
    ),
    (
        "desktop",
        "Remote desktop",
        "Share this Linux desktop with authorized dashboard users.",
    ),
    (
        "tunnels",
        "Port tunnels",
        "Let other computers reach the ports you publish here, and use theirs. Choose them on the Tunnel ports page below.",
    ),
    (
        "metrics",
        "Report resource usage",
        "Include CPU, memory, disk and operating system details. The machine shows as online either way.",
    ),
    (
        "autostart",
        "Automatic startup",
        "Start the client by itself: a headless one at boot, also with nobody logged in, a graphical one when you log in.",
    ),
    (
        "remote_config",
        "Remote configuration",
        "Admins can enable any service later, including a shell and arbitrary commands.",
    ),
    (
        "remote_updates",
        "Remote updates",
        "Admins can install client updates from your configured server.",
    ),
)
# The first option of each group, with the group's heading.
GROUPS = dict(folders="Services", commands="Services", metrics="This computer", remote_config="Dashboard")
# Preferences of the graphical client: key, name, choices or kind, explanation.
PREFERENCES = (
    (
        "theme",
        "Appearance",
        (("system", "System"), ("light", "Light"), ("dark", "Dark")),
        "Colors of the client's window.",
    ),
    (
        "tray",
        "Keep running in the background",
        "switch",
        "Closing the window leaves the client running, with its icon in the system tray.",
    ),
    (
        "check_updates",
        "Check for updates at start",
        "switch",
        "Look for a newer client when the window opens. Nothing is installed by itself.",
    ),
    (
        "editor",
        "Project editor",
        "text",
        "Full path of the program that opens projects. Leave it empty for the file manager.",
    ),
    (
        "shortcut_folder",
        "Folder shortcuts",
        "text",
        "Where shortcuts to connected folders are made. The place it is in has to exist.",
    ),
    (
        "route",
        "Connection route",
        (("auto", "Automatic"), ("direct", "Direct LAN only"), ("remote", "Server address")),
        "Automatic tries the local network first and then the server's address.",
    ),
    (
        "mode",
        "Use this computer for",
        (
            ("files", "Folders and desktop"),
            ("browser", "Browser access only"),
            ("worker", "Agent command setup"),
        ),
        "Sign out to change it.",
    ),
    ("server", "Server address", "text", "The HTTPS address of your Allmachine. Sign out to change it."),
    (
        "cert_path",
        "LAN certificate",
        "text",
        "Only for a server address that is a local IP: the full path of its certificate, from Settings → This browser.",
    ),
)
PROBLEMS = (OSError, ValueError, KeyError, EOFError, ImportError, subprocess.SubprocessError)
ENTER = (10, 13, curses.KEY_ENTER)
QUIT = object()  # An action returns it to close the menu.


@dataclass
class Row:
    """One line of a page. Without an action it is a heading or a remark."""

    name: str
    state: str = ""
    tip: str = ""
    do: Callable | None = None
    key: str = ""

    @property
    def id(self):
        return self.key or self.name


def plain(text):
    """Text from elsewhere on one line, without what a terminal would obey."""
    return "".join(c if c.isprintable() else " " for c in str(text))


def short(name, room):
    """A name that fits. Of a path the end says more than the start."""
    if len(name) <= room:
        return name
    return "…" + name[1 - room :] if name.startswith(("/", "~")) else name[: room - 1] + "…"


def at_home(path):
    home = str(Path.home())
    return "~" + path[len(home) :] if path.startswith(home + "/") else path


def cursor(shown):
    with suppress(curses.error):  # Not every terminal can hide it.
        curses.curs_set(shown)


def port_name(port, proto):
    return str(port) + ("/udp" if proto == "udp" else "")


class Menu:
    def __init__(self, screen, client):
        self.screen, self.client = screen, client
        self.note = ""
        self.reload()
        cursor(0)
        screen.keypad(True)

    # What waits for Save.

    def reload(self):
        self.saved = self.client.values() if self.client.registered else {}
        self.values = dict(self.saved)

    def changes(self):
        return {k: v for k, v in self.values.items() if v != self.saved[k]}

    def save(self):
        changes = self.changes()
        if changes:
            self.outside(self.client.apply, changes)
            self.reload()

    # Drawing and keys.

    def line(self, y, x, text, style=0):
        height, width = self.screen.getmaxyx()
        if 0 <= y < height and 0 <= x < width - 1:
            self.screen.addnstr(y, x, plain(text), max(0, width - x - 1), style)

    def draw(self, title, rows, pos):
        height, width = self.screen.getmaxyx()
        self.screen.erase()
        if height < 10 or width < 36:
            self.line(0, 0, "Enlarge terminal or press Esc.")
            return
        name, server = self.client.heading()
        self.line(0, 1, "ALLMACHINE   /   " + name + ("   /   " + title if title else ""), curses.A_BOLD)
        self.line(1, 1, server)
        space = height - 8
        first = max(0, min(pos - space // 2, len(rows) - space))
        wide = min(max([24, *(len(r.name) for r in rows if r.do)]), max(20, width // 2))
        for index, item in enumerate(rows[first : first + space], first):
            y = 3 + index - first
            if not item.do:
                self.line(y, 1, item.name, 0 if item.key == "remark" else curses.A_BOLD)
                continue
            mark = " > " if index == pos else "   "
            self.line(y, 1, mark + short(item.name, wide).ljust(wide) + "  " + item.state, curses.A_REVERSE if index == pos else 0)
        tip = rows[pos].tip if rows else ""
        for index, text in enumerate(textwrap.wrap(tip, width - 3)[:2]):
            self.line(height - 5 + index, 1, text)
        if self.note:
            self.line(height - 2, 1, self.note, curses.A_BOLD)
        keys = "Up/Down  Enter choose  Esc " + ("leave" if not title else "back")
        self.line(height - 1, 1, keys + ("  S save changes" if self.changes() else ""), curses.A_BOLD)

    def show(self, page):
        """One page until it is left. Returns QUIT when the whole menu closes."""
        chosen, warned = "", False
        while True:
            try:
                title, rows = page(self)
            except PROBLEMS as exc:
                title, rows = "Not available", [Row("Try again", tip="Escape goes back.", do=lambda: None)]
                self.note = str(exc)
            able = [index for index, item in enumerate(rows) if item.do]
            pos = next((index for index in able if rows[index].id == chosen), able[0] if able else 0)
            while True:
                self.draw(title, rows, pos)
                key = self.screen.getch()
                if key in (27, ord("q")):
                    if page is home and self.changes() and not warned:
                        self.note, warned = "Not saved yet. S saves, Esc again leaves without saving.", True
                        continue
                    self.note = ""
                    return None
                if key != curses.KEY_RESIZE:
                    self.note, warned = "", False
                if not able:
                    continue
                at = able.index(pos)
                if key in (curses.KEY_UP, ord("k")):
                    pos = able[at - 1]
                elif key in (curses.KEY_DOWN, ord("j"), 9):
                    pos = able[(at + 1) % len(able)]
                elif key == curses.KEY_PPAGE:
                    pos = able[max(0, at - 10)]
                elif key == curses.KEY_NPAGE:
                    pos = able[min(len(able) - 1, at + 10)]
                elif key in (ord("s"), ord("S")):
                    self.save()
                    break
                elif key in (*ENTER, 32, curses.KEY_RIGHT):
                    chosen = rows[pos].id
                    try:
                        if self.show_or_do(rows[pos].do) is QUIT:
                            return QUIT
                    except PROBLEMS as exc:
                        self.note = str(exc)
                    break

    def show_or_do(self, action):
        result = self.show(action) if action in PAGES else action()
        return QUIT if result is QUIT else None

    def ask(self, question, text=""):
        """One line of text, or None with Escape."""
        cursor(1)
        try:
            while True:
                height, width = self.screen.getmaxyx()
                room = max(8, width - len(question) - 6)
                self.line(height - 2, 1, " " * (width - 2))
                self.line(height - 2, 1, question + ": " + text[-room:], curses.A_BOLD)
                key = self.screen.get_wch()
                if key in ("\x1b", 27):
                    return None
                if key in ("\n", "\r", curses.KEY_ENTER):
                    return text.strip()
                if key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    text = text[:-1]
                elif key == "\x15":  # Ctrl+U
                    text = ""
                elif isinstance(key, str) and key.isprintable() and len(text) < 1000:
                    text += key
        finally:
            cursor(0)

    def number(self, question, value, low, high):
        text = self.ask(question, str(value))
        if text is None:
            return None
        if not (text.isascii() and text.isdigit() and low <= int(text) <= high):
            raise ValueError(f"Enter a number from {low} to {high}.")
        return int(text)

    def sure(self, question):
        return (self.ask(question + " Type yes") or "").lower() == "yes"

    def outside(self, action, *args):
        """Run a step that prints, or asks for a yes or a password, in the plain terminal."""
        curses.def_prog_mode()
        curses.endwin()
        result = None
        try:
            print(flush=True)
            result = action(*args)
        except KeyboardInterrupt:
            print("\nCanceled.")
        except PROBLEMS as exc:
            print("Allmachine:", exc)
        try:
            input("\nPress Enter to " + ("finish. " if result is QUIT else "return to the menu. "))
        except (EOFError, KeyboardInterrupt):
            pass
        curses.reset_prog_mode()
        self.screen.clear()
        self.screen.refresh()
        return result


# Pages: each gives its title and rows as they are now, and is read again after every action.


def option_row(menu, key, name, tip):
    value = menu.values[key]

    def change():
        if key != "timeout":
            menu.values[key] = not value
            return
        wanted = menu.number("Seconds, 0 is no limit", value, 0, 86400)
        if wanted is not None:
            menu.values[key] = wanted

    state = (f"{value} s" if value else "No limit") if key == "timeout" else "[x]" if value else "[ ]"
    return Row(name, state + (" *" if value != menu.saved[key] else ""), tip, change, key)


def home(menu):
    client, rows, group = menu.client, [], ""
    for key, name, tip in OPTIONS:
        if key not in menu.values:
            continue
        if GROUPS.get(key, group) != group:
            group = GROUPS[key]
            rows.append(Row(group))
        rows.append(option_row(menu, key, name, tip))
    if menu.changes():
        rows.append(Row("Save changes", "", "Apply what is marked with a star to this machine.", menu.save))
    rows.append(Row("More"))
    if menu.values:
        rows += [
            Row("Shared folders", ">", "Connect folders, share folders of this computer, and approve parents for the dashboard.", folders),
            Row("Tunnel ports", ">", "Publish ports of this computer and use ports that others publish.", ports),
        ]
    rows += [
        Row("Sign-in", (plain(client.user() or "not signed in")) + "  >", "The account used for folders.", account),
        Row("Registration", ("registered" if client.registered else "not registered") + "  >", "Which machine this is on the dashboard.", registration),
    ]
    if client.graphical:
        rows.append(Row("Preferences", ">", "The window, the tray, folder shortcuts, the connection and the server's address.", preferences))
    rows += [
        Row("Tools", ">", "Programs that folders, the terminal and the remote desktop need.", tools),
        Row("Updates", client.version + "  >", "Look for a newer client and install it.", updating),
        Row("Run and stop", ("running" if client.running() else "not running") + "  >", "Start, restart or stop the client.", running),
    ]
    return "", rows


def folders(menu):
    client = menu.client
    found = client.folders()
    if not found["user"]:
        return "Shared folders", [
            Row(found.get("reason") or "Sign in first: folders belong to an account.", key="remark"),
            Row("Sign in", "", "Uses your dashboard account.", lambda: menu.outside(client.sign_in)),
        ]
    rows = [Row("On this server")]

    def connect(name, on):
        return lambda: menu.outside(client.connect, name, on)

    for name, connected, state in found["offered"]:
        rows.append(
            Row(
                plain(name),
                ("[x] " if connected else "[ ] ") + state,
                "Connected folders are under " + at_home(found["place"]) + ".",
                connect(name, not connected),
                "offered " + name,
            )
        )
    if not found["offered"]:
        rows.append(Row("Nothing is shared with this account yet.", key="remark"))

    def end(action, question, what):
        def do():
            if menu.sure(question):
                action(what)
                menu.note = "Saved. The client follows in a few seconds."

        return do

    def add(action, question, extra):
        def do():
            path = menu.ask(question)
            if path:
                wide = menu.ask(extra + " Type yes, or leave empty")
                if wide is not None:
                    menu.outside(action, path, wide.lower() == "yes")

        return do

    rows.append(Row("Shared from this computer"))
    for path, wide in found["shared"]:
        rows.append(
            Row(at_home(plain(path)), "cloud desktops too" if wide else "", "Enter stops sharing it. No file is deleted.",
                end(client.unshare, "Stop sharing this folder?", path), "shared " + path)
        )  # fmt: skip
    rows.append(
        Row("Share a folder", "", "People with folder access can edit and delete the files in it.",
            add(client.share, "Full path of the folder", "Let the shared cloud desktops use it too?"))
    )  # fmt: skip
    rows.append(Row("Parents that admins may share from"))
    for key, item in found["parents"].items():
        rows.append(
            Row(at_home(plain(item["path"])), "cloud desktops too" if item["desktop"] else "", "Enter withdraws the approval and ends what was shared from it.",
                end(client.withdraw, "Withdraw this approval?", key), "parent " + key)
        )  # fmt: skip
    rows.append(
        Row("Approve a parent folder", "", "Admins can then share the folders in it from the dashboard, while Remote configuration is on.",
            add(client.approve, "Full path of the parent folder", "May they share with the cloud desktops too?"))
    )  # fmt: skip
    return "Shared folders", rows


def ports(menu):
    client = menu.client
    now = client.tunnels()
    settings = now["settings"]
    rows = []
    if not settings["enabled"]:
        rows.append(Row("Port tunnels are off. Turn them on under Services on the first page.", key="remark"))

    def store(publish=None, use=None):
        client.save_tunnels(
            dict(settings, publish=settings["publish"] if publish is None else publish, use=settings["use"] if use is None else use)
        )
        menu.note = "Saved. The client follows in a few seconds."

    def protocol():
        text = (menu.ask("TCP or UDP", "tcp") or "").lower()
        if text and text not in ("tcp", "udp"):
            raise ValueError("Enter tcp or udp.")
        return text

    def publish(item=None):
        def do():
            old = item or {}
            port = menu.number("Port of this computer", old.get("port", ""), 1, 65535)
            if port is None:
                return
            public = menu.number("Port that others see", old.get("public", port), 1, 65535)
            if public is None:
                return
            proto = old.get("proto") or protocol()
            if not proto:
                return
            name = menu.ask("Name, may stay empty", old.get("name", ""))
            if name is not None:
                rest = [p for p in settings["publish"] if p is not item]
                store(publish=[*rest, dict(port=port, public=public, proto=proto, name=name)])

        return do

    def published(item):
        def do():
            answer = menu.ask("Type c to change it or r to stop publishing it")
            if answer == "c":
                publish(item)()
            elif answer == "r":
                store(publish=[p for p in settings["publish"] if p is not item])

        return do

    rows.append(Row("Published from this computer"))
    for item in settings["publish"]:
        rows.append(
            Row(
                port_name(item["public"], item["proto"]) + (" · " + item["name"] if item["name"] else ""),
                f"port {item['port']} here",
                "Other computers and cloud desktops can reach this port. Enter changes it or stops publishing it.",
                published(item),
                f"publish {item['public']} {item['proto']}",
            )
        )
    rows.append(Row("Publish a port", "", "Only the port itself is reached, on 127.0.0.1 of this computer.", publish()))
    used = {(u["machine"], u["public"], u["proto"]): u for u in settings["use"]}
    states = {(u["machine"], u["public"], u["proto"]): u for u in now["uses"]}
    offered = {(c["machine"], c["public"], c["proto"]): c for c in now["catalog"]}

    def take(key):
        def do():
            if key in used:
                return store(use=[u for u in settings["use"] if u is not used[key]])
            machine, public, proto = key
            local = menu.number("Port on this computer", public, 1, 65535)
            if local is not None:
                store(use=[*settings["use"], dict(machine=machine, public=public, proto=proto, local=local)])

        return do

    rows.append(Row("Published by other computers"))
    for key in [*offered, *(k for k in used if k not in offered)]:
        machine, public, proto = key
        name = offered.get(key, {}).get("name") or ""
        state = "[ ]"
        if key in used:
            known = states.get(key, {})
            words = "open" if known.get("state") == "open" else known.get("error") or "waiting"
            state = f"[x] 127.0.0.1:{used[key]['local']} · {words}"
        rows.append(
            Row(plain(f"{machine} {port_name(public, proto)}" + (" · " + name if name else "")), state,
                "Enter makes this port answer on this computer, or ends that.", take(key), "use " + repr(key))
        )  # fmt: skip
    if not offered and not used:
        rows.append(Row("Nothing is known yet. This needs a running client with port tunnels on.", key="remark"))
    return "Tunnel ports", rows


def account(menu):
    client, user = menu.client, menu.client.user()
    if user:
        return "Sign-in", [
            Row("Signed in as " + plain(user), key="remark"),
            Row("Sign out", "", "Disconnects folders and revokes the saved sign-in. The machine stays registered.", lambda: menu.outside(client.sign_out)),
        ]
    return "Sign-in", [
        Row("Sign in", "", "Saves a sign-in that can be revoked, and no password.", lambda: menu.outside(client.sign_in)),
    ]


def registration(menu):
    client = menu.client

    def outside(action, *args):
        menu.outside(action, *args)
        menu.reload()

    if client.registered:
        name, server = client.heading()
        return "Registration", [
            Row(f"{plain(name)} · {client.identity()}", key="remark"),
            Row(server, key="remark"),
            Row("Forget this registration", "", "Removes the key from this computer. Remove the machine on the dashboard as well.", lambda: outside(client.forget)),
        ]

    def register():
        server = menu.ask("Server address", client.server())
        name = menu.ask("Name on the dashboard", client.host()) if server else None
        key = menu.ask("Machine ID", client.suggested()) if name else None
        cert = menu.ask("Certificate file, only for a local IP address") if key else None
        if cert is not None:
            outside(client.register, server, key, name, cert)

    def bring():
        path = menu.ask("Full path of the registration file")
        if path:
            outside(client.bring, path)

    return "Registration", [
        Row("Register this computer", "", "Needs an administrator's account.", register),
        Row("Import a registration file", "", "A private file from the dashboard.", bring),
    ]


def preferences(menu):
    client = menu.client
    now, rows = client.preferences(), []

    def change(key, kind, value):
        def do():
            if kind == "switch":
                wanted = not value
            elif kind == "text":
                wanted = menu.ask(name_of[key], value)
                if wanted is None:
                    return
            else:
                names = [choice for choice, _ in kind]
                wanted = names[(names.index(value) + 1) % len(names)] if value in names else names[0]
            if wanted != value:
                client.prefer({key: wanted})
                menu.note = "Saved."

        return do

    name_of = {key: name for key, name, *_ in PREFERENCES}
    for key, name, kind, tip in PREFERENCES:
        value = now[key]
        shown = at_home(value) if kind == "text" else ("[x]" if value else "[ ]") if kind == "switch" else dict(kind).get(value, value)
        rows.append(Row(name, plain(shown or "none"), tip, change(key, kind, value), key))
    return "Preferences", rows


def tools(menu):
    def install(key):
        return lambda: menu.outside(menu.client.install_tool, key)

    return "Tools", [
        Row(name, "missing: " + ", ".join(missing) if missing else "ready", tip, install(key), key)
        for key, name, missing, tip in menu.client.tools()
    ]


def updating(menu):
    client = menu.client
    return "Updates", [
        Row("Look for a newer version", "", f"This is {client.version}.", lambda: menu.outside(client.update, True)),
        # The files this menu runs from are replaced: it closes afterwards.
        Row("Update", "", "Installs the newest client from your server.", lambda: menu.outside(client.update, False)),
    ]


def running(menu):
    client = menu.client

    def do(action):
        return lambda: menu.outside(client.lifecycle, action)

    return "Run and stop", [
        Row("The client is " + ("running." if client.running() else "not running."), key="remark"),
        *(Row(name, "", tip, do(action), action) for action, name, tip in client.lifecycles()),
        Row("Show the full status", "", "Settings and what each service does now.", lambda: menu.outside(client.report)),
    ]


PAGES = (folders, ports, account, registration, preferences, tools, updating, running)


def edit(client):
    """Open the menu for this client and stay until it is left."""
    if hasattr(curses, "set_escdelay"):
        curses.set_escdelay(100)
    try:
        curses.wrapper(lambda screen: Menu(screen, client).show(home))
    except curses.error as exc:
        raise ValueError("Open the menu in an interactive terminal, or use allmachine set.") from exc
