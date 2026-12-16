"""First-run and preferences dialog for the downloadable Linux application."""

import json
import subprocess
from pathlib import Path
from tkinter import BooleanVar, StringVar, Tk, filedialog, messagebox, ttk

from .client import launch


def run():
    base = Path(__file__).resolve().parents[1]
    site = json.loads((base / "site.json").read_text())
    path = Path.home() / ".config/allmachine/preferences.json"
    settings = json.loads(path.read_text()) if path.exists() else {}
    while True:
        if settings:
            if not launch({**settings, **site}):
                return
        settings = preferences(settings, site, path)
        if not settings:
            return


def preferences(settings, site, path):
    window = Tk()
    window.title("Allmachine · Preferences")
    panel = ttk.Frame(window, padding=20)
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text="Allmachine", font=("sans", 18, "bold")).pack(anchor="w")
    ttk.Label(panel, text=site["url"]).pack(anchor="w", pady=(0, 12))
    kind = StringVar(value=settings.get("kind", "browser"))
    for key, title in (
        ("browser", "Browser access only"),
        ("nas", "Mounted NAS share"),
        ("local", "Local folder"),
    ):
        ttk.Radiobutton(panel, variable=kind, value=key, text=title).pack(
            anchor="w", pady=3
        )
    root = StringVar(value=settings.get("root", "/mnt/projects"))
    editor = StringVar(value=(settings.get("editor") or [""])[0])

    def field(text, var, chooser):
        ttk.Label(panel, text=text).pack(anchor="w", pady=(10, 2))
        row = ttk.Frame(panel)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=var, width=38).pack(
            side="left", expand=True, fill="x"
        )

        def pick():
            selected = chooser()
            if selected:
                var.set(selected)

        ttk.Button(row, text="Browse", command=pick).pack(side="right")

    field("Project folder", root, filedialog.askdirectory)
    field("Editor executable (optional)", editor, filedialog.askopenfilename)
    check_updates = BooleanVar(value=settings.get("check_updates", True))
    ttk.Checkbutton(
        panel, text="Check for launcher updates on startup", variable=check_updates
    ).pack(anchor="w", pady=(12, 0))
    saved = []

    def save():
        cfg = {
            "kind": kind.get(),
            "check_updates": check_updates.get(),
            "root": root.get(),
            "editor": [editor.get()] if editor.get() else [],
        }
        try:
            if editor.get() and not Path(editor.get()).is_absolute():
                raise ValueError("Select the editor's full path.")
            if kind.get() != "browser":
                folder = Path(root.get())
                if not folder.is_absolute() or not folder.is_dir():
                    raise ValueError("Select an existing folder.")
                if kind.get() == "nas":
                    next(folder.iterdir(), None)
                    fs = json.loads(
                        subprocess.check_output(
                            [
                                "findmnt",
                                "-J",
                                "-T",
                                str(folder),
                                "-o",
                                "SOURCE,TARGET,FSTYPE",
                            ]
                        )
                    )["filesystems"][0]
                    if fs["fstype"] not in ("nfs", "nfs4", "smb3", "cifs"):
                        raise ValueError("Choose a mounted NAS folder.")
                    cfg.update(source=fs["source"], mount=fs["target"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cfg))
            saved.append(cfg)
            window.destroy()
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            messagebox.showerror("Allmachine", str(e))

    ttk.Button(panel, text="Save and open", command=save).pack(anchor="e", pady=(18, 0))
    window.mainloop()
    return saved[0] if saved else None
