#!/usr/bin/python3
"""A desktop-native application chooser for the shared Selkies session."""

import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

Gtk.Settings.get_default().set_property("gtk-icon-theme-name", "Adwaita")
home = Path.home()
win = Gtk.Window(title="Allmachine")
win.set_default_size(440, 320)
win.set_position(Gtk.WindowPosition.CENTER)
win.set_border_width(24)
win.connect("destroy", Gtk.main_quit)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
win.add(box)
title = Gtk.Label(xalign=0)
title.set_markup("<big><b>Open an agent</b></big>")
box.pack_start(title, False, False, 2)
status = Gtk.Label(xalign=0)
status.set_line_wrap(True)


def launch(button, cmd):
    if cmd[0] == "pcmanfm-qt" and not Path(cmd[1]).is_dir():
        status.set_text("Choose project storage in dashboard settings first.")
        return
    if (
        cmd[0].endswith("hermes")
        and not (
            home / ".hermes/hermes-agent/apps/desktop/release/linux-unpacked/Hermes"
        ).is_file()
    ):
        status.set_text(
            "Hermes is still installing. Check the container logs for progress."
        )
        return
    name = button.get_label()
    with (home / ".cache/allmachine" / (name.split()[0] + ".log")).open("ab") as log:
        proc = subprocess.Popen(
            cmd, cwd=home, stdout=log, stderr=log, start_new_session=True
        )
    status.set_text("Opening " + name + "…")

    def finished():
        if proc.poll() not in (0, None):
            status.set_text("Could not start " + name + ". Check the application log.")
        else:
            status.set_text("")
        return False

    GLib.timeout_add_seconds(6, finished)


for name, cmd in [
    ("Codex in ChatGPT", ["/usr/bin/chatgpt"]),
    (
        "Claude Code",
        ["/usr/bin/claude-desktop", "claude://code/new?source=desktop_action"],
    ),
    (
        "Hermes Desktop",
        [str(home / ".local/bin/hermes"), "desktop", "--skip-build"],
    ),
    ("Projects", ["pcmanfm-qt", "/mnt/projects"]),
    ("All storage folders", ["pcmanfm-qt", "/opt/allmachine/workspace/locations"]),
]:
    btn = Gtk.Button(label=name)
    btn.set_size_request(340, 48)
    btn.connect("clicked", launch, cmd)
    box.pack_start(btn, False, False, 0)
box.pack_start(status, False, False, 0)
win.show_all()
Gtk.main()
