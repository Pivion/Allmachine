"""Local project launcher, separate from the optional background worker."""

import subprocess
import threading
import webbrowser
from queue import SimpleQueue

from .common import projects, web_url


def launch(config):
    import tkinter as tk
    from pathlib import Path
    from tkinter import ttk

    portal = web_url(config["url"], origin=True, demo=True, lan=True)
    desktop = web_url(config["desktop"], demo=True, lan=True) + "/"
    editor = config.get("editor", [])
    if editor and (not isinstance(editor, list) or not Path(editor[0]).is_absolute()):
        raise ValueError("Set editor to an argument array with an absolute executable")
    root = tk.Tk()
    root.title("Allmachine")
    root.geometry("530x430")
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    top = ttk.Frame(frame)
    top.pack(fill="x")
    ttk.Label(top, text="Allmachine", font=("sans", 17, "bold")).pack(side="left")
    ttk.Button(
        top, text="Agent desktop", command=lambda: webbrowser.open(desktop)
    ).pack(side="right")
    ttk.Button(top, text="Dashboard", command=lambda: webbrowser.open(portal)).pack(
        side="right"
    )
    status = tk.StringVar()
    ttk.Label(frame, textvariable=status, wraplength=420).pack(anchor="w", pady=10)
    listing = tk.Listbox(frame, selectmode="browse", exportselection=False)
    listing.pack(fill="both", expand=True)
    bar = ttk.Frame(frame)
    bar.pack(fill="x", pady=(12, 0))
    messages = SimpleQueue()

    def access(app=None):
        if config.get("kind") == "browser":
            status.set("Browser access · Open the dashboard or agent desktop above.")
            return
        pick = listing.curselection()
        if app and not pick:
            return
        selected = listing.get(pick[0]) if pick else ""
        status.set("Checking project storage…")

        def check():
            try:
                paths = projects(config, demo=config.get("kind") == "local")
                if app:
                    subprocess.Popen([*app, str(paths[selected])])
                messages.put((list(paths), selected, None))
            except Exception as exc:
                messages.put(([], None, str(exc)))

        threading.Thread(target=check, daemon=True).start()

    def update():
        while not messages.empty():
            names, selected, error = messages.get()
            listing.delete(0, tk.END)
            if error:
                status.set("Storage unavailable · " + error)
            else:
                status.set(f"{config['root']}   ·   {len(names)} projects")
                for name in names:
                    listing.insert(tk.END, name)
                if names:
                    listing.selection_set(
                        names.index(selected) if selected in names else 0
                    )
        root.after(100, update)

    folder = ["/usr/bin/xdg-open"]
    ttk.Button(bar, text="Refresh", command=access).pack(side="left")
    if editor:
        ttk.Button(bar, text="Open editor", command=lambda: access(editor)).pack(
            side="right"
        )
    ttk.Button(bar, text="Open folder", command=lambda: access(folder)).pack(
        side="right"
    )
    listing.bind("<Double-1>", lambda event: access(editor or folder))
    access()
    update()
    prefs = []

    def change():
        prefs.append(True)
        root.destroy()

    if "kind" in config:
        from .updates import update_bar

        update_bar(root, frame, config)
        ttk.Button(bar, text="Preferences", command=change).pack(side="left")
    root.mainloop()
    return bool(prefs)
