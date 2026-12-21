#!/usr/bin/python3
"""A desktop-native application chooser for the shared Selkies session."""

import os
import shutil
import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

Gtk.Settings.get_default().set_property("gtk-icon-theme-name", "Adwaita")
home = Path.home()
win = Gtk.Window(title="Allmachine")
win.set_default_size(440, 370)
win.set_position(Gtk.WindowPosition.CENTER)
win.set_border_width(24)
win.connect("destroy", Gtk.main_quit)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
win.add(box)
title = Gtk.Label(xalign=0)
title.set_markup("<big><b>Allmachine workspace</b></big>")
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
    if name == "Hermes Desktop" and os.environ.get("ENABLE_HERMES") != "1":
        continue
    if cmd[0] == "pcmanfm-qt" and os.environ.get("SHARED_WORKSPACE") != "1":
        continue
    if name != "Hermes Desktop" and not shutil.which(cmd[0]):
        continue
    btn = Gtk.Button(label=name)
    btn.set_size_request(340, 48)
    btn.connect("clicked", launch, cmd)
    box.pack_start(btn, False, False, 0)


def applications(_):
    dialog = Gtk.Dialog(title="Installed applications", transient_for=win)
    dialog.add_button("Close", Gtk.ResponseType.CLOSE)
    dialog.set_default_size(440, 470)
    panel = dialog.get_content_area()
    panel.set_spacing(12)
    panel.set_border_width(14)
    # Keep this dialog text-only. Loading theme icons through the sandboxed
    # SVG loader can abort GTK inside restricted desktop containers.
    search = Gtk.Entry()
    search.set_placeholder_text("Find an application")
    panel.pack_start(search, False, False, 0)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    panel.pack_start(scroll, True, True, 0)
    rows = Gtk.ListBox()
    scroll.add(rows)
    for app in sorted(
        Gio.AppInfo.get_all(), key=lambda x: x.get_display_name().casefold()
    ):
        if not app.should_show() or (app.get_id() or "").startswith("allmachine"):
            continue
        row = Gtk.ListBoxRow()
        row.app = app
        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        line.set_border_width(7)
        line.add(Gtk.Label(label=app.get_display_name(), xalign=0))
        row.add(line)
        rows.add(row)
    rows.set_filter_func(
        lambda row: (
            search.get_text().casefold() in row.app.get_display_name().casefold()
        )
    )
    search.connect("changed", lambda *_: rows.invalidate_filter())

    def start(_, row):
        try:
            row.app.launch([], None)
            status.set_text("Opening " + row.app.get_display_name() + "…")
        except GLib.Error as exc:
            status.set_text("Application could not open. " + exc.message[:120])
        dialog.response(Gtk.ResponseType.CLOSE)

    rows.connect("row-activated", start)
    dialog.show_all()
    search.grab_focus()
    dialog.run()
    dialog.destroy()


installed_button = Gtk.Button(label="Installed applications")
installed_button.connect("clicked", applications)
box.pack_start(installed_button, False, False, 0)


def software(_):
    subprocess.Popen(
        ["/usr/local/bin/allmachine-software"], cwd=home, start_new_session=True
    )
    status.set_text("Opening Software…")


software_button = Gtk.Button(label="Software · install Ubuntu packages")
software_button.connect("clicked", software)
box.pack_start(software_button, False, False, 0)


def guide(_):
    dialog = Gtk.Dialog(title="Using Allmachine with any agent", transient_for=win)
    dialog.add_button("Close", Gtk.ResponseType.CLOSE)
    dialog.set_default_size(580, 420)
    contents = Path("/opt/allmachine/container/allmachine/SKILL.md").read_text()
    view = Gtk.TextView(
        editable=False,
        wrap_mode=Gtk.WrapMode.WORD,
        left_margin=18,
        right_margin=18,
        top_margin=18,
    )
    view.get_buffer().set_text(contents)
    scroll = Gtk.ScrolledWindow()
    scroll.add(view)
    dialog.get_content_area().pack_start(scroll, True, True, 0)
    dialog.show_all()
    dialog.run()
    dialog.destroy()


guide_button = Gtk.Button(label="Guide for any agent")
guide_button.connect("clicked", guide)
box.pack_start(guide_button, False, False, 0)
box.pack_start(status, False, False, 0)
win.show_all()
Gtk.main()
