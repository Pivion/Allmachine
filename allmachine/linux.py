"""Linux desktop frontend. Networking and filesystem probes run off the UI thread."""

import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from queue import Empty, SimpleQueue

from . import client, updates
from .common import load, projects
from .worker import Resources

try:
    from PySide6 import QtCore as C
    from PySide6 import QtGui as G
    from PySide6 import QtWidgets as W
except ImportError:
    C = G = W = None


STYLE = """
QWidget{background:#f5f8f6;color:#173c35;font-size:14px;}
QFrame#sidebar,QFrame#sidebar QWidget{background:#103f36;color:#d9f4e9}
QFrame#sidebar QPushButton{text-align:left;padding:11px 15px;border:none;color:#c2e0d5;font-weight:600}
QFrame#sidebar QPushButton:checked,QFrame#sidebar QPushButton:hover{background:#285e51;color:white}
QFrame#sidebar QLabel#brand{color:#f2fff9;font-size:22px;font-weight:700}
QFrame#sidebar QLabel#subtle{font-size:12px;color:#a6d8c6}
QLabel#heading{font-size:26px;font-weight:700;letter-spacing:-0.8px}
QLabel#section{font-size:16px;font-weight:650}
QLabel#subtle{color:#536e65;font-size:13px}
QLabel#notice{color:#185343;background:#e1f1ea;border-radius:8px;padding:10px}
QLabel#warning{background:#ffeadc;color:#8e421f;border-radius:8px;padding:10px}
QPushButton{border:1px solid #bfd4ca;background:white;border-radius:8px;padding:9px 14px;font-weight:550}
QPushButton:hover{background:#e8f4ee} QPushButton:disabled{color:#869d94;background:#f1f5f4}
QPushButton#primary{background:#14624f;color:white;border:1px solid #14624f}
QPushButton#primary:hover{background:#0d493c} QPushButton#primary:disabled{background:#7d9d90;border-color:#7d9d90}
QLineEdit,QComboBox,QSpinBox,QListWidget{padding:9px;border-radius:8px;border:1px solid #c8d9d2;background:white;selection-background-color:#175c4c;selection-color:white}
QLineEdit:focus,QComboBox:focus,QListWidget:focus{border-color:#40826e}
QComboBox QAbstractItemView{background:white;selection-background-color:#d6ede1;selection-color:#163c34}
QListWidget{padding:6px;outline:none}
QListWidget::item{padding:10px;border-radius:6px} QListWidget::item:selected{color:#125445;background:#d9efe5}
QProgressBar{border:0;border-radius:4px;background:#dce7e1;max-height:8px}
QProgressBar::chunk{background:#249174;border-radius:4px}
QCheckBox{spacing:8px} QScrollArea{border:0}
QToolTip{color:#173c35;background:white}
"""


def text(value="", style=""):
    w = W.QLabel(value)
    w.setTextFormat(C.Qt.PlainText)
    w.setWordWrap(True)
    w.setObjectName(style)
    return w


def button(name, callback, primary=False):
    w = W.QPushButton(name)
    if primary:
        w.setObjectName("primary")
    w.clicked.connect(lambda checked=False: callback())
    return w


def line(hint=""):
    w = W.QLineEdit()
    w.setPlaceholderText(hint)
    w.setClearButtonEnabled(True)
    return w


def row(*items):
    layout = W.QHBoxLayout()
    layout.setSpacing(9)
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, tuple):
            layout.addWidget(*item)
        else:
            layout.addWidget(item)
    return layout


def checkbox(title, value=False):
    w = W.QCheckBox(title)
    w.setChecked(value)
    return w


def choose(title, question):
    return (
        W.QMessageBox.question(
            None,
            title,
            question,
            W.QMessageBox.Yes | W.QMessageBox.No,
            W.QMessageBox.No,
        )
        == W.QMessageBox.Yes
    )


def app_icon():
    pix = G.QPixmap(64, 64)
    pix.fill(C.Qt.transparent)
    painter = G.QPainter(pix)
    painter.setRenderHint(G.QPainter.Antialiasing)
    painter.setPen(C.Qt.NoPen)
    painter.setBrush(G.QColor("#155d4d"))
    painter.drawRoundedRect(1, 1, 62, 62, 16, 16)
    painter.setPen(
        G.QPen(G.QColor("#9ae7c7"), 5, C.Qt.SolidLine, C.Qt.RoundCap, C.Qt.RoundJoin)
    )
    for y in (22, 34, 46):
        painter.drawPolyline(
            G.QPolygon([C.QPoint(13, y), C.QPoint(32, y - 10), C.QPoint(51, y)])
        )
    painter.end()
    return G.QIcon(pix)


class Window(W.QWidget if W else object):
    def __init__(self, base, config_dir, site):
        super().__init__()
        self.base = base
        self.site = site
        self.path = config_dir / "preferences.json"
        self.key_path = config_dir / "machine.json"
        self.cfg = client.settings(self.path, site)
        self.machine = (
            json.loads(self.key_path.read_text()) if self.key_path.exists() else {}
        )
        self.portal = None
        self.profile = {}
        self.nearby = False
        self.closing = False
        self.polling = False
        self.generation = 0
        self.auto_pending = False
        self.list_id = 0
        self.paths = {}
        self.connections = {}
        self.tunnels = {}
        self.mount_links = client.MountLinks(config_dir, Path.home())
        self.shortcuts = {}
        self.setting_up = False
        self.registering = False
        self.pending = SimpleQueue()
        self.sampler = Resources()
        self.worker = None
        self.screen = None
        self.stop_event = threading.Event()
        self.info = None
        self.installing = False
        self.setWindowTitle("Allmachine")
        self.setWindowIcon(app_icon())
        self.resize(920, 740)
        self.setMinimumSize(780, 600)
        self.setStyleSheet(STYLE)
        box = W.QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        sidebar = W.QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(204)
        nav = W.QVBoxLayout(sidebar)
        nav.setContentsMargins(16, 28, 16, 22)
        nav.setSpacing(7)
        nav.addWidget(text(" Allmachine", "brand"))
        self.route_label = text("  Disconnected", "subtle")
        nav.addWidget(self.route_label)
        nav.addSpacing(22)
        self.stack = W.QStackedWidget()
        self.links = []
        self.pages = {}
        for name, make in (
            ("Connection", self.connection_page),
            ("Projects", self.projects_page),
            ("Machines", self.machines_page),
            ("Worker", self.worker_page),
            ("Preferences", self.preferences_page),
        ):
            tab = button(name, lambda n=name: self.go(n))
            tab.setCheckable(True)
            nav.addWidget(tab)
            self.links.append(tab)
            page = W.QWidget()
            layout = W.QVBoxLayout(page)
            layout.setContentsMargins(30, 26, 30, 20)
            layout.setSpacing(12)
            layout.addWidget(text(name, "heading"))
            make(layout)
            scroll = W.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.pages[name] = self.stack.addWidget(scroll)
        nav.addStretch()
        self.account = text("  Signed out", "subtle")
        nav.addWidget(self.account)
        self.web = button("Dashboard  ↗", self.open_dashboard)
        self.desktop = button("Agent desktop  ↗", self.open_desktop)
        nav.addWidget(self.web)
        nav.addWidget(self.desktop)
        nav.addWidget(text("  Launcher " + updates.VERSION, "subtle"))
        box.addWidget(sidebar)
        right = W.QVBoxLayout()
        right.setSpacing(0)
        right.addWidget(self.stack, 1)
        self.notice = text(
            "Sign in to discover projects and machines, or use local folders.", "notice"
        )
        self.notice.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.notice.setMaximumHeight(95)
        notice_row = row(self.notice)
        notice_row.setContentsMargins(28, 0, 28, 18)
        right.addLayout(notice_row)
        box.addLayout(right, 1)
        self.init_tray()
        try:
            self.mount_links.remove()
        except (OSError, ValueError) as exc:
            self.report(f"Could not clean up folder shortcuts. {exc}", True)
        self.timer = C.QTimer(self)
        self.timer.timeout.connect(self.drain)
        self.timer.start(90)
        self.heartbeat = C.QTimer(self)
        self.heartbeat.timeout.connect(self.monitor)
        self.heartbeat.start(3000)
        self.last_sync = 0
        self.refresh_places()
        self.worker_controls()
        self.go("Connection")
        self.monitor()
        if self.cfg["check_updates"]:
            self.check_update(True)

    def go(self, name):
        self.stack.setCurrentIndex(self.pages[name])
        for item in self.links:
            item.setChecked(item.text() == name)

    def report(self, message, error=False):
        self.notice.setText(str(message)[:350])
        self.notice.setObjectName("warning" if error else "notice")
        self.notice.style().polish(self.notice)

    def background(self, job, ok, fail=None):
        def work():
            try:
                result = job()
                self.pending.put((ok, result))
            except Exception as exc:
                self.pending.put((fail or self.failed, exc))

        threading.Thread(target=work, daemon=True).start()

    def failed(self, exc):
        self.report(str(exc), True)

    def drain(self):
        for _ in range(40):
            try:
                callback, value = self.pending.get_nowait()
            except Empty:
                break
            try:
                callback(value)
            except Exception as exc:
                self.failed(exc)
        marker = self.path.parent / "show-window"
        if marker.is_file():
            marker.unlink(missing_ok=True)
            self.restore()

    def save(self):
        client.private_json(self.path, self.cfg)

    def connection_page(self, p):
        p.addWidget(
            text(
                "Sign in with your dashboard account. Your password is never saved.",
                "subtle",
            )
        )
        self.server = line("https://work.example.com")
        self.server.setText(self.cfg["server"])
        self.username = line("Username")
        self.username.setText(self.cfg.get("username", ""))
        self.password = line("Password")
        self.password.setEchoMode(W.QLineEdit.Password)
        self.password.returnPressed.connect(self.sign_in)
        self.cert_path = line("Optional · certificate for a private HTTPS address")
        self.cert_path.setText(self.cfg.get("cert_path", ""))
        self.mode = W.QComboBox()
        for title, mode in [
            ("Projects and desktop", "files"),
            ("Browser access only", "browser"),
            ("Projects, desktop and worker setup", "worker"),
        ]:
            self.mode.addItem(title, mode)
        self.mode.setCurrentIndex(
            max(0, self.mode.findData(self.cfg.get("mode", "files")))
        )
        self.login = button("Sign in", self.sign_in, True)
        self.signout = button("Sign out", self.sign_out)
        self.signout.hide()
        self.auth_fields = [
            self.server,
            self.username,
            self.password,
            self.mode,
            self.cert_path,
        ]
        for title, field in [
            ("Server address", self.server),
            ("Username", self.username),
            ("Password", self.password),
            ("Use this computer for", self.mode),
        ]:
            p.addWidget(text(title))
            p.addWidget(field)
        self.cert_button = button("Choose certificate", self.pick_cert)
        p.addLayout(row((self.cert_path, 1), self.cert_button))
        p.addLayout(
            row(
                self.login,
                self.signout,
                button("Local projects", lambda: self.go("Projects")),
                None,
            )
        )
        p.addStretch()
        p.addWidget(
            text(
                "Sign in with the public HTTPS address for automatic access at home and away. Shared folders connect through Allmachine.",
                "subtle",
            )
        )

    def pick_cert(self):
        filename, _ = W.QFileDialog.getOpenFileName(
            self,
            "Select the verified LAN certificate",
            "",
            "Certificates (*.crt *.pem)",
        )
        if filename:
            self.cert_path.setText(filename)

    def sign_in(self):
        if self.portal or not self.login.isEnabled():
            return
        try:
            url = client.address(self.server.text())
            name = self.username.text().strip()
            password = self.password.text()
            self.password.clear()
            cert_path = self.cert_path.text().strip()
            if not name or not password:
                raise ValueError("Enter your username and password.")
            portal = client.Portal(
                url, Path(cert_path).read_text() if cert_path else None
            )
        except (ValueError, OSError) as exc:
            self.failed(exc)
            return
        self.login.setEnabled(False)
        for field in [*self.auth_fields, self.cert_button]:
            field.setEnabled(False)
        self.report("Connecting to " + url + "…")
        mode = self.mode.currentData()

        def connect():
            profile = portal.sign_in(name, password)
            return profile, client.reachable(profile)

        def connected(result):
            self.generation += 1
            self.portal = portal
            self.profile, self.nearby = result
            self.cfg.update(server=url, username=name, mode=mode, cert_path=cert_path)
            self.save()
            self.server.setText(url)
            for field in [*self.auth_fields, self.cert_button]:
                field.setEnabled(False)
            self.login.hide()
            self.signout.show()
            self.account.setText(name + " · " + self.profile["me"]["role"])
            self.refresh_route()
            self.refresh_places()
            self.worker_controls()
            self.go("Worker" if mode == "worker" else "Projects")
            self.auto_pending = mode != "browser" and self.auto_worker.isChecked()
            self.report(
                "Signed in. Choose a project location or open the agent desktop."
            )
            self.sync()
            self.auto_mount()
            self.maybe_start()

        def fail(exc):
            for field in [*self.auth_fields, self.cert_button]:
                field.setEnabled(True)
            self.login.setEnabled(True)
            self.failed(exc)

        self.background(connect, connected, fail)

    def sign_out(self, expired=False):
        if self.running():
            self.report("Stop the worker before signing out.", True)
            return
        if (
            self.tunnels
            and not expired
            and not choose(
                "Sign out",
                "Close any open project files first. Sign out and disconnect shared folders?",
            )
        ):
            return
        if self.screen:
            self.screen.stop()
        self.close_shares()
        self.generation += 1
        portal = self.portal
        self.portal = None
        self.profile = {}
        self.nearby = False
        self.polling = False
        self.connections.clear()
        if portal:
            self.background(portal.logout, lambda _: None, lambda _: None)
        for field in [*self.auth_fields, self.cert_button]:
            field.setEnabled(True)
        self.login.show()
        self.login.setEnabled(True)
        self.signout.hide()
        self.account.setText("  Signed out")
        self.server_list.clear()
        self.refresh_route()
        self.refresh_places()
        self.worker_controls()
        self.go("Connection")
        self.report("Signed out. Allmachine folder connections closed.")

    def refresh_route(self):
        mode = self.cfg["route"]
        direct = self.nearby and mode != "remote"
        self.route_label.setText(
            "  "
            + (
                "Direct LAN"
                if direct
                else "LAN unavailable"
                if mode == "direct"
                else "Server address"
            )
            if self.portal
            else "  Disconnected"
        )
        self.desktop.setEnabled(not self.portal or bool(self.profile.get("desktop")))

    def open_site(self, desktop=False):
        if desktop and self.portal and not self.profile.get("desktop"):
            self.report("Desktop access is disabled for this account.", True)
            return
        try:
            origin = (
                self.portal.url
                if self.portal
                else client.web_url(
                    self.cfg["server"], demo=True, lan=True, origin=True
                )
            )
        except ValueError as exc:
            return self.failed(exc)
        profile = self.profile
        mode = self.cfg["route"]

        def open_address(nearby):
            if self.portal is not portal:
                return
            self.nearby = nearby
            self.refresh_route()
            url = client.route(profile, origin, mode, nearby)
            path = profile.get("desktop") or "/desktop/"
            if desktop and path.startswith("https://"):
                url = path
            else:
                url += path if desktop else "/"
            webbrowser.open(url)

        portal = self.portal
        work_here = (
            desktop and portal and self.running() and self.agent_work.isChecked()
        )
        machine = self.machine.get("machine")

        def select_route():
            if work_here:
                try:
                    portal.call("work-target", {"machine": machine})
                except (ValueError, OSError):
                    self.pending.put(
                        (
                            self.failed,
                            ValueError(
                                "Could not select this PC for testing. Specify the machine in your agent request."
                            ),
                        )
                    )
            return client.reachable(profile)

        self.background(select_route, open_address)

    def open_dashboard(self):
        self.open_site()

    def open_desktop(self):
        self.open_site(True)

    def projects_page(self, p):
        p.addWidget(
            text(
                "Connect a server folder once. Allmachine reconnects it when you sign in.",
                "subtle",
            )
        )
        self.locations = W.QComboBox()
        self.locations.currentIndexChanged.connect(self.scan)
        p.addLayout(row((self.locations, 1), button("Refresh", self.refresh_all)))
        self.source_text = text("", "subtle")
        self.source_text.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.connect_button = button(
            "Connect folder", lambda: self.connect_share(), True
        )
        self.remove = button("Forget", self.forget)
        self.local_btn = button("Add local folder", self.add_folder)
        p.addWidget(self.source_text)
        p.addLayout(
            row(
                self.local_btn,
                self.connect_button,
                self.remove,
                None,
            )
        )
        self.files = W.QListWidget()
        self.files.setMinimumHeight(155)
        self.files.itemDoubleClicked.connect(
            lambda _item: self.open_file(bool(self.cfg.get("editor")))
        )
        p.addWidget(self.files, 1)
        self.open_file_btn = button("Open folder", lambda: self.open_file(False), True)
        self.open_editor_btn = button("Open editor", lambda: self.open_file(True))
        p.addLayout(row(self.open_file_btn, self.open_editor_btn, None))

    def refresh_all(self):
        if self.portal:
            self.sync()
        self.scan()

    def refresh_places(self):
        selected = self.locations.currentText()
        self.locations.blockSignals(True)
        self.locations.clear()
        if not self.portal or self.cfg["mode"] != "browser":
            for item in self.profile.get("locations", []):
                title = (
                    ("NAS" if item["kind"].startswith("nas") else "Server")
                    + "   /   "
                    + item["name"]
                )
                self.locations.addItem(title, dict(item, remote=True))
            for item in self.cfg["places"]:
                self.locations.addItem(
                    ("Mounted" if item["kind"] == "nas" else "Local")
                    + "   /   "
                    + item["name"],
                    item,
                )
        if self.locations.findText(selected) >= 0:
            self.locations.setCurrentText(selected)
        self.locations.blockSignals(False)
        self.scan()
        self.worker_roots()

    def add_folder(self):
        folder = W.QFileDialog.getExistingDirectory(
            self, "Select the folder containing your projects"
        )
        if not folder:
            return

        def inspect():
            fs = subprocess.check_output(
                ["findmnt", "-nr", "-T", folder, "-o", "FSTYPE"], timeout=6, text=True
            ).strip()
            if fs in ("nfs", "nfs4", "smb3", "cifs", "fuse.sshfs"):
                raise ValueError(
                    "Choose a local folder, or connect a share listed by your server."
                )
            return dict(root=folder, kind="local")

        def add(item):
            if any(x["root"] == folder for x in self.cfg["places"]):
                raise ValueError("This folder is already listed.")
            item["name"] = Path(folder).name or folder
            self.cfg["places"].append(item)
            self.save()
            self.refresh_places()
            self.locations.setCurrentIndex(self.locations.count() - 1)

        self.background(inspect, add)

    def effective(self, item):
        if not item:
            return None
        return self.connections.get(item["name"]) if item.get("remote") else item

    def scan(self, *_args):
        self.list_id += 1
        seq = self.list_id
        self.files.clear()
        self.paths = {}
        item = self.locations.currentData()
        self.open_file_btn.setEnabled(False)
        self.open_editor_btn.setEnabled(False)
        browser = bool(self.portal and self.cfg["mode"] == "browser")
        approved = self.approval(item)
        self.connect_button.setVisible(bool(approved and not self.effective(item)))
        self.connect_button.setEnabled(
            bool(
                approved
                and item.get("available")
                and item["name"] not in self.tunnels
                and not self.setting_up
            )
        )
        self.remove.setEnabled(
            bool(item and (not item.get("remote") or approved in self.cfg["shares"]))
            and not self.running()
        )
        self.locations.setEnabled(not browser)
        self.local_btn.setEnabled(not browser)
        if not item:
            self.source_text.setText(
                "Browser-only mode. Open the dashboard or desktop from the sidebar."
                if browser
                else "Sign in to discover storage, or add a folder from this PC."
            )
            return
        place = self.effective(item)
        if not place:
            if not item.get("available"):
                msg = "Storage is offline. Check the folder in dashboard settings."
            elif not approved:
                msg = "Folder access is unavailable. Check Settings → General on the server."
            elif item["name"] in self.tunnels:
                msg = "Connecting through Allmachine…"
            else:
                msg = "Connect to work on the server’s files with your local apps. Changes save directly to the shared folder."
            self.source_text.setText(msg)
            return
        self.source_text.setText("Checking " + place["root"] + "…")

        def display(found):
            if seq != self.list_id:
                return
            self.paths = found
            tunnel = self.tunnels.get(item["name"]) if item.get("remote") else None
            route = (
                (
                    "Direct LAN"
                    if tunnel.origin == self.profile.get("lan")
                    else "Server HTTPS"
                )
                + " · "
                if tunnel
                else ""
            )
            shortcut = self.shortcuts.get(item["name"]) if tunnel else None
            self.source_text.setText(
                route
                + str(shortcut or place["root"])
                + " · "
                + str(len(found))
                + " project folders"
            )
            self.files.addItems(list(found))
            if found:
                self.files.setCurrentRow(0)
            self.open_file_btn.setEnabled(bool(found))
            self.open_editor_btn.setEnabled(
                bool(found) and bool(self.cfg.get("editor"))
            )

        def failed(exc):
            if seq == self.list_id:
                self.source_text.setText("Unavailable · " + str(exc))

        self.background(
            lambda: projects(place, demo=place["kind"] == "local"), display, failed
        )

    def open_file(self, edit):
        item = self.files.currentItem()
        place = self.effective(self.locations.currentData())
        if not item or not place:
            return
        name = item.text()
        app = self.cfg.get("editor") if edit else ["/usr/bin/xdg-open"]

        def launch():
            folder = projects(place, demo=place["kind"] == "local")[name]
            subprocess.Popen([*app, str(folder)], start_new_session=True)

        self.background(launch, lambda _: self.report("Opened " + name + "."))

    def approval(self, item):
        if not item or not item.get("share") or not self.portal:
            return None
        return dict(
            server=self.portal.url, user=self.profile["me"]["name"], share=item["share"]
        )

    def drop_share(self, name):
        tunnel = self.tunnels.pop(name, None)
        place = self.connections.pop(name, None)
        self.shortcuts.pop(name, None)
        if tunnel:
            tunnel.stop()
        if place:
            try:
                self.mount_links.remove(place["mount"])
            except (OSError, ValueError) as exc:
                self.report(f"Could not remove the shortcut for {name}. {exc}", True)

    def close_shares(self):
        for name in list(self.tunnels):
            self.drop_share(name)

    def forget(self):
        item = self.locations.currentData()
        if not item or self.running():
            return
        if not choose(
            "Forget location",
            "Close files first. Disconnect and forget this folder on this computer? Your project files will stay on the server."
            if item.get("remote")
            else "Forget this local folder? No files will be deleted.",
        ):
            return
        if item.get("remote"):
            approved = self.approval(item)
            if approved in self.cfg["shares"]:
                self.cfg["shares"].remove(approved)
            self.drop_share(item["name"])
        else:
            self.cfg["places"].remove(item)
        self.save()
        self.refresh_places()

    def auto_mount(self):
        if not self.portal or self.cfg["mode"] == "browser" or self.setting_up:
            return
        for item in self.profile.get("locations", []):
            if (
                item.get("available")
                and self.approval(item) in self.cfg["shares"]
                and item["name"] not in self.tunnels
            ):
                self.connect_share(item)

    def setup_connection(self, after=None):
        if self.setting_up:
            return
        missing = client.requirements()
        if not missing:
            self.report("Folder connection components are installed.")
            if after:
                after()
            return
        if not choose(
            "Set up folder access",
            "Install the missing components on this PC? Linux may request administrator approval for system packages. Python dependencies install for your user.\n\n"
            + ", ".join(missing),
        ):
            return
        self.setting_up = True
        self.report("Installing folder connection components…")
        self.scan()

        def done(_):
            self.setting_up = False
            self.scan()
            self.report("Folder access is ready.")
            if after:
                after()

        def failed(exc):
            self.setting_up = False
            self.scan()
            self.failed(exc)

        self.background(lambda: client.setup_tools(missing), done, failed)

    def connect_share(self, item=None, remember=True):
        manual = item is None
        item = item or self.locations.currentData()
        approval = self.approval(item)
        if not approval or self.setting_up or item["name"] in self.tunnels:
            return
        portal = self.portal
        profile = self.profile
        name = item["name"]
        if client.requirements():
            if manual:

                def retry():
                    if (
                        self.portal is portal
                        and self.approval(self.locations.currentData()) == approval
                    ):
                        self.connect_share()

                self.setup_connection(retry)
            else:
                self.report(
                    "Choose Connect folder to install missing components on this PC."
                )
            return
        tunnel = client.Share(portal.url, item["share"], approval["user"])
        self.tunnels[name] = tunnel
        self.report("Connecting to " + name + "…")
        self.scan()
        mode = self.cfg["route"]

        def connected(place):
            if self.tunnels.get(name) is not tunnel or self.portal is not portal:
                tunnel.stop()
                return
            if remember and approval not in self.cfg["shares"]:
                self.cfg["shares"].append(approval)
                self.save()
            self.connections[name] = dict(place, name=name)
            self.report(
                "Connected to "
                + name
                + (
                    ". This folder will reconnect after sign-in."
                    if remember
                    else " for this work session."
                )
            )
            try:
                self.shortcuts[name] = self.mount_links.add(name, place)
            except (OSError, ValueError) as exc:
                self.report(
                    f"Connected to {name}, but could not create a shortcut. {exc}", True
                )
            self.refresh_places()
            self.maybe_start()

        def failed(exc):
            if self.tunnels.get(name) is tunnel:
                self.drop_share(name)
                self.scan()
                self.failed(exc)

        self.background(lambda: tunnel.start(portal, profile, mode), connected, failed)

    def machines_page(self, p):
        p.addWidget(text("This computer", "section"))
        self.bars = {}
        for title, key in [
            ("CPU", "cpu"),
            ("Memory", "memory"),
            ("System disk", "disk"),
        ]:
            bar = W.QProgressBar()
            bar.setTextVisible(False)
            caption = text("—")
            caption.setMinimumWidth(45)
            lab = text(title)
            lab.setFixedWidth(97)
            p.addLayout(row(lab, (bar, 1), caption))
            self.bars[key] = bar, caption
        p.addSpacing(12)
        p.addLayout(
            row(
                text("Connected machines", "section"),
                None,
                button("Refresh", self.sync),
            )
        )
        self.server_list = W.QListWidget()
        p.addWidget(self.server_list, 1)
        p.addWidget(
            text(
                "Registered workers report usage while connected. Use the dashboard to run approved tasks.",
                "subtle",
            )
        )

    def monitor(self):
        data = self.sampler.read()
        for key, (bar, caption) in self.bars.items():
            bar.setValue(data.get(key, 0))
            caption.setText(str(data[key]) + "%" if key in data else "—")
        for name, tunnel in list(self.tunnels.items()):
            if name in self.connections and not tunnel.alive():
                self.drop_share(name)
                self.refresh_places()
                self.report(
                    "Lost connection to "
                    + name
                    + ". Reconnecting… Reopen files after a disconnect.",
                    True,
                )
        if self.portal and time.monotonic() - self.last_sync >= 9:
            self.sync()
        self.worker_controls()

    def sync(self):
        portal = self.portal
        if not portal or self.polling:
            return
        self.last_sync = time.monotonic()
        self.polling = True

        def fetch():
            profile = portal.call("client-info")
            return profile, portal.call("state")["machines"], client.reachable(profile)

        def display(result):
            if self.portal is not portal:
                return
            self.polling = False
            profile, machines, nearby = result

            def roots(data):
                return [
                    (
                        item["name"],
                        item["kind"],
                        item.get("share"),
                        item.get("available"),
                    )
                    for item in data["locations"]
                ]

            changed = roots(profile) != roots(self.profile)
            self.nearby = nearby
            if changed:
                for old in self.profile.get("locations", []):
                    if not any(
                        all(
                            old.get(k) == new.get(k)
                            for k in ("name", "kind", "share", "available")
                        )
                        for new in profile["locations"]
                    ):
                        self.drop_share(old["name"])
            self.profile = profile
            self.refresh_route()
            if changed:
                self.refresh_places()
            self.auto_mount()
            self.server_list.clear()
            for item in machines:
                values = item.get("metrics", {})
                usage = "    ".join(
                    title + " " + str(values[key]) + "%"
                    for key, title in (
                        ("cpu", "CPU"),
                        ("memory", "RAM"),
                        ("disk", "Disk"),
                    )
                    if key in values
                )
                self.server_list.addItem(
                    item["name"]
                    + "    ·    "
                    + ("Online    " + usage if item["online"] else "Offline")
                )

        def failed(exc):
            if self.portal is portal:
                self.polling = False
                self.server_list.clear()
                self.route_label.setText("  Reconnecting…")
                if isinstance(exc, PermissionError) and not self.running():
                    self.sign_out(expired=True)
                self.failed(exc)

        self.background(fetch, display, failed)

    def worker_page(self, p):
        p.addWidget(text("Register this computer", "section"))
        self.machine_id = line("Machine ID")
        default = (
            re.sub("[^a-z0-9_-]", "-", socket.gethostname().lower())[:45].strip("-_")
            or "pc"
        )
        self.machine_id.setText(default)
        self.machine_name = line("Display name")
        self.machine_name.setText(socket.gethostname())
        self.register_btn = button("Register", self.register, True)
        self.import_btn = button("Import file", self.import_file)
        self.registration = row(
            (self.machine_id, 1),
            (self.machine_name, 1),
            self.register_btn,
            self.import_btn,
        )
        p.addLayout(self.registration)
        self.worker_note = text("", "subtle")
        p.addWidget(self.worker_note)
        self.screen_btn = button("Share desktop", self.toggle_screen)
        self.screen_state = text("Desktop sharing is off", "subtle")
        self.forget_display_btn = button("Forget display", self.forget_display)
        self.forget_display_btn.setToolTip(
            "Stop sharing first to reset the saved COSMIC display choice."
        )
        p.addLayout(
            row(self.screen_btn, (self.screen_state, 1), self.forget_display_btn)
        )
        self.worker_source = W.QComboBox()
        self.worker_source.currentIndexChanged.connect(self.render_tasks)
        p.addWidget(text("Approved shared folder"))
        p.addWidget(self.worker_source)
        self.agent_work = checkbox(
            "Enable work · allow server agents to run any command on this PC",
            self.cfg.get("agent_work", False),
        )
        p.addWidget(self.agent_work)
        p.addWidget(
            text(
                "Agents can open shared projects automatically and run any command as your Linux user. Anyone on the shared desktop can submit commands. Stop the worker to turn off access.",
                "subtle",
            )
        )
        self.agent_work.toggled.connect(self.change_work)
        self.tasks = W.QListWidget()
        self.tasks.setMinimumHeight(78)
        p.addWidget(self.tasks, 1)
        self.new_task = button("Add task", self.add_task)
        self.del_task = button("Remove task", self.remove_task)
        self.timeout = W.QSpinBox()
        self.timeout.setRange(1, 86400)
        self.timeout.setValue(self.cfg.get("timeout", 1800))
        self.timeout.setSuffix(" sec")
        p.addLayout(
            row(self.new_task, self.del_task, None, text("Timeout"), self.timeout)
        )
        self.metrics = checkbox(
            "Report system details, CPU, memory and disk usage",
            self.cfg["worker_metrics"],
        )
        self.auto_worker = checkbox(
            "Start worker after signing in", self.cfg.get("auto_worker", False)
        )
        p.addLayout(row(self.metrics, self.auto_worker))
        self.start_btn = button("Start worker", self.toggle_worker, True)
        self.clear_key = button("Forget registration", self.forget_machine)
        p.addLayout(row(self.start_btn, self.clear_key, None))
        self.worker_state = text("Stopped", "notice")
        p.addWidget(self.worker_state)
        p.addWidget(
            text(
                "Named tasks remain available from the dashboard. Agent commands require work mode. Stop the worker to edit permissions.",
                "subtle",
            )
        )
        self.auto_worker.toggled.connect(self.save_worker_choices)
        self.metrics.toggled.connect(self.save_worker_choices)
        self.timeout.valueChanged.connect(self.save_worker_choices)
        self.worker_source.currentIndexChanged.connect(self.save_worker_choices)

    def sharing(self):
        return self.screen is not None

    def setup_vnc(self, after=None):
        if self.setting_up or self.installing or self.sharing():
            return
        missing = client.screen_requirements()
        session = "Wayland" if client.wayland() else "X11"
        if not missing:
            self.report(f"TigerVNC and WebSockets are ready for {session}.")
            if after:
                after()
            return
        cosmic = "cosmic_vnc" in missing
        origin = self.update_origin() if cosmic else None
        portable = cosmic or "ubuntu_wayland_vnc" in missing
        try:
            command = [] if portable else client.packages(missing)
        except ValueError as exc:
            self.failed(exc)
            return
        components = [command[-1]] if command else []
        if portable:
            components.append(f"TigerVNC {client.VNC_RELEASE} (w0vncserver)")
        if "websockets" in missing:
            components.append("Python WebSockets")
        if cosmic:
            details = f"Allmachine will download the COSMIC-compatible TigerVNC build from {origin}, verify its checksum and install it for your user."
        elif portable:
            details = "Allmachine will download the official Ubuntu package from SourceForge, verify its checksum and install only the Wayland server for your user."
        else:
            details = "Linux may request administrator approval."
        if not choose(
            "Install VNC tools?",
            f"Install {', '.join(components)} for {session} on this computer? {details} Desktop sharing stays off.",
        ):
            return
        self.setting_up = True
        self.report("Installing VNC tools…")
        self.worker_controls()
        self.scan()

        def finished(error):
            self.setting_up = False
            self.worker_controls()
            self.scan()
            if error:
                self.failed(error)
                return
            self.report(f"TigerVNC and WebSockets are ready for {session}.")
            if after:
                after()

        self.background(
            (lambda: client.setup_screen(origin)) if cosmic else client.setup_screen,
            finished,
            finished,
        )

    def forget_display(self):
        if self.sharing() or not self.machine:
            return
        if not choose(
            "Forget display?",
            "Ask which display to share the next time a dashboard viewer connects to this PC?",
        ):
            return
        try:
            client.display_choice(self.machine).unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            self.failed(exc)
            return
        self.worker_controls()
        self.report("Display choice cleared. COSMIC will ask again.")

    def toggle_screen(self):
        if self.screen:
            self.screen.stop()
            self.screen_state.setText("Stopping desktop sharing…")
            return
        if (
            not self.portal
            or not self.machine
            or self.machine["server"] != self.portal.url
        ):
            self.report("Sign in and register this computer under Worker first.", True)
            return
        if client.screen_requirements():
            self.setup_vnc(self.toggle_screen)
            return
        prompt = (
            "In COSMIC, select one display and choose Always allow to remember it, or Allow once to be asked again. Stop sharing to use Forget display."
            if client.cosmic_session()
            else "Approve the Linux screen-sharing prompt if shown."
        )
        if not choose(
            "Share this desktop?",
            "Authorized dashboard users will be able to see and control your current Linux session until you stop sharing or quit. "
            + prompt,
        ):
            return
        screen = client.ScreenShare()
        self.screen = screen
        machine = dict(self.machine)
        cert = self.portal.certificate
        self.screen_state.setText("Preparing desktop sharing…")
        self.worker_controls()

        def notify(message):
            def update(text):
                if self.screen is screen:
                    self.screen_state.setText(text)
                    self.tray.setToolTip("Allmachine · " + text)

            self.pending.put((update, message))

        def share():
            if not screen.stop_event.is_set():
                screen.serve(machine, cert, notify)

        def done(error):
            if self.screen is screen:
                self.screen = None
                self.screen_state.setText(
                    str(error) if error else "Desktop sharing is off"
                )
                self.tray.setToolTip("Allmachine")
                self.worker_controls()
                if error:
                    self.failed(error)

        self.background(share, done, done)

    def change_work(self, enabled):
        if enabled and not choose(
            "Enable work on this PC?",
            "All users and agents on the shared server desktop will be able to run any command as your Linux account while this worker is running. They can read, change or delete files outside the project. Only enable this for a server and users you trust.",
        ):
            self.agent_work.setChecked(False)
            return
        self.cfg["agent_work"] = enabled
        self.save()

    def running(self):
        return bool(self.worker and self.worker.is_alive())

    def worker_controls(self):
        active = self.running()
        valid = self.machine.get("server") == self.cfg["server"]
        registered = bool(self.machine)
        allowed = bool(self.portal and self.profile.get("can_register"))
        self.register_btn.setEnabled(
            allowed and not registered and not active and not self.registering
        )
        self.import_btn.setEnabled(
            not active and not registered and not self.registering
        )
        self.vnc_btn.setEnabled(
            not self.setting_up and not self.sharing() and not self.installing
        )
        self.screen_btn.setText("Stop sharing" if self.sharing() else "Share desktop")
        self.screen_btn.setEnabled(
            self.sharing()
            or bool(
                valid
                and self.portal
                and self.profile.get("can_share")
                and not self.setting_up
                and not self.installing
            )
        )
        self.forget_display_btn.setVisible(registered and client.cosmic_session())
        self.forget_display_btn.setEnabled(not self.sharing() and not self.installing)
        self.clear_key.setEnabled(registered and not active and not self.sharing())
        self.machine_id.setEnabled(not registered)
        self.machine_name.setEnabled(not registered)
        if registered:
            self.machine_id.setText(self.machine["machine"])
            self.machine_name.setText(self.machine["name"])
        self.worker_note.setText(
            (
                "Registered · " + self.machine["server"]
                if valid
                else "This machine is registered with a different server."
            )
            if registered
            else "Sign in as an admin or import a private worker file from Settings → Machines."
        )
        self.start_btn.setText("Stop worker" if active else "Start worker")
        self.start_btn.setEnabled((active or valid) and not self.installing)
        self.worker_source.setEnabled(not active)
        for obj in [self.new_task, self.del_task]:
            obj.setEnabled(not active and bool(self.worker_source.currentData()))
        self.agent_work.setEnabled(not active)
        self.timeout.setEnabled(not active)
        self.metrics.setEnabled(not active)
        self.install_btn.setEnabled(
            not active
            and not self.sharing()
            and not self.installing
            and not self.setting_up
            and not self.checking
        )
        self.install_btn.setToolTip(
            "Stop the worker and screen sharing to install."
            if active or self.sharing()
            else ""
        )

    def register(self):
        if not self.portal or self.machine:
            return
        portal = self.portal
        name = self.machine_name.text().strip()
        body = dict(op="create", id=self.machine_id.text().strip(), name=name)
        if not choose(
            "Register this computer",
            "Add "
            + name
            + " to "
            + portal.url
            + " and store its worker key privately on this PC? Start the worker separately to make it available.",
        ):
            return
        self.registering = True
        self.worker_controls()

        def failed(exc):
            self.registering = False
            self.failed(exc)
            self.worker_controls()

        def done(reply):
            self.registering = False
            self.set_machine(portal.url, reply["id"], name, reply["key"])
            self.sync()

        self.background(lambda: portal.call("machine", body), done, failed)

    def import_file(self):
        path, _ = W.QFileDialog.getOpenFileName(
            self, "Private worker file", "", "Worker (*.toml)"
        )
        if not path:
            return
        try:
            cfg = load(path)
            url = client.address(cfg["url"])
            if url != self.cfg["server"]:
                raise ValueError("Choose a worker file for the connected server.")
            if choose(
                "Import machine",
                "Use the worker key for "
                + cfg["machine"]
                + "? Project paths and commands must be approved here separately.",
            ):
                self.set_machine(url, cfg["machine"], cfg["machine"], cfg["token"])
        except (ValueError, TypeError, KeyError, OSError) as exc:
            self.failed(exc)

    def set_machine(self, url, machine, name, key):
        if not client.label(machine) or not isinstance(key, str) or len(key) < 32:
            raise ValueError("Invalid worker registration.")
        item = dict(server=url, machine=machine, name=name, token=key)
        client.private_json(self.key_path, item)
        self.machine = item
        self.worker_controls()
        self.report(
            "Registered. Start the worker when ready. No commands were imported."
        )

    def forget_machine(self):
        if (
            self.machine
            and not self.running()
            and not self.sharing()
            and choose(
                "Forget registration",
                "Remove this PC’s local key, saved display and tasks? To revoke it on the server use Settings → Machines.",
            )
        ):
            try:
                client.display_choice(self.machine).unlink(missing_ok=True)
                self.key_path.unlink(missing_ok=True)
            except (OSError, ValueError) as exc:
                self.failed(exc)
                return
            self.machine = {}
            self.agent_work.setChecked(False)
            self.cfg["tasks"] = {}
            self.auto_worker.setChecked(False)
            self.save()
            self.render_tasks()
            self.worker_controls()

    def worker_roots(self):
        if self.running():
            return
        self.worker_source.blockSignals(True)
        self.worker_source.clear()
        self.worker_source.addItem("Automatic project mounts · no named tasks", None)
        for item in self.cfg["places"] + list(self.connections.values()):
            if item["kind"] in ("share", "nas"):
                self.worker_source.addItem(item["name"] + " · " + item["root"], item)
                if self.cfg.get("worker_root") == item:
                    self.worker_source.setCurrentIndex(self.worker_source.count() - 1)
        self.worker_source.blockSignals(False)
        self.render_tasks()

    def task_key(self):
        source = self.worker_source.currentData()
        return json.dumps([self.cfg.get("server"), source], sort_keys=True)

    def task_set(self):
        return self.cfg.setdefault("tasks", {}).setdefault(self.task_key(), {})

    def render_tasks(self, *_):
        self.tasks.clear()
        if self.worker_source.currentData():
            for project, tasks in self.task_set().items():
                for name, args in tasks.items():
                    item = W.QListWidgetItem(
                        project + "  /  " + name + "     " + shlex.join(args)
                    )
                    item.setData(C.Qt.UserRole, (project, name))
                    self.tasks.addItem(item)
        self.worker_controls()

    def save_worker_choices(self, *_):
        self.cfg.update(
            worker_metrics=self.metrics.isChecked(),
            timeout=self.timeout.value(),
            worker_root=self.worker_source.currentData(),
            auto_worker=self.auto_worker.isChecked(),
        )
        self.save()

    def add_task(self):
        source = self.worker_source.currentData()
        if not source or self.running():
            return

        def ready(names):
            if source != self.worker_source.currentData() or self.running():
                return
            if not names:
                raise ValueError("This location has no projects.")
            dialog = W.QDialog(self)
            dialog.setWindowTitle("Approve a task on this computer")
            dialog.setMinimumWidth(530)
            p = W.QVBoxLayout(dialog)
            project = W.QComboBox()
            project.addItems(list(names))
            name = line("Build")
            exe = line("/usr/bin/npm")
            args = line("run build")
            error = text(
                "Arguments are passed directly. Shell pipelines and expansion are disabled.",
                "subtle",
            )

            def browse():
                chosen, _ = W.QFileDialog.getOpenFileName(
                    dialog, "Choose an executable", "/usr/bin"
                )
                if chosen:
                    exe.setText(chosen)

            def accept():
                try:
                    task = name.text().strip()
                    folder = project.currentText()
                    argv = client.approve_task(
                        folder, task, exe.text().strip(), args.text()
                    )
                    if source != self.worker_source.currentData() or self.running():
                        raise ValueError("Location changed. Reopen this dialog.")
                    bucket = self.task_set().setdefault(folder, {})
                    if task in bucket:
                        raise ValueError("Use a unique task name.")
                    bucket[task] = argv
                    self.save_worker_choices()
                    self.render_tasks()
                    dialog.accept()
                except ValueError as exc:
                    error.setText(str(exc))

            for title, field in (
                ("Project", project),
                ("Task name", name),
                ("Executable", exe),
                ("Arguments", args),
            ):
                p.addWidget(text(title))
                if field is exe:
                    p.addLayout(row((exe, 1), button("Browse", browse)))
                else:
                    p.addWidget(field)
            p.addWidget(error)
            p.addLayout(
                row(
                    None,
                    button("Cancel", dialog.reject),
                    button("Approve task", accept, True),
                )
            )
            dialog.exec()

        self.background(lambda: projects(source), ready)

    def remove_task(self):
        item = self.tasks.currentItem()
        if item and not self.running():
            project, name = item.data(C.Qt.UserRole)
            tasks = self.task_set()
            del tasks[project][name]
            if not tasks[project]:
                del tasks[project]
            self.save()
            self.render_tasks()

    def maybe_start(self):
        if (
            self.auto_pending
            and self.auto_worker.isChecked()
            and self.portal
            and self.machine.get("server") == self.portal.url
            and not self.running()
            and self.cfg.get("worker_root") == self.worker_source.currentData()
        ):
            self.toggle_worker()

    def work_shares(self):
        return [
            item["share"]
            for item in self.profile.get("locations", [])
            if item.get("share") and item.get("available")
        ]

    def project_mount(self, identity):
        """The job thread asks the Qt thread to reuse or start a verified mount."""
        done = threading.Event()
        result = []
        stop = self.stop_event
        deadline = time.monotonic() + 65

        def check(start=False):
            if (
                done.is_set()
                or stop.is_set()
                or time.monotonic() > deadline
                or not self.portal
            ):
                done.set()
                return
            item = next(
                (
                    x
                    for x in self.profile.get("locations", [])
                    if x.get("share") == identity and x.get("available")
                ),
                None,
            )
            if not item:
                done.set()
                return
            name = item["name"]
            if name in self.connections:
                result.append(dict(self.connections[name]))
                done.set()
                return
            if start and name not in self.tunnels:
                try:
                    self.connect_share(item, remember=False)
                except (ValueError, OSError) as exc:
                    self.failed(exc)
            if name not in self.tunnels:
                done.set()
            else:
                C.QTimer.singleShot(150, check)

        self.pending.put((check, True))
        while not done.wait(0.2):
            if stop.is_set() or time.monotonic() > deadline:
                done.set()
        if not result or stop.is_set():
            raise ValueError(
                "Cannot connect to the shared folder. Check sign-in, storage and folder access on the client."
            )
        return result[0]

    def toggle_worker(self):
        self.auto_pending = False
        if self.running():
            self.stop_event.set()
            self.worker_state.setText("Stopping after any active task finishes…")
            return
        if not self.machine or self.machine.get("server") != self.cfg["server"]:
            return
        try:
            certificate = (
                Path(self.cfg["cert_path"]).read_text()
                if self.cfg.get("cert_path")
                else None
            )
        except OSError as exc:
            self.failed(exc)
            return
        if self.agent_work.isChecked() and self.work_shares() and client.requirements():
            self.setup_connection(self.toggle_worker)
            return
        self.save_worker_choices()
        source = self.worker_source.currentData() or {}
        cfg = dict(
            **source,
            url=self.machine["server"],
            token=self.machine["token"],
            machine=self.machine["machine"],
            tasks=self.task_set() if source else {},
            timeout=self.timeout.value(),
            metrics=self.metrics.isChecked(),
            certificate=certificate,
            agent_work=self.agent_work.isChecked(),
            available_shares=self.work_shares,
            mount_share=self.project_mount,
        )
        self.stop_event = threading.Event()
        stop = self.stop_event
        self.worker_state.setText("Starting…")

        def notify(message):
            self.pending.put((self.worker_state.setText, message))

        def work():
            client.start_worker(cfg, stop, notify)
            if stop.is_set():
                notify("Stopped")

        self.worker = threading.Thread(target=work, daemon=False)
        self.worker.start()
        self.worker_controls()

    def preferences_page(self, p):
        p.addWidget(text("Connection route", "section"))
        self.mode_route = W.QComboBox()
        for title, mode in [
            ("Automatic · LAN first, then the server address", "auto"),
            ("Direct LAN only", "direct"),
            ("Use the configured server address", "remote"),
        ]:
            self.mode_route.addItem(title, mode)
        self.mode_route.setCurrentIndex(
            max(0, self.mode_route.findData(self.cfg["route"]))
        )
        p.addWidget(self.mode_route)
        p.addWidget(
            text(
                "Automatic checks the direct server’s TLS certificate. Your browser may still need to trust the certificate under Settings → This browser.",
                "subtle",
            )
        )
        p.addWidget(text("Shared folders", "section"))
        p.addWidget(
            text(
                "Allmachine checks for missing connection tools on this computer. Linux may ask you to approve package installation.",
                "subtle",
            )
        )
        p.addLayout(
            row(button("Check connection tools", lambda: self.setup_connection()), None)
        )
        p.addWidget(text("Remote desktop", "section"))
        self.vnc_btn = button("Install VNC tools", lambda: self.setup_vnc())
        p.addLayout(
            row(
                self.vnc_btn,
                (
                    text(
                        "Check or install TigerVNC and WebSockets for this computer. Use Worker → Share desktop to start sharing.",
                        "subtle",
                    ),
                    1,
                ),
            )
        )
        p.addWidget(text("Project editor", "section"))
        self.editor = line("Optional · select an executable")
        self.editor.setText((self.cfg.get("editor") or [""])[0])

        def pick():
            path, _ = W.QFileDialog.getOpenFileName(
                self, "Select an editor executable", "/usr/bin"
            )
            if path:
                self.editor.setText(path)

        p.addLayout(row((self.editor, 1), button("Browse", pick)))
        self.to_tray = checkbox(
            "Keep running in the system tray when I close the window",
            self.cfg.get("tray", True),
        )
        self.startup_check = checkbox(
            "Check for launcher updates on startup", self.cfg["check_updates"]
        )
        p.addWidget(self.to_tray)
        p.addWidget(self.startup_check)
        self.checking = False
        self.update_btn = button("Check for updates", self.check_update)
        self.install_btn = button("Install update", self.do_update, True)
        self.install_btn.hide()
        self.update_text = text("Installed version " + updates.VERSION, "subtle")
        p.addLayout(
            row(
                button("Save preferences", self.save_prefs, True), None, self.update_btn
            )
        )
        p.addWidget(self.update_text)
        p.addLayout(row(None, self.install_btn))
        p.addStretch()

    def save_prefs(self):
        editor = self.editor.text().strip()
        if editor and (
            not Path(editor).is_absolute()
            or not os.access(editor, os.X_OK)
            or not Path(editor).is_file()
        ):
            self.report("Choose an executable on this PC.", True)
            return
        self.cfg.update(
            editor=[editor] if editor else [],
            route=self.mode_route.currentData(),
            check_updates=self.startup_check.isChecked(),
            tray=self.to_tray.isChecked(),
        )
        self.save()
        self.refresh_route()
        self.scan()
        self.report("Preferences saved.")

    def update_origin(self):
        return self.site.get("updates_url", self.site["url"])

    def check_update(self, automatic=False):
        if self.checking or self.installing:
            return
        self.checking = True
        self.update_text.setText("Looking for updates…")
        self.install_btn.setEnabled(False)

        def done(info):
            self.checking = False
            self.info = info
            self.install_btn.setVisible(bool(info))
            self.worker_controls()
            if info:
                self.install_btn.setText("Install " + info["version"])
                self.update_text.setText(
                    "Version "
                    + info["version"]
                    + " available. "
                    + (
                        "Stop the worker and screen sharing to install."
                        if self.running() or self.sharing()
                        else self.update_origin()
                    )
                )
                self.report(
                    "Launcher " + info["version"] + " available in Preferences."
                )
            else:
                self.update_text.setText("Up to date · " + updates.VERSION)

        def failed(exc):
            self.checking = False
            self.info = None
            self.install_btn.hide()
            self.update_text.setText(
                "Update check requires a trusted HTTPS server. " + str(exc)
            )
            if not automatic:
                self.failed(exc)

        self.background(lambda: updates.check(self.update_origin()), done, failed)

    def do_update(self):
        if not self.info:
            self.check_update()
            return
        if self.sharing():
            self.report("Stop desktop sharing before updating.", True)
            return
        if self.running() or not choose(
            "Install update",
            "Install launcher "
            + self.info["version"]
            + " from "
            + self.update_origin()
            + " and restart? Close open files first. Shared folders will disconnect.",
        ):
            return
        self.installing = True
        self.install_btn.setEnabled(False)
        self.start_btn.setEnabled(False)

        def restart(_):
            self.close_shares()
            self.lock.unlock()
            os.execv(sys.executable, [sys.executable, str(self.base / "run.py")])

        def failed(exc):
            self.installing = False
            self.info = None
            self.install_btn.hide()
            self.worker_controls()
            self.failed(exc)

        self.background(
            lambda: updates.install(self.update_origin(), self.info, self.base),
            restart,
            failed,
        )

    def init_tray(self):
        self.tray = W.QSystemTrayIcon(self.windowIcon(), self)
        self.menu = W.QMenu(self)
        for name, fn in [
            ("Show Allmachine", self.restore),
            ("Dashboard", self.open_dashboard),
            ("Agent desktop", self.open_desktop),
            ("Stop desktop sharing", lambda: self.screen and self.screen.stop()),
            ("Quit", self.quit),
        ]:
            self.menu.addAction(name).triggered.connect(fn)
        self.tray.setContextMenu(self.menu)
        self.tray.setToolTip("Allmachine")
        self.tray.activated.connect(
            lambda reason: (
                self.restore()
                if reason in (W.QSystemTrayIcon.Trigger, W.QSystemTrayIcon.DoubleClick)
                else None
            )
        )
        if W.QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        else:
            self.to_tray.setChecked(False)
            self.to_tray.setEnabled(False)
            self.to_tray.setText(
                "No system tray detected · minimize to keep the worker running"
            )

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.installing:
            event.ignore()
        elif self.closing:
            event.accept()
        elif (
            self.tray.isVisible()
            and W.QSystemTrayIcon.isSystemTrayAvailable()
            and self.cfg.get("tray", True)
        ):
            event.ignore()
            self.hide()
        else:
            event.ignore()
            self.quit()

    def quit(self):
        if self.installing:
            return
        if self.running():
            if not self.stop_event.is_set() and not choose(
                "Stop worker",
                "Stop accepting tasks and quit after any running task finishes?",
            ):
                return
            self.stop_event.set()
            self.restore()
            self.report("Waiting for the worker to stop…")
            C.QTimer.singleShot(500, self.quit)
            return
        if self.tunnels and not choose(
            "Disconnect folders",
            "Close any open project files first. Disconnect shared folders and quit?",
        ):
            return
        if self.screen:
            self.screen.stop()
        self.close_shares()
        self.closing = True
        self.tray.hide()
        W.QApplication.quit()


def run():
    base = Path(__file__).resolve().parents[1]
    site = json.loads((base / "site.json").read_text())
    folder = Path.home() / ".config/allmachine"
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if W is None:
        from tkinter import messagebox

        messagebox.showinfo(
            "Allmachine",
            "Install PySide6 (Qt for Python) or run sh install.sh from the latest dashboard download to enable the full client. Opening the basic launcher.",
        )
        cfg = client.settings(folder / "preferences.json", site)
        cfg.setdefault("kind", "browser")
        client.launch({**cfg, **site})
        return
    app = W.QApplication(sys.argv)
    app.setApplicationName("Allmachine")
    app.setDesktopFileName("allmachine")
    app.setQuitOnLastWindowClosed(False)
    lock = C.QLockFile(str(folder / "launcher.lock"))
    if not lock.tryLock(0):
        (folder / "show-window").touch()
        return
    window = Window(base, folder, site)
    window.lock = lock
    app.aboutToQuit.connect(window.close_shares)
    window.show()
    app.exec()
    lock.unlock()
