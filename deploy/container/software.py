#!/usr/bin/python3
"""Software for this desktop: find, install, remove and update Ubuntu packages.

Runs as the desktop user. Searching reads the package index directly. Changes go
to the desktop's package helper, which only exists where an administrator
allowed installs from inside this desktop. With no arguments this opens a
window; with arguments it is a command-line tool.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading

SOCKET = "/run/allmachine-software/helper.sock"
STATE = "/var/lib/allmachine/user-packages.json"
UBUNTU = "/etc/apt/sources.list.d/ubuntu.sources"
APT = [
    "-o",
    "Dir::Etc::sourcelist=" + UBUNTU,
    "-o",
    "Dir::Etc::sourceparts=-",
    "-o",
    "Dir::Cache::pkgcache=",
    "-o",
    "Dir::Cache::srcpkgcache=",
]
NAME = re.compile(r"[a-z0-9][a-z0-9.+-]{0,62}[a-z0-9]")
OFF = (
    "Installing software from inside this desktop is turned off. An administrator "
    "can turn it on in the dashboard: Home, this desktop's menu, Edit."
)
LIMIT = 200


def apt_cache(*args):
    return subprocess.run(
        ["apt-cache", *APT, *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
    ).stdout


def installed():
    try:
        lines = subprocess.run(
            ["dpkg-query", "-W", "-f=${Package} ${db:Status-Status}\\n"],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {s.split()[0] for s in lines.splitlines() if s.endswith(" installed")}


def rank(name, words):
    """Names that are the search itself first, then names containing it."""
    joined = "-".join(words)
    if name in (joined, "".join(words), *words):
        return 0
    if any(name.startswith(w) for w in words):
        return 1
    if all(w in name for w in words):
        return 2
    return 3


def search(text):
    words = [w for w in re.findall(r"[a-z0-9.+-]+", text.lower()) if w][:6]
    if not words:
        return []
    found = {}
    for line in apt_cache("search", "--", *(re.escape(w) for w in words)).splitlines():
        name, _, summary = line.partition(" - ")
        if NAME.fullmatch(name):
            found[name] = summary.strip()
    ordered = sorted(found, key=lambda name: (rank(name, words), len(name), name))
    return [(name, found[name]) for name in ordered[:LIMIT]]


def describe(names):
    """One-line summaries for known package names."""
    result = {}
    names = [n for n in names if NAME.fullmatch(n)]
    if not names:
        return result
    record = {}
    for line in [*apt_cache("show", "--no-all-versions", *names).splitlines(), ""]:
        if not line:
            if "Package" in record:
                result.setdefault(record["Package"], record.get("Description", ""))
            record = {}
        elif not line.startswith(" ") and ": " in line:
            key, value = line.split(": ", 1)
            if key in ("Description", "Description-en"):
                key = "Description"
            record[key] = value
    return result


def chosen():
    """What is installed on purpose here: (catalog apps, added packages, catalog names).

    The helper knows the catalog's names. Without it, the lists kept in this
    desktop are still readable, so the window can show them.
    """
    data = helper(dict(op="list")) if allowed() else {}
    if "error" in data or not data:
        try:
            with open(STATE) as file:
                data = json.load(file)
        except (OSError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}

    def valid(key):
        values = data.get(key)
        return sorted(
            n
            for n in (values if isinstance(values, list) else [])
            if isinstance(n, str) and NAME.fullmatch(n)
        )

    catalog = data.get("catalog")
    return valid("apps"), valid("packages"), catalog if isinstance(catalog, dict) else {}


def allowed():
    return os.path.exists(SOCKET)


def helper(request, log=None):
    """Ask the package helper for one change. Returns its reply."""
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(SOCKET)
            sock.sendall(json.dumps(request).encode() + b"\n")
            for raw in sock.makefile("rb"):
                reply = json.loads(raw)
                if "log" in reply:
                    if log:
                        log(reply["log"])
                else:
                    return reply
    except (OSError, ValueError):
        return dict(error=OFF if not allowed() else "The package helper stopped answering.")
    return dict(error="The package helper closed the connection.")


def command(argv):
    top = argparse.ArgumentParser(
        prog="allmachine-software",
        description="Find, install, remove and update Ubuntu packages in this desktop.",
    )
    sub = top.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="Apps and packages installed in this desktop")
    sub.add_parser("search", help="Search Ubuntu's packages").add_argument(
        "words", nargs="+"
    )
    for name, text in (
        ("install", "Install apps or packages and keep them when the desktop is recreated"),
        ("remove", "Remove apps or packages installed in this desktop"),
    ):
        sub.add_parser(name, help=text).add_argument("packages", nargs="+")
    sub.add_parser("update", help="Update this desktop's apps and added packages")
    sub.add_parser("refresh", help="Download Ubuntu's current package list")
    args = top.parse_args(argv)
    if args.action == "list":
        apps, packages, catalog = chosen()
        for name in apps:
            print(name + (" - " + str(catalog[name]) if name in catalog else ""))
        print("\n".join(packages))
        return 0
    if args.action == "search":
        have = installed()
        for name, summary in search(" ".join(args.words)):
            print(("* " if name in have else "  ") + name + " - " + summary)
        return 0
    request = dict(op=args.action)
    if args.action in ("install", "remove"):
        request["packages"] = args.packages
    reply = helper(request, print)
    if "error" in reply:
        print(reply["error"], file=sys.stderr)
        return 1
    print(reply.get("note") or "Done.")
    return 0


def window():
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk, Pango

    Gtk.Settings.get_default().set_property("gtk-icon-theme-name", "Adwaita")
    win = Gtk.Window(title="Software")
    win.set_default_size(760, 600)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_border_width(16)
    win.connect("destroy", Gtk.main_quit)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    win.add(root)

    bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    # Text-only widgets throughout. Loading theme icons through the sandboxed
    # SVG loader can abort GTK inside restricted desktop containers.
    entry = Gtk.Entry()
    entry.set_placeholder_text("Search apps and Ubuntu packages, for example blender")
    bar.pack_start(entry, True, True, 0)
    mine = Gtk.Button(label="Installed")
    update = Gtk.Button(label="Update all")
    bar.pack_start(mine, False, False, 0)
    bar.pack_start(update, False, False, 0)
    root.pack_start(bar, False, False, 0)

    heading = Gtk.Label(xalign=0)
    root.pack_start(heading, False, False, 0)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    rows = Gtk.ListBox()
    rows.set_selection_mode(Gtk.SelectionMode.NONE)
    scroll.add(rows)
    root.pack_start(scroll, True, True, 0)

    status = Gtk.Label(xalign=0)
    status.set_line_wrap(True)
    root.pack_start(status, False, False, 0)
    details = Gtk.ToggleButton(label="Show details")
    details.set_halign(Gtk.Align.START)
    output = Gtk.TextView(editable=False, monospace=True, cursor_visible=False)
    output.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    box = Gtk.ScrolledWindow()
    box.set_min_content_height(150)
    box.add(output)
    box.set_no_show_all(True)

    def toggle_details(button):
        box.set_visible(button.get_active())
        button.set_label("Hide details" if button.get_active() else "Show details")
        if button.get_active():
            output.show()

    details.connect("toggled", toggle_details)
    root.pack_start(details, False, False, 0)
    root.pack_start(box, False, False, 0)

    state = dict(busy=False, view="mine", query="", timer=0, serial=0)

    def say(text):
        status.set_text(text)

    def log(line):
        def append():
            buffer = output.get_buffer()
            buffer.insert(buffer.get_end_iter(), line + "\n")
            output.scroll_to_iter(buffer.get_end_iter(), 0, False, 0, 0)

        GLib.idle_add(append)

    def background(work, done):
        def body():
            try:
                result = work()
            except Exception as exc:  # Shown to the user, never fatal.
                result = dict(error=type(exc).__name__ + ": " + str(exc)[:160])
            GLib.idle_add(done, result)

        threading.Thread(target=body, daemon=True).start()

    def show(items, have, own, empty):
        for child in rows.get_children():
            rows.remove(child)
        for name, summary in items:
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            line.set_border_width(8)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            title = Gtk.Label(xalign=0)
            mark = (
                "  ·  Installed"
                if name in own
                else "  ·  Part of this desktop"
                if name in have
                else ""
            )
            title.set_markup(
                "<b>" + GLib.markup_escape_text(name) + "</b>"
                "<small>" + GLib.markup_escape_text(mark) + "</small>"
            )
            about = Gtk.Label(label=summary, xalign=0)
            about.set_ellipsize(Pango.EllipsizeMode.END)
            text.pack_start(title, False, False, 0)
            text.pack_start(about, False, False, 0)
            line.pack_start(text, True, True, 0)
            if name in own:
                button = Gtk.Button(label="Remove")
                button.connect("clicked", lambda _, n=name: change("remove", n))
                line.pack_end(button, False, False, 0)
            elif name not in have:
                button = Gtk.Button(label="Install")
                button.connect("clicked", lambda _, n=name: change("install", n))
                line.pack_end(button, False, False, 0)
            row = Gtk.ListBoxRow()
            row.add(line)
            rows.add(row)
        if not items:
            note = Gtk.Label(label=empty, xalign=0)
            note.set_line_wrap(True)
            note.set_margin_top(18)
            note.set_margin_start(8)
            row = Gtk.ListBoxRow()
            row.add(note)
            rows.add(row)
        rows.show_all()
        sensitive()

    def sensitive():
        ready = allowed() and not state["busy"]
        update.set_sensitive(ready)
        for row in rows.get_children():
            for widget in row.get_child().get_children():
                if isinstance(widget, Gtk.Button):
                    widget.set_sensitive(ready)

    def load():
        state["serial"] += 1
        serial = state["serial"]
        query, view = state["query"], state["view"]

        def work():
            apps, packages, catalog = chosen()
            own = [*apps, *packages]
            if view == "mine":
                summaries = describe(packages)
                items = [(name, str(catalog.get(name, ""))) for name in apps]
                items += [(name, summaries.get(name, "")) for name in packages]
            else:
                items = search(query)
                # Catalog apps from vendor sources are not in Ubuntu's index.
                words = query.lower().split()
                seen = {name for name, _ in items}
                extra = [
                    (name, str(label))
                    for name, label in catalog.items()
                    if name not in seen
                    and name != "hermes"
                    and all(w in (name + " " + str(label)).lower() for w in words)
                ]
                # A catalog entry also names the app better than a package summary.
                items = extra + [
                    (name, str(catalog[name]) + " · " + text if name in catalog else text)
                    for name, text in items
                ]
                # Catalog apps first; the sort keeps the rest in ranked order.
                items.sort(key=lambda item: item[0] not in catalog)
            return dict(items=items, have=installed(), own=set(own))

        def done(result):
            if serial != state["serial"]:
                return
            if "error" in result:
                say("Could not read the package list. " + result["error"])
                return
            if view == "mine":
                heading.set_markup("<b>Installed in this desktop</b>")
                empty = (
                    "Nothing has been chosen yet. Search above to find an app or package. "
                    "What you install here stays installed when the desktop is recreated, "
                    "and the dashboard shows the same list."
                )
            else:
                count = len(result["items"])
                heading.set_markup(
                    "<b>"
                    + GLib.markup_escape_text(
                        ("First %d" % LIMIT if count >= LIMIT else str(count))
                        + " results for “" + query + "”"
                    )
                    + "</b>"
                )
                empty = "No app or Ubuntu package matches. Try another word."
            show(result["items"], result["have"], result["own"], empty)

        background(work, done)

    def change(op, name=None):
        if state["busy"]:
            return
        if op == "remove":
            ask = Gtk.Dialog(title="Remove package", transient_for=win, modal=True)
            ask.add_button("Cancel", Gtk.ResponseType.CANCEL)
            ask.add_button("Remove", Gtk.ResponseType.OK)
            question = Gtk.Label(label="Remove " + name + " from this desktop?")
            question.set_margin_top(18)
            question.set_margin_bottom(18)
            question.set_margin_start(18)
            question.set_margin_end(18)
            ask.get_content_area().add(question)
            ask.show_all()
            answer = ask.run()
            ask.destroy()
            if answer != Gtk.ResponseType.OK:
                return
        state["busy"] = True
        sensitive()
        output.get_buffer().set_text("")
        say(
            dict(
                install="Installing " + str(name) + "…",
                remove="Removing " + str(name) + "…",
                update="Updating this desktop's apps and packages…",
            )[op]
        )
        request = dict(op=op)
        if name:
            request["packages"] = [name]

        def done(reply):
            state["busy"] = False
            if "error" in reply:
                say(reply["error"])
                details.set_active(bool(output.get_buffer().get_char_count()))
            else:
                say(
                    reply.get("note")
                    or dict(
                        install=str(name)
                        + " is installed. It will be reinstalled whenever this desktop is recreated.",
                        remove=str(name) + " was removed.",
                        update="Everything is up to date.",
                    )[op]
                )
            load()

        background(lambda: helper(request, log), done)

    def typed(*_):
        if state["timer"]:
            GLib.source_remove(state["timer"])
            state["timer"] = 0
        text = entry.get_text().strip()

        def go():
            state["timer"] = 0
            state["view"] = "search" if text else "mine"
            state["query"] = text
            load()
            return False

        state["timer"] = GLib.timeout_add(450, go)

    def show_mine(_):
        entry.set_text("")
        state["view"], state["query"] = "mine", ""
        load()

    entry.connect("changed", typed)
    mine.connect("clicked", show_mine)
    update.connect("clicked", lambda _: change("update"))
    say("" if allowed() else OFF + " You can still search.")
    load()
    win.show_all()
    entry.grab_focus()
    if allowed():
        # Ubuntu's list in the image ages. Fetch the current one quietly.
        background(lambda: helper(dict(op="refresh")), lambda _: None)
    Gtk.main()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(command(sys.argv[1:]))
    window()
