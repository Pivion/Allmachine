"""Linux desktop frontend. Networking and filesystem probes run off the UI thread."""

import base64
import json
import os
import re
import secrets
import shutil
import signal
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
QFrame#sidebar QPushButton{text-align:left;padding:8px 15px;border:none;color:#c2e0d5;font-weight:600}
QFrame#sidebar QPushButton:checked,QFrame#sidebar QPushButton:hover{background:#285e51;color:white}
QFrame#sidebar QLabel#brand{color:#f2fff9;font-size:22px;font-weight:700}
QFrame#sidebar QLabel#subtle{font-size:12px;color:#a6d8c6}
QLabel#heading{font-size:26px;font-weight:700;letter-spacing:-0.8px}
QLabel#section{font-size:16px;font-weight:650}
QFrame#gate{background:rgba(245,248,246,238)}
QFrame#gate QLabel{background:transparent}
QFrame#card{background:#e9f2ee;border-radius:10px}
QFrame#card QLabel{background:transparent}
QFrame#own{background:transparent;border:1px solid #c3d6cd;border-radius:8px}
QLabel#subtle{color:#536e65;font-size:13px}
QLabel#notice{color:#185343;background:#e1f1ea;border-radius:8px;padding:10px}
QLabel#warning{background:#ffeadc;color:#8e421f;border-radius:8px;padding:10px}
QPushButton#dismiss{border:0;background:transparent;padding:4px 10px;font-size:18px}
QPushButton#dismiss:hover{background:rgba(128,128,128,60)}
QPushButton{border:1px solid #bfd4ca;background:white;border-radius:8px;padding:9px 14px;font-weight:550}
QPushButton:hover{background:#e8f4ee} QPushButton:disabled{color:#869d94;background:#f1f5f4}
QPushButton#primary{background:#14624f;color:white;border:1px solid #14624f}
QPushButton#primary:hover{background:#0d493c} QPushButton#primary:disabled{background:#7d9d90;border-color:#7d9d90}
QLineEdit,QComboBox,QSpinBox,QListWidget,QPlainTextEdit{padding:9px;border-radius:8px;border:1px solid #c8d9d2;background:white;selection-background-color:#175c4c;selection-color:white}
QLineEdit:focus,QComboBox:focus,QListWidget:focus{border-color:#40826e}
QComboBox QAbstractItemView{background:white;selection-background-color:#d6ede1;selection-color:#163c34}
QListWidget{padding:6px;outline:none}
QListWidget::item{padding:10px;border-radius:6px} QListWidget::item:selected{color:#125445;background:#d9efe5}
QProgressBar{border:0;border-radius:4px;background:#dce7e1;max-height:8px}
QProgressBar::chunk{background:#249174;border-radius:4px}
QTabWidget::pane{border:0;border-top:1px solid #c8d9d2}
QTabBar::tab{padding:9px 16px;color:#536e65}
QTabBar::tab:selected{border-bottom:3px solid #14624f;color:#14624f;font-weight:650}
QCheckBox{spacing:8px} QScrollArea{border:0}
QToolTip{color:#173c35;background:white}
"""


DARK_STYLE = """
QWidget{background:#101b1a;color:#e3efeb}
QFrame#sidebar,QFrame#sidebar QWidget{background:#0b302b}
QFrame#sidebar QPushButton:checked,QFrame#sidebar QPushButton:hover{background:#25584e}
QLabel#subtle,QTabBar::tab{color:#abc3bc}
QLabel#notice{color:#a5edd4;background:#193d34}
QFrame#gate{background:rgba(16,27,26,238)}
QFrame#card{background:#182a27}
QFrame#own{border-color:#39564e}
QLabel#warning{background:#4b3023;color:#ffca9d}
QPushButton,QLineEdit,QComboBox,QSpinBox,QListWidget,QPlainTextEdit,QToolTip{background:#192c29;border-color:#39564e;color:#e6f4ee;selection-background-color:#307c65;selection-color:white}
QPushButton:hover{background:#28433c}
QPushButton:disabled,QPushButton#primary:disabled{background:#1b302c;color:#8da8a0;border-color:#304b44}
QPushButton#primary{background:#197355;border-color:#238264}
QPushButton#primary:hover{background:#218366}
QComboBox QAbstractItemView{background:#192c29;color:#e6f4ee;selection-background-color:#215746;selection-color:white}
QListWidget::item:selected{color:#bcf5dc;background:#205343}
QProgressBar{background:#29433c}
QProgressBar::chunk{background:#60caa7}
QTabWidget::pane{border-color:#39564e}
QTabBar::tab:selected{color:#8ee4c5;border-color:#72d3ae}
QCheckBox::indicator:unchecked{width:12px;height:12px;border:1px solid #87a79c;border-radius:3px;background:#1a302b}
QCheckBox::indicator:checked{width:12px;height:12px;border:1px solid #85e2bc;border-radius:3px;background:#51ca98}
QCheckBox:disabled{color:#91aba3}
"""


# What the Windows client cannot do yet, said on the page itself.
WINDOWS_LATER = {}
# What this computer offers or connects. Each has a page with a switch, On or
# Off beside its name in the sidebar, and an entry in the tray menu.
SERVICES = ("Folders", "Agent commands", "Remote terminal", "Remote desktop", "Port tunnels")


def wording(value):
    """The same sentence for the system this client runs on.

    The texts speak of your Linux user, account and session. On Windows
    those are Windows ones; only the cloud desktops stay Linux desktops.
    """
    if client.WINDOWS and isinstance(value, str) and "Linux desktops" not in value:
        return value.replace("Linux", "Windows")
    return value


def text(value="", style=""):
    w = W.QLabel(wording(value))
    w.setTextFormat(C.Qt.PlainText)
    w.setWordWrap(True)
    w.setObjectName(style)
    return w


def plain(value="", style=""):
    """Text that somebody else wrote: shown letter by letter, as it is."""
    w = W.QLabel()
    w.setTextFormat(C.Qt.PlainText)
    w.setText(str(value if value is not None else "")[:400])
    w.setWordWrap(True)
    w.setObjectName(style)
    return w


def unmarked(value):
    """A label for a button or a menu, where & would mark a key."""
    return str(value)[:80].replace("&", "&&")


APP_ID = re.compile("a[0-9a-f]{16}")
APP_STATES = dict(
    healthy="Running", running="Starting", starting="Starting", unhealthy="Not answering", updating="Updating",
    new="Waiting for you", unknown="Unknown",
)  # fmt: skip
ICON_BYTES = 512 * 1024


def app_picture(data):
    """An app's icon, small. None for what is no picture or a huge one."""
    if not data:
        return None
    source = C.QBuffer()
    source.setData(data)
    source.open(C.QIODevice.OpenModeFlag.ReadOnly)
    reader = G.QImageReader(source)
    size = reader.size()
    if not size.isValid() or size.width() > 4096 or size.height() > 4096:
        return None
    reader.setScaledSize(size.scaled(28, 28, C.Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    return None if image.isNull() else G.QPixmap.fromImage(image)


def ago(seconds):
    if type(seconds) not in (int, float) or seconds < 60:
        return "Just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 172800:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} days ago"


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
    w = W.QCheckBox(wording(title))
    w.setChecked(value)
    return w


# How long a confirmation may wait after services were paused for it. Nobody may
# be at the PC, for example when the action was started through remote desktop.
PROMPT_SECONDS = 120
# How long the message at the bottom of the window stays before it hides itself.
NOTICE_SECONDS = 8
WARNING_SECONDS = 20


def choose_plain(title, question, yes):
    """A question in words somebody else wrote, with their own word for yes."""
    box = W.QMessageBox()
    box.setIcon(W.QMessageBox.Icon.Question)
    box.setWindowTitle("Allmachine")
    box.setTextFormat(C.Qt.PlainText)
    box.setText(str(question)[:500])
    agree = box.addButton(unmarked(yes), W.QMessageBox.ButtonRole.AcceptRole)
    refuse = box.addButton("Cancel", W.QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(refuse)
    box.exec()
    return box.clickedButton() is agree


def choose(title, question):
    return (
        W.QMessageBox.question(
            W.QApplication.activeWindow(),
            title,
            wording(question),
            W.QMessageBox.Yes | W.QMessageBox.No,
            W.QMessageBox.No,
        )
        == W.QMessageBox.Yes
    )


# The logo of the dashboard (web/icon.svg), for the application menu and the taskbar.
LOGO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#134d44"/><path d="M6 17 16 11 26 17M6 23 16 17 26 23" stroke="#90e5c1" fill="none" stroke-width="2.6"/><path d="m6 11 10-6 10 6-10 6Z" fill="#f3fff9"/></svg>
"""


def app_icon():
    """The same logo for the window and the tray, drawn without Qt's SVG module."""

    def line(*points):
        return G.QPolygonF([C.QPointF(x, y) for x, y in points])

    icon = G.QIcon()
    for size in (16, 22, 24, 32, 48, 64, 128, 256):
        pix = G.QPixmap(size, size)
        pix.fill(C.Qt.transparent)
        painter = G.QPainter(pix)
        painter.setRenderHint(G.QPainter.Antialiasing)
        painter.scale(size / 32, size / 32)
        painter.setPen(C.Qt.NoPen)
        painter.setBrush(G.QColor("#134d44"))
        painter.drawRoundedRect(C.QRectF(0, 0, 32, 32), 9, 9)
        painter.setBrush(C.Qt.NoBrush)
        painter.setPen(G.QPen(G.QColor("#90e5c1"), 2.6, C.Qt.SolidLine, C.Qt.FlatCap, C.Qt.MiterJoin))
        for y in (17, 23):
            painter.drawPolyline(line((6, y), (16, y - 6), (26, y)))
        # The top lies over the first line.
        painter.setPen(C.Qt.NoPen)
        painter.setBrush(G.QColor("#f3fff9"))
        painter.drawPolygon(line((6, 11), (16, 5), (26, 11), (16, 17)))
        painter.end()
        icon.addPixmap(pix)
    return icon


def install_icon(base):
    """Put the logo beside the client and have the menu entry use it.

    The taskbar takes the icon from that entry. Those written before had a folder.
    """
    path = base / "allmachine.svg"
    if not path.is_file() or path.read_text() != LOGO:
        path.write_text(LOGO)
    home = Path.home()
    for entry in (
        home / ".local/share/applications/allmachine.desktop",
        home / ".config/autostart/allmachine.desktop",
    ):
        if entry.is_symlink() or not entry.is_file():
            continue
        lines = entry.read_text().splitlines()
        if "Icon=folder-remote" in lines:
            at = lines.index("Icon=folder-remote")
            lines[at : at + 1] = [f"Icon={path}", "StartupWMClass=Allmachine"]
        elif entry.stat().st_mtime <= entry.parent.stat().st_mtime:
            continue
        # KDE keeps what it read until something in the folder is replaced. A file
        # written in place, as the installer and 0.26.0 do, goes unnoticed.
        new = entry.with_name(entry.name + ".new")
        new.write_text("\n".join(lines) + "\n")
        new.chmod(entry.stat().st_mode & 0o777)
        new.replace(entry)


def install_command():
    """Publish only our own client link, even when upgrading an older installation."""
    import tempfile

    base = Path(__file__).resolve().parents[1]
    try:
        install_icon(base)
    except (OSError, ValueError):
        pass  # The command matters more than a picture.
    command = base / "allmachine-cli.pyz"
    archive = globals().get("COMMAND_ARCHIVE")
    if not archive:
        from .download import desktop_command

        archive = desktop_command()
    if not command.is_file() or command.is_symlink() or command.read_bytes() != archive:
        with tempfile.NamedTemporaryFile(dir=base, delete=False) as out:
            out.write(archive)
        tmp = Path(out.name)
        tmp.chmod(0o700)
        tmp.replace(command)
    directory = Path.home() / ".local/bin"
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("allmachine", "allmachine-gui"):
        link = directory / name
        if link.is_symlink() and link.readlink() == command:
            return link
        try:
            link.symlink_to(command)
            return link
        except FileExistsError:
            continue
    return command


def listen_local(window, server, token=None):
    """Serve one small request at a time from the same account.

    On Linux the caller is known by the user the socket reports. On Windows
    it shows a token only this account's settings folder holds.
    """
    import hmac
    import struct

    while not window.closing:
        try:
            connection, _ = server.accept()
        except OSError:
            return
        with connection:
            try:
                if token is None:
                    credentials = connection.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
                    )
                    if struct.unpack("3i", credentials)[1] != os.getuid():
                        continue
                connection.settimeout(4)
                with connection.makefile("rb") as stream:
                    command = json.loads(stream.read(16385))
                if not isinstance(command, dict):
                    continue
                if token is not None and not hmac.compare_digest(
                    str(command.pop("token", "")).encode("utf-8", "replace"), token.encode()
                ):
                    continue
                result = {}
                ready = threading.Event()

                def execute(request, reply=result, done=ready):
                    if done.is_set():
                        return
                    try:
                        reply.update(window.local_command(request) or {})
                    except Exception as exc:
                        reply["error"] = str(exc)[:240]
                    finally:
                        done.set()

                window.pending.put((execute, command))
                if not ready.wait(30):
                    ready.set()
                    result = {"error": "The client is busy. Try again."}
                connection.sendall(json.dumps(result).encode())
            except (OSError, ValueError, RecursionError):
                continue


def start_control(window):
    import stat

    if client.WINDOWS:
        # No Unix socket here: a port on this computer only, and a token kept
        # in the account's own settings folder for whoever may use it.
        server = socket.socket(socket.AF_INET)
        server.bind(("127.0.0.1", 0))
        server.listen(4)
        token = secrets.token_hex(32)
        record = window.path.parent / "control.json"
        client.private_json(
            record, dict(port=server.getsockname()[1], token=token, pid=os.getpid())
        )
        threading.Thread(
            target=listen_local, args=(window, server, token), daemon=True
        ).start()

        def close_windows():
            server.close()
            record.unlink(missing_ok=True)

        W.QApplication.instance().aboutToQuit.connect(close_windows)
        return

    path = window.path.parent / "desktop.sock"
    if path.exists():
        info = path.lstat()
        if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode):
            raise ValueError("Unexpected local client socket path.")
        path.unlink()
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    path.chmod(0o600)
    server.listen(4)
    threading.Thread(target=listen_local, args=(window, server), daemon=True).start()

    def close():
        server.close()
        path.unlink(missing_ok=True)

    W.QApplication.instance().aboutToQuit.connect(close)


STILL_RUNNING = "Allmachine is still running"


def tray_ready():
    """Whether there is a tray to put the icon in now.

    The tray is a D-Bus service, not part of the window system: without the
    second check an offscreen run, such as the test suite, still adds an icon
    to the tray of whoever is logged in.
    """
    return (
        G.QGuiApplication.platformName() != "offscreen"
        and W.QSystemTrayIcon.isSystemTrayAvailable()
    )


def still_running():
    """Say without a tray that closing the window did not end the client."""
    tool = shutil.which("notify-send")
    if not tool:
        return
    try:
        subprocess.Popen(
            [
                tool,
                "--app-name=Allmachine",
                STILL_RUNNING,
                "Folders and enabled services stay connected. Open it again from the application menu, or end it with: allmachine quit",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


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
        self.cli_mounts = []
        self.resume_at = 0 if client.login_path(config_dir).is_file() else None
        self.generation = 0
        self.pausing = False
        self.auto_pending = False
        self.presence_retry = 0
        # Migrate only explicit auto-start opt-ins for this registration.
        if self.cfg.pop("auto_worker", False):
            if self.machine.get("server") == self.cfg["server"] and self.cfg.get(
                "username"
            ):
                self.machine.setdefault("worker_user", self.cfg["username"])
                client.private_json(self.key_path, self.machine)
            self.save()
        self.list_id = 0
        self.paths = {}
        self.connections = {}
        self.tunnels = {}
        self.publishers = {}
        self.publish_status = {}
        self.managed_shares = {}
        self.managed_publications = {}
        self.folder_status = {}
        self.folder_generation = 0
        self.mount_links = client.MountLinks(
            config_dir, Path.home(), self.cfg.get("shortcut_folder")
        )
        self.shortcuts = {}
        self.setting_up = False
        self.registering = False
        self.pending = SimpleQueue()
        self.sampler = Resources()
        self.worker = None
        self.screen = None
        self.terminal = None
        self.device_polling = False
        self.update_feedback = None
        self.next_device_poll = 0
        self.stop_event = threading.Event()
        self.info = None
        self.installing = False
        self.setWindowTitle("Allmachine")
        self.setWindowIcon(app_icon())
        self.resize(920, 740)
        self.setMinimumSize(780, 600)
        self.apply_theme()
        hints = G.QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self.apply_theme)
        box = W.QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        sidebar = W.QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(235)
        nav = W.QVBoxLayout(sidebar)
        nav.setContentsMargins(16, 24, 16, 18)
        nav.setSpacing(4)
        logo = W.QLabel()
        logo.setPixmap(app_icon().pixmap(30, 30))
        nav.addLayout(row(logo, (text("Allmachine", "brand"), 1)))
        self.route_label = text("  Disconnected", "subtle")
        nav.addWidget(self.route_label)
        nav.addSpacing(16)
        self.stack = W.QStackedWidget()
        self.links = []
        self.indicators = {}
        self.pages = {}
        self.gates = {}
        # Pages whose function this system's client does not have yet.
        self.missing = {}
        for name, make in (
            ("Login", self.login_page),
            ("Cloud desktops", self.desktops_page),
            ("Cloud apps", self.apps_page),
            ("Folders", self.folders_page),
            ("Agent commands", self.worker_page),
            ("Remote terminal", self.terminal_page),
            ("Remote desktop", self.remote_page),
            ("Port tunnels", self.ports_page),
            ("Preferences", self.preferences_page),
            ("Updates", self.updates_page),
        ):
            tab = button(name, lambda n=name: self.go(n))
            tab.setCheckable(True)
            if name == SERVICES[0]:
                nav.addSpacing(8)
                nav.addWidget(text("  Services", "subtle"))
            elif name == "Preferences":
                nav.addSpacing(12)
            if name in SERVICES:
                badge = W.QLabel(tab)
                badge.setFixedSize(36, 21)
                badge.setAlignment(C.Qt.AlignCenter)
                badge.setAttribute(C.Qt.WA_TransparentForMouseEvents)
                layout = W.QHBoxLayout(tab)
                layout.setContentsMargins(0, 0, 9, 0)
                layout.addWidget(badge, alignment=C.Qt.AlignRight | C.Qt.AlignVCenter)
                self.indicators[name] = badge
            nav.addWidget(tab)
            self.links.append(tab)
            page = W.QWidget()
            layout = W.QVBoxLayout(page)
            layout.setContentsMargins(30, 26, 30, 20)
            layout.setSpacing(12)
            layout.addWidget(text(name, "heading"))
            make(layout)
            if client.WINDOWS and name in WINDOWS_LATER:
                self.missing[name] = self.gate(page, WINDOWS_LATER[name])
            elif name in SERVICES and name != "Folders":
                # Folders of the server and of this PC need no registration.
                self.gates[name] = self.gate(page)
            scroll = W.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.pages[name] = self.stack.addWidget(scroll)
        nav.addStretch()
        self.account = text("  Signed out", "subtle")
        nav.addWidget(self.account)
        self.web = button("Dashboard  ↗", self.open_dashboard)
        nav.addWidget(self.web)
        nav.addWidget(text("  Client " + updates.label(), "subtle"))
        box.addWidget(sidebar)
        right = W.QVBoxLayout()
        right.setSpacing(0)
        right.addWidget(self.stack, 1)
        self.notice = text(
            "Sign in to discover shared folders and machines, or use local folders.",
            "notice",
        )
        self.notice.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.notice.setMaximumHeight(95)
        self.cancel_pause = button("Cancel", self.cancel_wait)
        self.cancel_pause.hide()
        self.dismiss = button("×", self.dismiss_notice)
        self.dismiss.setObjectName("dismiss")
        self.dismiss.setToolTip("Dismiss")
        self.dismiss.setAccessibleName("Dismiss")
        notice_row = row((self.notice, 1), self.cancel_pause, self.dismiss)
        notice_row.setContentsMargins(28, 0, 28, 18)
        self.notice_bar = W.QWidget()
        self.notice_bar.setLayout(notice_row)
        right.addWidget(self.notice_bar)
        self.notice_timer = C.QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.dismiss_notice)
        self.notice_timer.start(NOTICE_SECONDS * 1000)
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
        self.refresh_controls()
        self.go("Login")
        self.start_services()
        self.monitor()
        if self.cfg["check_updates"]:
            self.check_update(True)

    def gate(self, page, missing=None):
        """Cover a page that only works on a registered computer.

        missing covers it for good instead, with that sentence: a function
        this system's client does not have yet.
        """
        cover = W.QFrame(page)
        cover.setObjectName("gate")
        box = W.QVBoxLayout(cover)
        box.setSpacing(12)
        box.addStretch()
        title = text(
            "Not available on Windows yet" if missing else "Register this computer first",
            "section",
        )
        note = text(missing or "The dashboard can only reach a registered computer.", "subtle")
        note.setWordWrap(True)
        for item in (title, note):
            item.setAlignment(C.Qt.AlignCenter)
            box.addWidget(item)
        if not missing:
            box.addWidget(
                button("Open Preferences", self.go_registration, True),
                alignment=C.Qt.AlignHCenter,
            )
        box.addStretch()
        page.installEventFilter(self)
        return cover

    def eventFilter(self, watched, event):
        if event.type() == C.QEvent.Resize:
            for cover in (*self.gates.values(), *self.missing.values()):
                if cover.parent() is watched:
                    # The page's heading stays readable above the cover.
                    cover.setGeometry(watched.rect().adjusted(0, 70, 0, 0))
        return super().eventFilter(watched, event)

    def set_gates(self, closed):
        for cover in self.gates.values():
            cover.setVisible(closed)
            if closed:
                cover.setGeometry(cover.parent().rect().adjusted(0, 70, 0, 0))
                cover.raise_()
        for cover in self.missing.values():
            cover.setVisible(True)
            cover.setGeometry(cover.parent().rect().adjusted(0, 70, 0, 0))
            cover.raise_()

    def go_registration(self):
        self.go("Preferences")
        self.pref_tabs.setCurrentIndex(self.pref_index["Registration"])

    def go(self, name):
        self.stack.setCurrentIndex(self.pages[name])
        # Match by position: a link's text can carry a marker such as "Updates  ●".
        chosen = list(self.pages).index(name)
        for index, item in enumerate(self.links):
            item.setChecked(index == chosen)

        if name == "Remote desktop":
            self.check_desktop(log=False)
        if name == "Cloud apps":
            self.load_apps()

    def indicate(self, name, active):
        badge = self.indicators[name]
        state = "On" if active else "Off"
        if badge.text() == state:
            return
        badge.setText(state)
        badge.parent().setAccessibleName(f"{name} · {state}")
        colors = (
            "background:#a2eed1;color:#0f4538"
            if active
            else "background:#365b52;color:#e3efeb"
        )
        badge.setStyleSheet(
            "QLabel{" + colors + ";border-radius:8px;font-size:12px;font-weight:650}"
        )

    def report(self, message, error=False):
        self.notice.setText(wording(str(message))[:350])
        self.notice.setObjectName("warning" if error else "notice")
        self.notice.style().polish(self.notice)
        self.notice_bar.setVisible(bool(self.notice.text()))
        self.notice_timer.start((WARNING_SECONDS if error else NOTICE_SECONDS) * 1000)

    def dismiss_notice(self):
        # A message with a Cancel button beside it stays until the wait is over.
        if not self.cancel_pause.isHidden():
            self.notice_timer.start(NOTICE_SECONDS * 1000)
            return
        self.notice_timer.stop()
        self.notice_bar.hide()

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

    def login_page(self, p):
        self.login_server = text("", "section")
        p.addWidget(self.login_server)
        p.addWidget(text("Use your dashboard account to sign in.", "subtle"))
        self.username = line("Username")
        self.username.setText(self.cfg.get("username", ""))
        self.password = line("Password")
        self.password.setEchoMode(W.QLineEdit.Password)
        self.password.returnPressed.connect(self.sign_in)
        self.login = button("Sign in", self.sign_in, True)
        self.signout = button("Sign out", self.sign_out)
        self.signout.hide()
        p.addWidget(text("Username"))
        p.addWidget(self.username)
        p.addWidget(text("Password"))
        p.addWidget(self.password)
        self.session_note = text("", "subtle")
        self.session_note.hide()
        p.addWidget(self.session_note)
        self.stay = checkbox(
            "Keep me signed in after updates and restarts",
            self.cfg.get("persist_login", True),
        )
        p.addWidget(self.stay)
        p.addWidget(
            text(
                "Saves a revocable sign-in on this PC. Manage it in Dashboard → Settings → My account.",
                "subtle",
            )
        )
        self.remember = checkbox("Also save password in the Linux keyring")
        self.remember.clicked.connect(self.prepare_keyring)
        # There is no keyring tool here; the saved sign-in above covers restarts.
        self.remember.setVisible(not client.WINDOWS)
        self.forget_password_btn = button("Forget password", self.forget_password)
        self.username.textChanged.connect(self.login_changed)
        p.addWidget(self.remember)
        p.addLayout(row(self.login, self.signout, self.forget_password_btn, None))
        p.addWidget(text("Change the server in Preferences → Connection.", "subtle"))
        p.addStretch()

    def login_identity(self):
        try:
            return [
                client.address(self.server.text()),
                self.username.text().strip().lower(),
            ]
        except ValueError:
            return None

    def login_changed(self):
        saved = self.login_identity() in self.cfg.get("saved_logins", [])
        self.password.setPlaceholderText(
            "Saved in Linux keyring · leave blank to use" if saved else "Password"
        )
        if saved or self.remember.isHidden():
            self.remember.setChecked(saved)
        self.remember.setVisible(not saved and not client.WINDOWS)
        self.forget_password_btn.setVisible(saved)

    def prepare_keyring(self, enabled):
        if not enabled or client.SECRET_TOOL.is_file():
            return
        self.remember.setChecked(False)
        if (
            self.setting_up
            or self.installing
            or not choose(
                "Install keyring tools?",
                "Remembering a password requires secret-tool and a Linux keyring. Install the system package for secret-tool? Linux may request administrator approval.",
            )
        ):
            return
        self.setting_up = True
        self.refresh_controls()
        self.remember.setEnabled(False)
        identity = self.login_identity()

        def finished(error):
            self.setting_up = False
            self.refresh_controls()
            self.remember.setEnabled(self.login.isEnabled())
            if error:
                self.failed(error)
            elif identity == self.login_identity() and not self.portal:
                self.remember.setChecked(True)
                self.report("Keyring tools installed. Sign in to save your password.")

        self.background(lambda: client.setup_tools(["secret-tool"]), finished, finished)

    def forget_password(self):
        identity = self.login_identity()
        if identity not in self.cfg.get("saved_logins", []):
            return
        self.forget_password_btn.setEnabled(False)
        self.login.setEnabled(False)

        def finished(error):
            self.forget_password_btn.setEnabled(True)
            self.login.setEnabled(not self.portal)
            if error:
                self.report(
                    "Could not remove the password. Unlock your Linux keyring and try again.",
                    True,
                )
                return
            self.cfg["saved_logins"].remove(identity)
            self.save()
            self.login_changed()
            self.report("Password removed from your Linux keyring.")

        self.background(
            lambda: client.login_keyring("clear", *identity), finished, finished
        )

    def connection_settings(self, p):
        self.server = line("https://work.example.com")
        self.server.setText(self.cfg["server"])
        self.cert_path = line("Optional LAN certificate (.crt or .pem)")
        self.cert_path.setText(self.cfg.get("cert_path", ""))
        self.mode = W.QComboBox()
        for title, mode in [
            ("Folders and desktop", "files"),
            ("Browser access only", "browser"),
            ("Folders, desktop and agent command setup", "worker"),
        ]:
            self.mode.addItem(title, mode)
        self.mode.setCurrentIndex(
            max(0, self.mode.findData(self.cfg.get("mode", "files")))
        )
        self.address_hint = text("", "subtle")
        self.cert_button = button("Choose LAN certificate", self.pick_cert)
        self.auth_fields = [
            self.server,
            self.username,
            self.password,
            self.mode,
            self.cert_path,
            self.cert_button,
            self.remember,
            self.stay,
        ]
        p.addWidget(text("Server address", "section"))
        p.addWidget(self.server)
        p.addWidget(self.address_hint)
        p.addLayout(row((self.cert_path, 1), self.cert_button))
        self.server.textChanged.connect(self.address_changed)
        self.address_changed(self.server.text())
        p.addWidget(text("Use this computer for", "section"))
        p.addWidget(self.mode)
        self.signed_in_hint = text(
            "Sign out to change the server or usage mode.", "subtle"
        )
        self.signed_in_hint.hide()
        p.addWidget(self.signed_in_hint)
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
        p.addStretch()

    def address_changed(self, value):
        self.password.clear()
        self.remember.setChecked(False)
        self.login_changed()
        self.login_server.setText(value.strip() or "Set a server in Preferences")
        direct = client.private_address(value)
        self.cert_path.setVisible(direct)
        self.cert_button.setVisible(direct)
        self.address_hint.setText(
            "Signing in directly by LAN IP? If the certificate is self-signed, get it from your trusted dashboard under Settings → This browser → Download LAN certificate."
            if direct
            else "Use your HTTPS domain at home and away. Allmachine gets the LAN certificate automatically when direct access is available."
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

    def sign_in(self, *, automatic=False):
        if self.portal or not self.login.isEnabled():
            return
        self.resume_at = None
        try:
            url = client.address(self.server.text())
            name = self.username.text().strip()
            password = self.password.text()
            self.password.clear()
            cert_path = (
                self.cert_path.text().strip() if client.private_address(url) else ""
            )
            identity = [url, name.lower()]
            saved = identity in self.cfg.get("saved_logins", [])
            remember = self.remember.isChecked() and not automatic
            persistent = self.stay.isChecked()
            record = None
            if automatic:
                record = client.saved_login(self.path.parent, url, name, self.machine)
                if not record or not persistent:
                    return
            if not name or (not automatic and not password and not saved):
                raise ValueError("Enter your username and password.")
            portal = client.Portal(
                url, Path(cert_path).read_text() if cert_path else None
            )
        except (ValueError, OSError) as exc:
            self.failed(exc)
            return
        self.login.setEnabled(False)
        self.forget_password_btn.setEnabled(False)
        for field in self.auth_fields:
            field.setEnabled(False)
        self.report("Connecting to " + url + "…")
        mode = self.mode.currentData()

        def connect():
            if record:
                profile = portal.restore(self.path.parent, record)
                return profile, client.reachable(profile), None
            profile = portal.sign_in(
                name, password or client.login_keyring("lookup", *identity)
            )
            warning = None
            if remember and password:
                try:
                    client.login_keyring("store", *identity, password)
                except ValueError:
                    warning = "Signed in, but the password could not be saved. Check your Linux keyring."
            if not persistent:
                previous = client.saved_login(
                    self.path.parent, url, machine=self.machine
                )
                if previous:
                    client.forget_saved(self.path.parent, previous)
                    try:
                        portal.call("forget-launcher", dict(secret=previous["secret"]))
                    except (OSError, ValueError):
                        warning = "Revoke the previous sign-in under My account."
            if persistent and profile.get("persistent_days"):
                try:
                    portal.remember(self.path.parent, profile, "desktop", self.machine)
                except (OSError, ValueError):
                    warning = "Signed in for this session. Could not save the sign-in on this PC."
            return profile, client.reachable(profile), warning

        def connected(result):
            self.generation += 1
            self.portal = portal
            self.profile, self.nearby, warning = result
            if remember and not saved and not warning:
                self.cfg.setdefault("saved_logins", []).append(identity)
            self.forget_password_btn.setEnabled(True)
            self.login_changed()
            self.cfg.update(
                server=url,
                username=name,
                mode=mode,
                cert_path=cert_path,
                persist_login=persistent,
            )
            self.save()
            self.server.setText(url)
            for field in self.auth_fields:
                field.setEnabled(False)
            self.login.hide()
            self.signout.show()
            self.signed_in_hint.show()
            self.account.setText(name + " · " + self.profile["me"]["role"])
            self.refresh_route()
            self.refresh_places()
            self.refresh_controls()
            if mode != "worker":
                self.go("Folders")
            elif self.machine:
                self.go("Agent commands")
            else:
                self.go_registration()
            self.report(
                warning or "Signed in. Choose a folder or open a cloud desktop.",
                bool(warning),
            )
            self.sync()
            self.auto_mount()
            self.ensure_presence()
            self.resume_desktop()
            self.resume_terminal()
            self.resume_ports()
            self.resume_publications()
            mounts, self.cli_mounts = self.cli_mounts, []
            for folder in mounts:
                try:
                    self.local_command(dict(op="mount", name=folder))
                except (ValueError, OSError) as exc:
                    self.failed(exc)

        def fail(exc):
            self.cli_mounts = []
            for field in self.auth_fields:
                field.setEnabled(True)
            self.login.setEnabled(True)
            self.forget_password_btn.setEnabled(True)
            if (
                automatic
                and isinstance(exc, OSError)
                and not isinstance(exc, PermissionError)
            ):
                self.resume_at = time.monotonic() + 15
                self.report(
                    "Could not restore sign-in. Retrying when the server is available.",
                    True,
                )
            else:
                self.failed(exc)

        self.background(connect, connected, fail)

    def cancel_wait(self):
        self.pause_canceled = True
        self.cancel_pause.hide()
        self.report(
            "Canceled. Previously active services will resume when they finish stopping."
        )

    def confirm_within(self, prompt, consequence):
        """Ask a question that gives up after PROMPT_SECONDS.

        Nobody may be at the screen, and a client left waiting stays busy
        for the local CLI. Returns whether it was accepted and whether it
        expired unanswered.
        """
        minutes = max(1, round(PROMPT_SECONDS / 60))
        wait = "1 minute" if minutes == 1 else f"{minutes} minutes"
        expired, expire = [], C.QTimer(self)
        expire.setSingleShot(True)

        def give_up():
            box = W.QApplication.activeModalWidget()
            if isinstance(box, W.QMessageBox):
                expired.append(True)
                box.reject()

        expire.timeout.connect(give_up)
        expire.start(int(PROMPT_SECONDS * 1000))
        try:
            accepted = choose(
                prompt[0],
                f"{prompt[1]} Without an answer in {wait}, {consequence}",
            )
        finally:
            expire.stop()
            expire.deleteLater()
        return accepted and not expired, bool(expired)

    def pause_for(
        self, action, *, worker=False, desktop=False, terminal=False, prompt=None
    ):
        """Stop the affected services before asking. Keep the Qt event loop and
        mounts alive until the worker has finished and the viewer is closed.
        The continuation can resume a temporary pause, including on failure.
        """
        if self.pausing or self.installing or self.closing:
            return
        generation = self.generation
        key = self.machine.get("token")
        cancelable = bool(prompt)
        if (
            prompt
            and desktop
            and self.sharing()
            and self.screen_state.text().startswith("Viewer connected")
        ):
            # Pausing remote desktop disconnects the viewer. Ask while the
            # person who may have started this through it can still answer.
            self.pausing = True
            self.stack.setEnabled(False)
            try:
                accepted, expired = self.confirm_within(
                    prompt, "this is canceled and nothing changes."
                )
            finally:
                self.pausing = False
                self.stack.setEnabled(True)
                self.refresh_controls()
            if (
                self.closing
                or generation != self.generation
                or self.machine.get("token") != key
            ):
                return
            if not accepted:
                self.report(
                    "No answer, so nothing was changed." if expired else "Canceled."
                )
                return
            prompt = None
        stop_worker = worker and self.running()
        stop_screen = desktop and self.sharing()
        stop_terminal = terminal and bool(self.terminal)
        restart_terminal = stop_terminal and not self.terminal.stop_event.is_set()
        restart_worker = stop_worker and not self.stop_event.is_set()
        restart_screen = stop_screen and not self.screen.stop_event.is_set()
        self.pausing = True
        self.pause_canceled = False
        self.stack.setEnabled(False)
        self.refresh_tray()
        if stop_worker:
            self.stop_worker()
        if stop_screen:
            self.pause_desktop()
        if stop_terminal:
            self.pause_terminal()
        if stop_worker or stop_screen or stop_terminal:
            self.report(
                "Waiting for the current agent command to finish…"
                if stop_worker
                else "Disconnecting remote access…"
            )

        def current():
            return (
                not self.closing
                and generation == self.generation
                and self.machine.get("token") == key
            )

        def resume():
            if not current():
                return
            if restart_worker:
                self.start_worker()
            if restart_screen:
                self.resume_desktop()
            if restart_terminal:
                self.resume_terminal()

        def ready():
            if (
                (stop_worker and self.running())
                or (stop_screen and self.sharing())
                or (stop_terminal and self.terminal)
            ):
                self.cancel_pause.setVisible(cancelable and not self.pause_canceled)
                C.QTimer.singleShot(100, self, ready)
                return
            self.cancel_pause.hide()
            self.refresh_controls()
            expired = False
            try:
                accepted = current() and not self.pause_canceled
                if accepted and prompt:
                    if stop_worker or stop_screen or stop_terminal:
                        # An unanswered prompt would keep this PC offline.
                        accepted, expired = self.confirm_within(
                            prompt,
                            "this is canceled and paused services resume.",
                        )
                    else:
                        accepted = choose(*prompt)
            finally:
                self.pausing = False
                self.stack.setEnabled(True)
                self.refresh_controls()
            if not current():
                return
            if not accepted:
                self.report(
                    "No answer on this PC, so nothing was changed. Paused services are resuming."
                    if expired
                    else "Canceled."
                )
                resume()
                return
            if stop_worker or stop_screen or stop_terminal:
                self.report("Ready.")
            try:
                action(resume)
            except (OSError, ValueError) as exc:
                resume()
                self.failed(exc)

        ready()

    def sign_out(self, expired=False):
        if expired:
            # Expired browser credentials do not revoke the machine key.
            self.pause_desktop()
            self.pause_terminal()
            self.finish_sign_out(expired=True)
            return
        prompt = None
        if (
            self.tunnels
            or self.publishers
            or self.running()
            or self.sharing()
            or self.terminal
        ):
            prompt = (
                "Sign out",
                "Sign out and disconnect shared folders? Close open project files first.",
            )
        self.pause_for(
            lambda _: self.finish_sign_out(),
            worker=True,
            desktop=True,
            terminal=True,
            prompt=prompt,
        )

    def finish_sign_out(self, *, expired=False):
        self.auto_pending = False
        self.close_shares()
        self.generation += 1
        portal = self.portal
        self.portal = None
        self.profile = {}
        self.nearby = False
        self.polling = False
        self.connections.clear()
        if portal and (not expired or portal.saved):
            portal.forget_local()
            self.background(
                portal.logout,
                lambda _: None,
                lambda _: self.report(
                    "Signed out locally. Revoke the saved sign-in in My account if the server is offline.",
                    True,
                ),
            )
        for field in self.auth_fields:
            field.setEnabled(True)
        self.login.show()
        self.login.setEnabled(True)
        self.signout.hide()
        self.signed_in_hint.hide()
        self.account.setText("  Signed out")
        self.refresh_route()
        self.refresh_places()
        self.refresh_controls()
        self.go("Login")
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
        self.fill_desktops(self.tray_desktops)
        self.list_desktops()
        self.offer_apps()

    # Cloud apps. What an app says of itself was written by an agent: it is
    # shown with plain() as the text it is, never as markup and never reworded.

    def apps_page(self, p):
        p.addWidget(text("Small web apps that run on your server and open in the browser.", "subtle"))
        self.app_rows = W.QVBoxLayout()
        self.app_rows.setSpacing(10)
        p.addLayout(self.app_rows)
        self.app_note = text("", "subtle")
        p.addWidget(self.app_note)
        p.addStretch()
        self.apps_shown = None
        self.apps_loading = False
        self.apps_loaded = 0
        self.app_icons = {}

    def offered_apps(self):
        """Apps that can be opened, as (name, ID). None where the server offers none to this account."""
        apps = self.profile.get("apps")
        if not isinstance(apps, list):
            return None
        return [
            (str(app.get("name"))[:80], app["id"])
            for app in apps
            if isinstance(app, dict) and isinstance(app.get("id"), str) and APP_ID.fullmatch(app["id"])
        ]

    def offer_apps(self):
        """The page and the tray menu appear where the server has the feature on."""
        apps = self.offered_apps()
        here = apps is not None
        self.links[list(self.pages).index("Cloud apps")].setVisible(here)
        if not here:
            if self.stack.currentIndex() == self.pages["Cloud apps"]:
                self.go("Login")
            self.draw_apps(None)
        self.tray_apps.clear()
        for name, key in apps or []:
            self.tray_apps.addAction(unmarked(name)).triggered.connect(
                lambda _=False, k=key: self.open_site(app=k)
            )
        self.tray_apps.menuAction().setVisible(bool(apps))

    def load_apps(self):
        """Ask for the cards, while somebody looks at them."""
        portal = self.portal
        if not portal or self.apps_loading or self.offered_apps() is None:
            return
        self.apps_loading = True
        self.apps_loaded = time.monotonic()
        known = set(self.app_icons)

        def fetch():
            found = portal.call("client-apps")
            apps = [app for app in found.get("apps", []) if isinstance(app, dict) and APP_ID.fullmatch(str(app.get("id")))]
            icons = {}
            for app in apps:
                mark = (app["id"], str(app.get("icon") or ""))
                if mark[1] and mark not in known:
                    try:
                        data = portal.call("client-app-icon?id=" + app["id"])["data"]
                        icons[mark] = base64.b64decode(data, validate=True)[:ICON_BYTES]
                    except (ValueError, KeyError, TypeError, OSError):
                        icons[mark] = b""
            return apps, bool(found.get("address")), icons

        def ready(result):
            self.apps_loading = False
            if self.portal is portal:
                self.app_icons.update({mark: app_picture(data) for mark, data in result[2].items()})
                self.draw_apps(result[0], result[1])

        def failed(exc):
            self.apps_loading = False
            if self.portal is portal:
                self.app_note.setText("The apps could not be read: " + str(exc)[:200])

        self.background(fetch, ready, failed)

    def draw_apps(self, apps, address=True):
        mark = json.dumps([[dict(app, card=app.get("card") and dict(app["card"], age=ago(app["card"].get("age")))) for app in apps], address]) if apps is not None else None
        if mark == self.apps_shown:
            return
        self.apps_shown = mark
        while self.app_rows.count():
            item = self.app_rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for app in apps or []:
            self.app_rows.addWidget(self.app_card(app))
        self.app_note.setText(
            ""
            if apps is None or apps and address
            else "Apps cannot be opened yet: the server has no address for them."
            if apps
            else "There are no apps yet. Ask an agent in a cloud desktop to build one."
        )

    def app_card(self, app):
        card = W.QFrame()
        card.setObjectName("card")
        box = W.QVBoxLayout(card)
        box.setContentsMargins(14, 12, 12, 12)
        box.setSpacing(8)
        name = str(app.get("name"))[:80]
        head = W.QHBoxLayout()
        head.setSpacing(10)
        picture = self.app_icons.get((app["id"], str(app.get("icon") or "")))
        if picture:
            icon = W.QLabel()
            icon.setPixmap(picture)
            icon.setFixedSize(28, 28)
            head.addWidget(icon)
        head.addWidget(plain(name, "section"), 1)
        state = APP_STATES.get(app.get("status"), "Stopped")
        head.addWidget(plain(state, "subtle"))
        if app.get("opens") and app.get("status") == "healthy":
            open_ = button("Open  ↗", lambda: self.open_site(app=app["id"]), True)
            open_.setAccessibleName("Open " + name)
            head.addWidget(open_)
        box.addLayout(head)
        # The part that is the app's own is set apart, so that nothing in it can
        # pass for a button or a notice of Allmachine.
        frame = W.QFrame()
        frame.setObjectName("own")
        outer, box = box, W.QVBoxLayout(frame)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(7)
        own = app.get("card") if isinstance(app.get("card"), dict) else {}
        info = [row_ for row_ in own.get("info") or [] if isinstance(row_, dict)][:6]
        if info:
            grid = W.QGridLayout()
            grid.setHorizontalSpacing(18)
            grid.setVerticalSpacing(4)
            grid.setColumnStretch(1, 1)
            for number, item in enumerate(info):
                grid.addWidget(plain(item.get("label"), "subtle"), number, 0)
                grid.addWidget(plain(item.get("value")), number, 1)
            box.addLayout(grid)
        if own.get("status"):
            box.addWidget(plain(own["status"]))
        if type(own.get("progress")) in (int, float):
            bar = W.QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(int(min(100, max(0, own["progress"]))))
            bar.setTextVisible(False)
            bar.setAccessibleName("Progress of " + name)
            box.addWidget(bar)
        if own:
            box.addWidget(plain(ago(own.get("age")), "subtle"))
        elif app.get("description"):
            box.addWidget(plain(app["description"], "subtle"))
        actions = [one for one in app.get("actions") or [] if isinstance(one, dict)]
        if actions:
            line_ = W.QHBoxLayout()
            line_.setSpacing(8)
            for action in actions:
                press = button(unmarked(action.get("label")), lambda a=action: self.press_app(app, a))
                line_.addWidget(press)
            line_.addStretch()
            box.addLayout(line_)
        said = app.get("said") if isinstance(app.get("said"), dict) else None
        if said:
            box.addWidget(plain(f"{said.get('label')}: {said.get('text') or 'done'}", "subtle"))
        if box.count():
            outer.addWidget(frame)
        else:
            frame.deleteLater()
        box = outer
        for words in (app.get("step"), app.get("error")):
            if words:
                box.addWidget(plain(words, "subtle"))
        if app.get("asks"):
            box.addLayout(
                row((plain("Waits for your decision on the dashboard.", "subtle"), 1), button("Dashboard  ↗", self.open_dashboard))
            )
        return card

    def press_app(self, app, action):
        """One of the app's own buttons, as on its card on the dashboard."""
        portal = self.portal
        question = action.get("confirm")
        name = str(app.get("name"))[:80]
        if not portal or question and not choose_plain(name, f"{name} asks: {question}", str(action.get("label"))[:40]):
            return
        self.report(f"{name}: {str(action.get('label'))[:40]}…")

        def done(answer):
            self.report(f"{name}: {answer.get('said') or 'done'}")
            self.load_apps()

        def failed(exc):
            self.report(f"{name}: {exc}", True)
            self.load_apps()

        self.background(
            lambda: portal.call("client-app-action", dict(id=app["id"], action=action.get("id"))), done, failed
        )

    def desktops_page(self, p):
        p.addWidget(
            text(
                "Linux desktops that run on your server and open in the browser.",
                "subtle",
            )
        )
        self.desktop_rows = W.QVBoxLayout()
        self.desktop_rows.setSpacing(8)
        p.addLayout(self.desktop_rows)
        self.desktop_note = text("", "subtle")
        p.addWidget(self.desktop_note)
        p.addStretch()

    def list_desktops(self):
        """Show one row per cloud desktop this account may open."""
        choices = self.desktop_choices()
        if not self.portal:
            # Not signed in: the server's default desktop can still be opened.
            choices = [("Cloud desktop", True)]
        shown = [(name, str(target)) for name, target in choices]
        if getattr(self, "desktops_shown", None) == shown:
            return
        self.desktops_shown = shown
        while self.desktop_rows.count():
            item = self.desktop_rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for name, target in choices:
            card = W.QFrame()
            card.setObjectName("card")
            line_ = W.QHBoxLayout(card)
            line_.setContentsMargins(14, 10, 10, 10)
            label = text(name, "section")
            line_.addWidget(label, 1)
            open_ = button("Open  ↗", lambda _=False, t=target: self.open_site(t), True)
            open_.setAccessibleName("Open " + name)
            line_.addWidget(open_)
            self.desktop_rows.addWidget(card)
        self.desktop_note.setText(
            ""
            if choices and self.portal
            else "Sign in to see every cloud desktop you may open."
            if not self.portal
            else "This account has no cloud desktop to open."
        )

    def desktop_choices(self):
        """Cloud desktops this account may open, as (name, address path)."""
        if not self.profile.get("desktop"):
            return []
        return [
            (str(item["name"]), item["url"])
            for item in self.profile.get("desktops") or []
            if isinstance(item, dict)
            and isinstance(item.get("url"), str)
            and re.fullmatch("/desktop(-[a-z0-9]{1,40})?/", item["url"])
        ]

    def fill_desktops(self, menu):
        menu.clear()
        choices = self.desktop_choices() or [("Open cloud desktop", True)]
        for name, target in choices:
            menu.addAction(name).triggered.connect(
                lambda _=False, t=target: self.open_site(t)
            )

    def open_site(self, desktop=False, app=None):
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
            path = (
                desktop
                if isinstance(desktop, str)
                else profile.get("desktop") or "/desktop/"
            )
            if desktop and path.startswith("https://"):
                url = path
            elif app:
                # The dashboard hands the browser over to the app's own address.
                url += "/api/app-open?id=" + app
            else:
                url += path if desktop else "/"
            webbrowser.open(url)

        portal = self.portal
        work_here = (
            desktop
            and portal
            and self.running()
            and not self.stop_event.is_set()
            and self.agent_work.isChecked()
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

    def folders_page(self, p):
        self.folders_btn = checkbox("Connect and share folders", self.cfg.get("folders", True))
        self.folders_btn.clicked.connect(self.toggle_folders)
        p.addLayout(row(self.folders_btn, None))
        p.addWidget(
            text(
                "Connect a folder from another machine or add one from this PC. Edits save directly where the files live.",
                "subtle",
            )
        )
        self.parents_button = button("Approved parents", self.edit_parents)
        p.addLayout(
            row(text("Shared and local folders", "section"), None, self.parents_button)
        )
        self.locations = W.QComboBox()
        self.locations.setPlaceholderText("No folders added")
        self.locations.currentIndexChanged.connect(self.scan)
        p.addLayout(row((self.locations, 1), button("Refresh", self.refresh_all)))
        self.source_text = text("", "subtle")
        self.source_text.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.connect_button = button(
            "Connect folder", lambda: self.connect_share(), True
        )
        self.remove = button("Forget", self.forget)
        self.local_btn = button("Add local folder", self.add_folder)
        self.publish_btn = button("Share folder", self.change_publication)

        self.publish_note = text("", "subtle")
        self.open_root = button("Open location", self.open_location)
        p.addWidget(self.publish_note)
        p.addWidget(self.source_text)
        p.addLayout(
            row(
                self.local_btn,
                self.connect_button,
                self.publish_btn,
                self.remove,
                None,
            )
        )
        p.addWidget(text("Projects in this folder", "section"))
        self.files = W.QListWidget()
        self.files.setMinimumHeight(125)
        self.folder_empty = text("", "subtle")
        self.folder_empty.setAlignment(C.Qt.AlignCenter)
        self.folder_empty.setStyleSheet("background:transparent")
        self.folder_empty.setAttribute(C.Qt.WA_TransparentForMouseEvents)
        W.QVBoxLayout(self.files.viewport()).addWidget(self.folder_empty)
        self.files.itemDoubleClicked.connect(
            lambda _item: self.open_file(bool(self.cfg.get("editor")))
        )
        p.addWidget(self.files, 1)
        self.open_file_btn = button("Open folder", lambda: self.open_file(False), True)
        self.open_editor_btn = button("Open editor", lambda: self.open_file(True))
        p.addLayout(row(self.open_file_btn, self.open_editor_btn, None, self.open_root))
        p.addSpacing(6)
        p.addWidget(text("Shared folder tools", "section"))
        self.folder_tools = button(
            "Check connection tools", lambda: self.setup_connection()
        )
        p.addLayout(
            row(
                self.folder_tools,
                (
                    text(
                        "Checks this PC for missing tools and asks before installing anything.",
                        "subtle",
                    ),
                    1,
                ),
            )
        )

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
                if item["kind"] == "machine":
                    if self.own_share(item):
                        continue
                    self.locations.addItem(
                        item["machine"] + "   /   " + item["folder"],
                        dict(item, remote=True),
                    )
                    continue
                title = (
                    ("NAS" if item["kind"].startswith("nas") else "Server")
                    + "   /   "
                    + item["name"]
                )
                self.locations.addItem(title, dict(item, remote=True))
            for item in self.cfg["places"]:
                self.locations.addItem(
                    (
                        "Mounted"
                        if item["kind"] == "nas"
                        else "Shared here"
                        if item.get("publication")
                        else "Local"
                    )
                    + "   /   "
                    + item["name"],
                    item,
                )
        if self.locations.findText(selected) >= 0:
            self.locations.setCurrentText(selected)
        elif self.locations.count():
            self.locations.setCurrentIndex(0)
        self.locations.blockSignals(False)
        self.scan()

    def edit_parents(self):
        if not self.can_publish():
            self.report("Register and sign in with folder access first.", True)
            return
        machine, user = self.machine, self.profile["me"]["name"]
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Approved parent folders")
        dialog.setMinimumWidth(490)
        layout = W.QVBoxLayout(dialog)
        layout.addWidget(
            text(
                "With Remote configuration on, admins can share existing subfolders under these parents. People with folder access can edit and delete files. Choose dedicated project directories."
            )
        )
        entries = W.QListWidget()
        layout.addWidget(entries)
        desktop = W.QCheckBox(
            "Also allow admins to grant edit access to everyone on the shared desktop"
        )
        layout.addWidget(desktop)
        notice = text("", "subtle")
        layout.addWidget(notice)

        def refresh():
            entries.clear()
            for key, root in client.approved_roots(
                self.path.parent, machine, user
            ).items():
                item = W.QListWidgetItem(
                    root["path"] + (" · Desktop allowed" if root["desktop"] else "")
                )
                item.setData(C.Qt.UserRole, key)
                entries.addItem(item)
            notice.setText(
                "Remote configuration is on."
                if client.folder_control(machine)
                else "Remote configuration is off. Enable it in Preferences to use these approvals."
            )

        def change(remove=False):
            try:
                entry = entries.currentItem()
                if remove and not entry:
                    return
                if remove:
                    options = dict(remove=entry.data(C.Qt.UserRole))
                else:
                    path = W.QFileDialog.getExistingDirectory(
                        dialog,
                        "Approve a parent folder",
                        str(Path.home()),
                        W.QFileDialog.DontResolveSymlinks,
                    )
                    if not path or not choose(
                        "Approve parent",
                        f"Allow dashboard administrators to share subfolders inside {path}? Folder users can edit or delete files."
                        + (
                            " Administrators may also allow everyone on the shared desktop to edit them."
                            if desktop.isChecked()
                            else ""
                        ),
                    ):
                        return
                    options = dict(path=Path(path), desktop=desktop.isChecked())
                if (
                    not self.can_publish()
                    or self.machine != machine
                    or self.profile["me"]["name"] != user
                ):
                    dialog.reject()
                    return
                if not remove and (missing := client.publishing_tools()):

                    def approved():
                        if (
                            self.machine == machine
                            and self.can_publish()
                            and self.profile["me"]["name"] == user
                        ):
                            client.change_parent(
                                self.path.parent, machine, user, **options
                            )
                            self.folder_generation += 1
                            self.last_sync = 0
                            self.report("Parent folder approved.")

                    dialog.accept()
                    self.install_publishing_tools(missing, approved)
                    return
                client.change_parent(self.path.parent, machine, user, **options)
                desktop.setChecked(False)
                self.folder_generation += 1
                if remove:
                    parent = entry.data(C.Qt.UserRole)
                    for key, item in list(self.managed_publications.items()):
                        if item.get("parent") == parent:
                            self.stop_publication(item)
                            self.managed_publications.pop(key)
                self.last_sync = 0
                refresh()
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                notice.setText(str(exc))

        layout.addLayout(
            row(
                button("Approve folder", change, True),
                button("Remove approval", lambda: change(True)),
                None,
                button("Done", dialog.accept),
            )
        )
        refresh()
        dialog.exec()

    def apply_folders(self, mounts, pubs, status):
        for key, item in self.managed_publications.items():
            if item != pubs.get(key):
                self.stop_publication(item)
        for key, name in self.managed_shares.items():
            if name != mounts.get(key, {}).get("name"):
                self.drop_share(name)
        self.managed_shares = {}
        self.managed_publications = {}
        for key, item in mounts.items():
            name = item["name"]
            if self.approval(item) in self.cfg["shares"]:
                status[key] = "Already local"
                continue
            if client.requirements():
                status[key] = "Install tools"
                continue
            self.managed_shares[key] = name
            self.connect_share(item, remember=False)
            status[key] = "Connected" if name in self.connections else "Starting"
        for key, item in pubs.items():
            root = item["root"]
            if any(
                x.get("root") == root and x.get("publication")
                for x in self.cfg["places"]
            ):
                status[key] = "Already local"
                continue
            self.managed_publications[key] = item
            self.start_publication(item)
            status[key] = (
                "Shared"
                if self.publish_status.get(root) == "Shared through Allmachine"
                else "Starting"
            )
        self.folder_status = status

    def add_folder(self):
        folder = W.QFileDialog.getExistingDirectory(
            self, "Select the folder containing your projects"
        )
        if not folder:
            return

        def inspect():
            if client.network_folder(folder):
                raise ValueError(
                    "Choose a local folder, or connect a share listed by your server."
                )
            return dict(root=folder, kind="local")

        def add(item):
            if any(x["root"] == folder for x in self.cfg["places"]):
                raise ValueError("This folder is already listed.")
            item["name"] = Path(folder).name or folder
            if self.can_publish():
                self.offer_folder(item, adding=True)
            else:
                self.save_local(item, adding=True)
                self.report(
                    "Added privately. To share, sign in with folder access and register this PC in Preferences → Registration."
                )

        self.background(inspect, add)

    def can_publish(self):
        return bool(
            self.portal
            and self.profile.get("can_publish")
            and self.machine.get("server") == self.portal.url
            and self.cfg.get("mode") != "browser"
        )

    def own_share(self, item):
        """A folder this PC shares itself. It is never offered or mounted
        here, whether or not this client is publishing it right now."""
        return (
            bool(self.portal)
            and self.machine.get("server") == self.portal.url
            and client.own_share(item, self.machine)
        )

    def own_folder(self, item):
        if not self.can_publish() or item.get("machine") != self.machine.get("machine"):
            return None
        return next(
            (
                place
                for place in [*self.cfg["places"], *self.managed_publications.values()]
                if place["name"] == item.get("folder")
                and place["root"] in self.publishers
                and self.publication_matches(place)
            ),
            None,
        )

    def publication_matches(self, item):
        opt = item.get("publication", {})
        return (
            self.can_publish()
            and opt.get("server") == self.portal.url
            and opt.get("user") == self.profile["me"]["name"]
            and opt.get("machine") == self.machine["machine"]
        )

    def save_local(self, item, adding=False):
        if adding:
            self.cfg["places"].append(item)
        self.save()
        self.refresh_places()
        for index in range(self.locations.count()):
            if self.locations.itemData(index).get("root") == item["root"]:
                self.locations.setCurrentIndex(index)
                break

    def change_publication(self):
        selected = self.locations.currentData()
        if not selected or selected.get("remote") or selected.get("kind") != "local":
            return
        item = next(x for x in self.cfg["places"] if x["root"] == selected["root"])
        if item.get("publication"):
            if not choose(
                "Stop sharing?",
                "Disconnect everyone using this folder and keep it private on this PC? Close open files first.",
            ):
                return
            self.stop_publication(item)
            item.pop("publication")
            self.save_local(item)
            self.report("Folder is private on this PC.")
        elif self.can_publish():
            self.offer_folder(item)
        else:
            self.report(
                "Sign in with folder access and register this PC in Preferences → Registration to share this folder.",
                True,
            )

    def offer_folder(self, item, adding=False):
        portal = self.portal
        machine = dict(self.machine)
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Add local folder" if adding else "Share folder")
        dialog.setMinimumWidth(435)
        p = W.QVBoxLayout(dialog)
        p.setSpacing(14)
        p.setContentsMargins(22, 22, 22, 22)
        p.addWidget(text(item["root"], "section"))
        p.addWidget(
            text(
                "Share through "
                + portal.url
                + " as "
                + machine["machine"]
                + "? Accounts with folder access can read, change and delete files in this folder. Sharing resumes when you sign in again on this PC."
            )
        )
        desktop = checkbox("Also mount on the shared cloud desktop")
        desktop.setEnabled(
            bool(self.profile.get("desktop_mounts") and self.profile.get("desktop"))
        )
        p.addWidget(desktop)
        p.addWidget(
            text(
                "Everyone using the cloud desktop can read, edit and delete these files, including users without folder access."
                if desktop.isEnabled()
                else "Desktop mounts require server setup and desktop access.",
                "subtle",
            )
        )
        buttons = row(button("Cancel", dialog.reject), None)
        if adding:
            buttons.addWidget(button("Keep private", lambda: dialog.done(2)))
        buttons.addWidget(button("Share folder", dialog.accept, True))
        p.addLayout(buttons)
        decision = dialog.exec()
        if decision == 2 and adding:
            self.save_local(item, adding=True)
            return
        if (
            decision != 1
            or portal is not self.portal
            or machine != self.machine
            or not self.can_publish()
        ):
            return

        def ready(result):
            if (
                self.portal is not portal
                or machine != self.machine
                or not self.can_publish()
                or (not adding and item not in self.cfg["places"])
            ):
                return
            directory, missing = result

            def start():
                if (
                    self.portal is not portal
                    or machine != self.machine
                    or not self.can_publish()
                    or (not adding and item not in self.cfg["places"])
                ):
                    return
                item["publication"] = dict(
                    id=secrets.token_hex(16),
                    directory=directory,
                    machine=machine["machine"],
                    server=portal.url,
                    user=self.profile["me"]["name"],
                    desktop=desktop.isChecked(),
                )
                self.save_local(item, adding)
                self.start_publication(item)

            self.install_publishing_tools(missing, start)

        def inspect():
            return client.local_folder(item["root"]), client.publishing_tools()

        self.background(inspect, ready)

    def install_publishing_tools(self, missing, start):
        if not missing:
            start()
            return
        if self.setting_up or not choose(
            "Install sharing tools?",
            "Install "
            + ", ".join(missing)
            + " in your user environment for folder sharing? Linux may request approval for Python support.",
        ):
            return
        self.setting_up = True
        self.refresh_controls()
        self.report("Installing sharing tools…")

        def complete(error):
            self.setting_up = False
            self.refresh_controls()
            if error:
                self.failed(error)
            else:
                start()

        self.background(
            lambda: client.setup_tools(missing, screen=True), complete, complete
        )

    def stop_publication(self, item):
        publisher = self.publishers.pop(item["root"], None)
        self.publish_status.pop(item["root"], None)
        if publisher:
            publisher.stop()

    def resume_publications(self):
        for item in self.cfg["places"]:
            if self.publication_matches(item):
                self.start_publication(item)

    def start_publication(self, item):
        root = item["root"]
        if root in self.publishers or not self.folders_on() or not self.publication_matches(item):
            return
        publisher = client.FolderPublisher(dict(item), dict(self.machine))
        portal, profile, route = self.portal, self.profile, self.cfg["route"]
        self.publishers[root] = publisher

        def status(message):
            if self.publishers.get(root) is publisher:
                self.publish_status[root] = str(message)
                self.publication_note(self.locations.currentData())
                self.report(
                    item["name"] + " · " + str(message), isinstance(message, Exception)
                )

        def notify(message):
            self.pending.put((status, message))

        def finished(error):
            if self.publishers.get(root) is publisher:
                status(error or "Stopped")
                self.publishers.pop(root)

        status("Starting folder sharing…")
        self.background(
            lambda: publisher.serve(portal, profile, route, notify), finished, finished
        )

    def publication_note(self, item):
        local = bool(item and not item.get("remote") and item["kind"] == "local")
        opt = item.get("publication") if local else None
        self.publish_btn.setVisible(local)
        self.publish_btn.setText("Stop sharing" if opt else "Share folder")
        self.publish_btn.setEnabled(
            bool(opt or (self.can_publish() and self.folders_on() and not self.setting_up))
        )
        self.publish_note.setVisible(local)
        if local:
            message = (
                "Private · Sign in and register this PC to share."
                if not self.can_publish()
                else "Private · Only on this PC"
            )
            if opt:
                message = self.publish_status.get(
                    item["root"],
                    "Paused · Sign in with the sharing account."
                    if self.folders_on()
                    else "Paused · Folders are off.",
                )
                if opt["desktop"]:
                    match = next(
                        (
                            x
                            for x in self.profile.get("locations", [])
                            if x.get("machine") == opt["machine"]
                            and x.get("folder") == item["name"]
                        ),
                        {},
                    )
                    message += (
                        "  ·  Desktop mounted"
                        if match.get("mounted")
                        else "  ·  Desktop requested"
                    )
            self.publish_note.setText(message)

    def open_location(self):
        item = self.locations.currentData()
        place = self.effective(item)
        if place:

            def launch():
                projects(place, demo=place["kind"] == "local")
                client.open_path(place["root"])

            self.background(launch, lambda _: None)

    def effective(self, item):
        if not item:
            return None
        return self.connections.get(item["name"]) if item.get("remote") else item

    def scan(self, *_args):
        self.list_id += 1
        seq = self.list_id
        self.files.clear()
        self.folder_empty.setText(
            "Choose a shared or local folder to see its projects."
        )
        self.paths = {}
        item = self.locations.currentData()
        self.publication_note(item)
        self.open_root.setEnabled(bool(self.effective(item)))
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
                and self.folders_on()
            )
        )
        self.remove.setEnabled(
            bool(item and (not item.get("remote") or approved in self.cfg["shares"]))
        )
        self.locations.setEnabled(not browser and bool(item))
        self.local_btn.setEnabled(not browser)
        if not item:
            self.source_text.setText(
                "Browser-only mode. Open the dashboard from the sidebar, or a desktop under Cloud desktops."
                if browser
                else "No shared folders available. Add a folder from this PC or check dashboard storage settings."
                if self.portal
                else "Sign in to discover storage, or add a folder from this PC."
            )
            return
        place = self.effective(item)
        if not place:
            if not item.get("available"):
                msg = "Storage is offline. Check the folder in dashboard settings."
            elif not approved:
                msg = "Folder access is unavailable. Check Settings → General on the server."
            elif not self.folders_on():
                msg = "Folders are off. Turn on Connect and share folders to connect this one."
            elif item["name"] in self.tunnels:
                msg = "Connecting through Allmachine…"
            else:
                msg = "Connect to edit files directly on the source machine. Keep that machine online."
            self.source_text.setText(msg)
            self.folder_empty.setText(
                "Projects appear here once this folder is connected."
            )
            return
        self.folder_empty.setText("Loading projects…")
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
                + (" project folder" if len(found) == 1 else " project folders")
            )
            self.folder_empty.setText(
                "" if found else "Create a subfolder here for each project."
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
                self.folder_empty.setText("Could not read this folder.")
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
        app = self.cfg.get("editor") if edit else None

        def launch():
            folder = projects(place, demo=place["kind"] == "local")[name]
            client.open_path(folder, app)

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
        self.pause_ports()
        self.disconnect_folders()

    def disconnect_folders(self):
        self.folder_generation += 1
        self.apply_folders({}, {}, {})
        for item in self.cfg["places"]:
            self.stop_publication(item)
        for name in list(self.tunnels):
            self.drop_share(name)

    def forget(self):
        item = self.locations.currentData()
        if not item:
            return

        def forget_item(resume):
            try:
                self.forget_location(item)
            finally:
                resume()

        self.pause_for(
            forget_item,
            worker=True,
            prompt=(
                "Forget location",
                "Close files first. Disconnect and forget this folder on this computer? Files stay on the source machine."
                if item.get("remote")
                else "Stop any sharing and forget this local folder? No files will be deleted.",
            ),
        )

    def forget_location(self, item):
        if item.get("remote"):
            approved = self.approval(item)
            if approved in self.cfg["shares"]:
                self.cfg["shares"].remove(approved)
            self.drop_share(item["name"])
        else:
            self.stop_publication(item)
            self.cfg["places"].remove(item)
        self.save()
        self.refresh_places()

    def folders_on(self):
        """Whether folders may be connected and shared here. Local ones open anyway."""
        return self.cfg.get("mode") != "browser" and self.cfg.get("folders", True)

    def switch_services(self, wanted):
        """Folders and port tunnels as asked for; what is not named stays."""
        folders, tunnels = wanted.get("folders"), wanted.get("tunnels")
        if type(tunnels) is bool and tunnels != self.port_settings["enabled"]:
            self.use_ports(dict(self.port_settings, enabled=tunnels))
        if type(folders) is bool and folders != self.cfg.get("folders", True):
            self.switch_folders(folders)

    def switch_folders(self, enabled):
        self.cfg["folders"] = enabled
        self.folders_btn.setChecked(enabled)
        self.save()
        if enabled:
            self.auto_mount()
            self.resume_publications()
            self.last_sync = 0  # Those set in the dashboard come with it.
        else:
            self.disconnect_folders()
        self.refresh_places()

    def toggle_folders(self, enabled):
        # Shown as changed only once it is: disconnecting asks first.
        self.folders_btn.setChecked(not enabled)

        def change(resume):
            try:
                self.switch_folders(enabled)
                self.report(
                    "Folders are on. Connected and shared folders come back."
                    if enabled
                    else "Folders are off. What was connected and shared is remembered."
                )
            finally:
                resume()
                self.refresh_controls()

        prompt = None
        if not enabled and (self.tunnels or self.publishers):
            self.restore()
            prompt = (
                "Turn off folders?",
                "Close open files first. This disconnects shared folders and stops sharing folders of this PC, until you turn it on again. No files are deleted.",
            )
        self.pause_for(change, worker=not enabled, prompt=prompt)

    def auto_mount(self):
        if not self.portal or not self.folders_on() or self.setting_up:
            return
        for item in self.profile.get("locations", []):
            if (
                item.get("available")
                and not self.own_share(item)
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
            (
                "Install WinFsp and SSHFS-Win on this PC? They make a connected folder appear as a drive. WinFsp is a file system driver, so Windows will ask for an administrator's approval. Both are fetched with winget.\n\n"
                if client.WINDOWS and "winfsp" in missing
                else "Install the missing components on this PC? Linux may request administrator approval for system packages. Python dependencies install for your user.\n\n"
            )
            + ", ".join(missing),
        ):
            return
        self.setting_up = True
        self.refresh_controls()
        self.report("Installing folder connection components…")
        self.scan()

        def done(_):
            self.setting_up = False
            self.refresh_controls()
            self.scan()
            self.report("Folder access is ready.")
            if after:
                after()

        def failed(exc):
            self.setting_up = False
            self.refresh_controls()
            self.scan()
            self.failed(exc)

        self.background(lambda: client.setup_tools(missing), done, failed)

    def connect_share(self, item=None, remember=True):
        manual = item is None
        item = item or self.locations.currentData()
        approval = self.approval(item)
        if (
            not approval
            or self.setting_up
            or not self.folders_on()
            or item["name"] in self.tunnels
            or self.own_share(item)
        ):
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
        tunnel = client.Share(portal.url, item["share"], approval["user"], title=name)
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
            self.ensure_presence()

        def failed(exc):
            if self.tunnels.get(name) is tunnel:
                self.drop_share(name)
                self.scan()
                self.failed(exc)

        self.background(lambda: tunnel.start(portal, profile, mode), connected, failed)

    def registration_settings(self, p):
        self.registration_title = text("Register this computer", "section")
        p.addWidget(self.registration_title)
        self.machine_id = line("Machine ID")
        default = (
            re.sub("[^a-z0-9_-]", "-", socket.gethostname().lower())[:45].strip("-_")
            or "pc"
        )
        self.machine_id.setText(default)
        self.machine_name = line("Display name")
        self.machine_name.setText(socket.gethostname())
        self.machine_id.setToolTip("Machine ID used by agents")
        self.machine_name.setToolTip("Display name in the dashboard")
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
        self.clear_key = button("Forget registration", self.forget_machine)
        p.addLayout(row(self.clear_key, None))
        p.addWidget(
            text(
                "A registered computer shows in the dashboard, where its folders, terminal, screen and agent commands are reached. See all machines there.",
                "subtle",
            )
        )
        p.addStretch()

    def local_command(self, request):
        """Apply local CLI changes on the Qt thread, respecting the normal service lifecycle."""
        op = request.get("op")
        user = self.profile.get("me", {}).get("name")
        if op == "status":
            return dict(
                running=True,
                signed_in_as=user,
                worker=self.running(),
                terminal=bool(self.terminal),
                desktop=self.sharing(),
                mounted=list(self.connections),
                sharing=[Path(p).name for p in self.publishers],
                folders=[
                    x["name"]
                    for x in self.profile.get("locations", [])
                    if x.get("share") and not self.own_share(x)
                ],
            )
        if op == "tunnels" and "settings" not in request:
            return dict(settings=self.port_settings, catalog=self.port_catalog, uses=self.port_uses)
        box = W.QApplication.activeModalWidget()
        waiting = isinstance(box, W.QMessageBox)
        if op == "cancel":
            if waiting:
                box.reject()
                return dict(canceled="A question on the screen was dismissed.")
            if self.pausing and not self.pause_canceled:
                self.cancel_wait()
                return dict(canceled="The pending action was canceled.")
            return dict(canceled=None)
        if waiting:
            raise ValueError(
                "The client is waiting for an answer on its screen. Run allmachine cancel to dismiss the question."
            )
        if self.installing:
            raise ValueError("The client is installing an update. Try again shortly.")
        if self.closing or self.pausing or self.setting_up or self.registering:
            raise ValueError(
                "The client is finishing another action. Try again shortly, or run allmachine cancel."
            )
        if op == "configure":
            if (
                not self.machine
                or self.machine.get("machine") != request["machine"]
                or client.desktop_options(self.machine) != request["before"]
            ):
                raise ValueError("Settings changed. Reopen the menu.")
            if self.machine["server"] != self.cfg["server"]:
                raise ValueError("Select the registered server in Preferences.")
            previous = request["before"]
            machine = client.desktop_configuration(self.machine, request["values"])
            values = machine["managed"]["settings"]

            def apply(resume):
                if previous["autostart"] != values["autostart"]:
                    client.gui_autostart(values["autostart"])
                client.private_json(self.key_path, machine)
                self.machine = machine
                self.folder_generation += 1
                if not client.folder_control(machine):
                    self.apply_folders({}, {}, {})
                self.agent_work.setChecked(values["commands"])
                self.timeout.setValue(values["timeout"])
                self.metrics.setChecked(values["metrics"])
                self.save_worker_choices()
                self.load_management()
                self.next_device_poll = 0
                self.switch_services(request.get("services", {}))
                self.refresh_controls()
                self.start_services()
                self.report("Settings applied from the local CLI.")

            self.pause_for(
                apply,
                worker=request.get("services", {}).get("folders") is False
                or any(
                    values[k] != previous[k]
                    for k in ("worker", "commands", "timeout", "metrics")
                ),
                desktop=values["desktop"] != previous["desktop"],
                terminal=values["terminal"] != previous["terminal"],
            )
            return
        if op == "tunnels":
            if not self.machine:
                raise ValueError("Register this PC first.")
            self.use_ports(request["settings"])
            self.report("Port tunnels changed from the local CLI.")
            return dict(settings=self.port_settings)
        if op == "preferences":
            wanted = request["values"]
            if self.portal and {"server", "mode", "cert_path"} & set(wanted):
                raise ValueError("Sign out to change the server or usage mode.")
            self.use_prefs(client.changed_preferences(self.cfg, wanted))
            self.show_prefs(wanted)
            self.report("Preferences changed from the local CLI.")
            return
        if op == "forget":
            if not self.machine or self.machine.get("machine") != request["machine"]:
                raise ValueError("This PC is not registered as that machine.")
            self.pause_for(self.forget_key, worker=True, desktop=True, terminal=True)
            return
        if op == "services":
            # From allmachine config-menu or set, which asked already.
            def change(resume):
                try:
                    self.switch_services(request)
                    self.report("Services changed from the local CLI.")
                finally:
                    resume()
                    self.refresh_controls()

            self.pause_for(change, worker=request.get("folders") is False)
            return
        if op == "login":
            if (
                self.portal
                or not self.login.isEnabled()
                or request["server"] != self.cfg["server"]
            ):
                raise ValueError("Check Login and the server in Preferences.")
            record = client.saved_login(
                self.path.parent, self.cfg["server"], request["user"], self.machine
            )
            if not record:
                raise ValueError("Missing sign-in for this client.")
            self.username.setText(record["user"])
            self.stay.setChecked(True)
            self.cli_mounts = request.get("mount", [])
            self.sign_in(automatic=True)
            return
        if op == "logout":
            self.resume_at = None
            if self.portal:
                self.pause_for(
                    lambda _: self.finish_sign_out(),
                    worker=True,
                    terminal=True,
                    desktop=True,
                )
            return
        if op in ("restart", "stop", "update"):
            if self.worker_state.text().startswith("Running"):
                raise ValueError("Wait for the running job to finish.")

            def restart(_):
                if op == "stop":
                    return self.finish_quit(None)
                self.close_shares()
                self.lock.unlock()
                client.relaunch(self.base, hidden=not self.isVisible())

            def ready(info):
                if op == "update" and not info:
                    return
                self.pause_for(
                    restart
                    if op != "update"
                    else lambda resume: self.install_update(
                        info, self.update_origin(), resume
                    ),
                    worker=True,
                    terminal=True,
                    desktop=True,
                )

            if op == "update":
                self.background(lambda: updates.check(self.update_origin()), ready)
            else:
                C.QTimer.singleShot(200, self, lambda: ready(None))
            return
        if op in ("mount", "publish") and not self.folders_on():
            raise ValueError("Folders are off in this client. Turn them on under Folders or in the tray menu.")
        if op in ("mount", "unmount"):
            location = next(
                (
                    x
                    for x in self.profile.get("locations", [])
                    if x.get("share") and x["name"] == request.get("name")
                ),
                None,
            )
            if not location or not self.portal:
                raise ValueError(
                    "Sign in and select a shared folder by its exact name."
                )
            if op == "unmount":
                if self.worker_state.text().startswith("Running"):
                    raise ValueError("Wait for active work before disconnecting.")
                if location["name"] in self.managed_shares.values():
                    raise ValueError("Disconnect this folder in Home → Machines.")
                self.forget_location(dict(location, remote=True))
            else:
                if client.requirements():
                    raise ValueError("Run allmachine tools --mount first.")
                if self.own_share(location):
                    raise ValueError(
                        "This folder is shared from this PC. Open it here directly."
                    )
                if self.cfg["mode"] == "browser":
                    raise ValueError("Choose a remote folder in folder mode.")
                approval = self.approval(location)
                if approval not in self.cfg["shares"]:
                    self.cfg["shares"].append(approval)
                    self.save()
                self.auto_mount()
            return
        if op in ("publish", "unpublish"):
            path = request["root"]
            item = next(
                (
                    p
                    for p in self.cfg["places"]
                    if p.get("root") == path and p["kind"] == "local"
                ),
                None,
            )
            if op == "unpublish":
                if not item or not item.get("publication"):
                    raise ValueError("No matching locally shared folder.")
                self.stop_publication(item)
                item.pop("publication")
                self.save_local(item)
                return
            if (
                not self.can_publish()
                or request["user"] != user
                or request["machine"] != self.machine["machine"]
            ):
                raise ValueError("Sign in with folder permissions.")
            if request["desktop"] and not self.profile.get("desktop_mounts"):
                raise ValueError("Desktop mounts are unavailable.")
            if path in self.publishers or item and item.get("publication"):
                raise ValueError("Folder is already shared.")
            adding = item is None
            item = item or dict(kind="local", root=path, name=Path(path).name)
            item["publication"] = dict(
                id=secrets.token_hex(16),
                directory=client.local_folder(path),
                server=self.portal.url,
                user=user,
                machine=self.machine["machine"],
                desktop=request["desktop"] is True,
            )
            self.save_local(item, adding)
            self.start_publication(item)
            return
        raise ValueError("Unknown desktop client command.")

    def monitor(self):
        self.ensure_presence()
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
        if (
            self.resume_at is not None
            and time.monotonic() >= self.resume_at
            and not self.portal
            and not self.pausing
            and not self.installing
        ):
            if (
                self.password.text()
                or self.server.text() != self.cfg.get("server")
                or self.username.text() != self.cfg.get("username")
            ):
                self.resume_at = None
            else:
                self.sign_in(automatic=True)
        self.sync_device()
        if self.portal and time.monotonic() - self.last_sync >= 9:
            self.sync()
        if (
            self.stack.currentIndex() == self.pages["Cloud apps"]
            and self.isVisible()
            and not self.isMinimized()
            and time.monotonic() - self.apps_loaded >= 5
        ):
            self.load_apps()
        self.refresh_controls()

    def sync(self):
        portal = self.portal
        if not portal or self.polling:
            return
        self.last_sync = time.monotonic()
        self.polling = True

        machine = self.machine
        generation = self.folder_generation
        status = dict(self.folder_status)
        browse = self.cfg["mode"] == "browser"

        def fetch():
            profile = portal.call("client-info")
            plan = ({}, {}, {})
            if not browse:
                try:
                    plan = client.folder_plan(
                        self.path.parent, machine, portal, profile, status
                    )
                except PermissionError:
                    raise
                except (ValueError, OSError) as exc:
                    self.pending.put((self.failed, exc))
            return (
                profile,
                portal.call("state")["machines"],
                client.reachable(profile),
                plan,
            )

        def display(result):
            if self.portal is not portal:
                return
            self.polling = False
            profile, machines, nearby, plan = result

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
            for place in self.cfg["places"]:
                if not self.publication_matches(place):
                    self.stop_publication(place)
            self.publication_note(self.locations.currentData())
            if self.terminal and not self.terminal_allowed():
                self.toggle_terminal(False)
            if self.screen and not self.desktop_allowed():
                self.disable_desktop()
            self.refresh_controls()
            self.refresh_route()
            if changed:
                self.refresh_places()
            self.auto_mount()
            if generation == self.folder_generation and machine.get(
                "token"
            ) == self.machine.get("token") and self.folders_on():
                self.apply_folders(*plan)

        def failed(exc):
            if self.portal is portal:
                self.polling = False
                self.route_label.setText("  Reconnecting…")
                if isinstance(exc, PermissionError):
                    self.sign_out(expired=True)
                    if self.running():
                        self.report(
                            "Sign in again to reconnect folders and desktop sharing. Agent commands keep working.",
                            True,
                        )
                        return
                self.failed(exc)

        self.background(fetch, display, failed)

    def worker_page(self, p):
        self.agent_work = checkbox(
            "Allow agent commands", self.cfg.get("agent_work", False)
        )
        self.agent_work.clicked.connect(self.change_work)
        p.addLayout(row(self.agent_work, None))
        self.worker_state = text("Offline", "notice")
        p.addWidget(self.worker_state)
        p.addWidget(
            text(
                "With this permission, anyone on the shared cloud desktop can run any command as your Linux user, including outside project folders. Shared folders mount on demand. Grant it only if you trust everyone and every app with access to that desktop.",
                "subtle",
            )
        )
        p.addWidget(
            text(
                "A registered PC shows as online in the dashboard whenever this client is running. That does not need this permission.",
                "subtle",
            )
        )
        self.timeout = W.QSpinBox()
        self.timeout.setRange(0, 86400)
        self.timeout.setSpecialValueText("No limit")
        self.timeout.setToolTip(
            "Set to 0 for no time limit. You can still cancel a job from the dashboard."
        )
        self.timeout.setValue(self.cfg.get("timeout", 1800))
        self.timeout.setSuffix(" sec")
        self.timeout.setKeyboardTracking(False)
        p.addLayout(
            row(
                text("Command time limit"),
                self.timeout,
                text("0 = no limit", "subtle"),
                None,
            )
        )
        p.addWidget(
            text(
                "Changing the time limit reconnects after the current command finishes.",
                "subtle",
            )
        )
        self.timeout.editingFinished.connect(self.change_worker_options)
        p.addStretch()

    def terminal_page(self, p):
        self.terminal_btn = checkbox("Enable remote terminal")
        self.terminal_btn.clicked.connect(self.toggle_terminal)
        p.addLayout(row(self.terminal_btn, None))
        self.terminal_access = text("", "subtle")
        p.addWidget(self.terminal_access)
        self.terminal_state = text("Disabled", "notice")
        p.addWidget(self.terminal_state)
        p.addWidget(
            text(
                "An authorized dashboard user can control a shell as your Linux account and access files outside projects. Terminal access is independent of agent commands and remote desktop.",
                "subtle",
            )
        )
        self.terminal_tools = button("Install terminal tools", self.setup_terminal)
        p.addLayout(row(self.terminal_tools, None))
        p.addWidget(
            text(
                "Select this computer in the HTTPS dashboard and choose Terminal. Only one person can connect at a time.",
                "subtle",
            )
        )
        self.terminal_log = W.QPlainTextEdit()
        self.terminal_log.setReadOnly(True)
        self.terminal_log.setMaximumBlockCount(80)
        self.terminal_log.setPlaceholderText(
            "Connection events only. Allmachine does not store terminal output."
        )
        p.addWidget(self.terminal_log, 1)

    def setup_terminal(self):
        missing = client.terminal_requirements()
        if not missing:
            self.report("Terminal tools are ready.")
            return
        if not choose(
            "Install terminal tools?",
            "Install Terminado and WebSockets for this Linux account?",
        ):
            return
        self.setting_up = True
        self.refresh_controls()

        def done(error):
            self.setting_up = False
            self.refresh_controls()
            if error:
                self.failed(error)
            else:
                self.report(
                    "Terminal tools installed. Enable remote terminal when ready."
                )

        self.background(lambda: client.setup_tools(missing, screen=True), done, done)

    def machine_service(self, key):
        return bool(
            self.machine.get("server") == self.cfg["server"]
            and self.machine.get("managed", {}).get("settings", {}).get(key)
        )

    def service_enabled(self, key):
        return bool(self.machine.get(key + "_user") or self.machine_service(key))

    def terminal_blocker(self):
        """Why the remote terminal cannot be enabled, or an empty string."""
        managed = not self.portal and self.machine.get("managed")
        if self.machine.get("server") != self.cfg["server"]:
            return "Register this PC with the connected server in Preferences → Registration."
        if managed:
            return ""
        if not self.portal:
            return "Sign in to connect to the dashboard."
        if self.portal.url != self.machine["server"]:
            return "Sign in to the server this PC is registered with."
        if not self.profile.get("can_terminal"):
            return "Remote terminal is disabled for this account in dashboard settings."
        return ""

    def terminal_allowed(self):
        return bool(
            self.machine
            and self.machine.get("server") == self.cfg["server"]
            and (
                (
                    self.portal
                    and self.portal.url == self.machine["server"]
                    and self.profile.get("can_terminal")
                )
                or (not self.portal and self.machine.get("managed"))
            )
        )

    def pause_terminal(self):
        if self.terminal:
            self.terminal.stop()
            self.terminal_state.setText("Disconnecting…")

    def toggle_terminal(self, enabled):
        if not enabled:
            self.pause_terminal()
            self.service_preference("terminal_user", False)
            self.refresh_controls()
            return
        if not self.terminal_allowed() or client.terminal_requirements():
            self.restore()
            self.go("Remote terminal")
            self.report(
                self.terminal_blocker()
                or "Choose Install terminal tools, then enable the terminal again.",
                True,
            )
            self.refresh_controls()
            return
        if (
            choose(
                "Enable remote terminal?",
                "Authorized dashboard users will have a shell with access to this Linux account, including files outside your projects. This choice is saved on this computer.",
            )
            and self.terminal_allowed()
            and self.service_preference("terminal_user", True)
        ):
            self.resume_terminal()
        self.refresh_controls()

    def resume_terminal(self):
        if (
            self.terminal
            or self.pausing
            or self.installing
            or not self.terminal_allowed()
        ):
            return
        if not self.machine_service("terminal") and (
            not self.portal
            or self.machine.get("terminal_user") != self.profile["me"]["name"]
        ):
            return
        session = client.TerminalShare()
        self.terminal = session
        machine = dict(self.machine)
        cert = self.portal.certificate if self.portal else machine.get("certificate")
        self.terminal_state.setText("Starting terminal…")
        self.refresh_controls()

        def progress(msg):
            if self.terminal is session and not session.stop_event.is_set():
                self.terminal_state.setText(msg)
                self.terminal_log.appendPlainText(time.strftime("%H:%M:%S  ") + msg)

        def done(error):
            if self.terminal is session:
                self.terminal = None
                self.terminal_log.appendPlainText("Terminal disconnected.")
                if error and not session.stop_event.is_set():
                    self.service_preference("terminal_user", False)
                    self.failed(error)
                self.refresh_controls()

        self.background(
            lambda: session.serve(
                machine, cert, lambda msg: self.pending.put((progress, msg))
            ),
            done,
            done,
        )

    def ports_page(self, p):
        self.port_share = None
        self.port_catalog, self.port_uses = [], []
        self.port_settings = client.tunnel_settings(self.path.parent)
        self.ports_btn = checkbox("Allow port tunnels")
        self.ports_btn.setChecked(self.port_settings["enabled"])
        self.ports_btn.clicked.connect(self.save_ports)
        p.addLayout(row(self.ports_btn, None))
        self.ports_state = text("Off", "notice")
        p.addWidget(self.ports_state)
        p.addWidget(
            text(
                "A port tunnel makes a port of one computer answer on 127.0.0.1 of another, through your server. Only 127.0.0.1 of each computer is used, never another host on its network.",
                "subtle",
            )
        )
        p.addWidget(text("Published from this computer", "section"))
        p.addWidget(
            text(
                "Ports of this computer that other registered computers and cloud desktops of your server may reach. The public port is the number they see it under.",
                "subtle",
            )
        )
        self.publish_table = W.QTableWidget(0, 4)
        self.publish_table.setHorizontalHeaderLabels(["Port here", "Public port", "Protocol", "Name"])
        self.publish_table.horizontalHeader().setStretchLastSection(True)
        self.publish_table.verticalHeader().hide()
        self.publish_table.setMinimumHeight(150)
        p.addWidget(self.publish_table)
        p.addLayout(
            row(
                button("Add a port", lambda: self.publish_row(dict(port="", public="", proto="tcp", name=""))),
                button("Remove selected", self.remove_publish),
                None,
            )
        )
        p.addWidget(text("Published by other computers", "section"))
        p.addWidget(
            text(
                "Tick a port to make it answer on this computer, on the local port shown. It stays until you untick it, and reconnects by itself.",
                "subtle",
            )
        )
        self.use_table = W.QTableWidget(0, 5)
        self.use_table.setHorizontalHeaderLabels(["Use here", "Computer", "Public port", "Local port", "State"])
        self.use_table.horizontalHeader().setStretchLastSection(True)
        self.use_table.verticalHeader().hide()
        self.use_table.setMinimumHeight(150)
        self.use_table.setColumnWidth(0, 80)
        self.use_table.setColumnWidth(1, 170)
        self.use_table.setColumnWidth(2, 210)
        p.addWidget(self.use_table)
        self.ports_save = button("Save port tunnels", self.save_ports, True)
        p.addLayout(row(self.ports_save, None))
        p.addWidget(
            text(
                "A dashboard administrator can change these settings only if remote configuration is allowed under Preferences.",
                "subtle",
            )
        )
        self.fill_ports()
        p.addStretch()

    def publish_row(self, item):
        table = self.publish_table
        at = table.rowCount()
        table.insertRow(at)
        table.setItem(at, 0, W.QTableWidgetItem(str(item["port"])))
        table.setItem(at, 1, W.QTableWidgetItem(str(item["public"])))
        proto = W.QComboBox()
        proto.addItems(["TCP", "UDP"])
        proto.setCurrentIndex(1 if item["proto"] == "udp" else 0)
        table.setCellWidget(at, 2, proto)
        table.setItem(at, 3, W.QTableWidgetItem(item["name"]))

    def remove_publish(self):
        for index in sorted({i.row() for i in self.publish_table.selectedIndexes()}, reverse=True):
            self.publish_table.removeRow(index)

    def fill_ports(self):
        """Show the saved settings and what other computers publish."""
        self.ports_btn.setChecked(self.port_settings["enabled"])
        self.publish_table.setRowCount(0)
        for item in self.port_settings["publish"]:
            self.publish_row(item)
        self.fill_uses()

    def fill_uses(self):
        table = self.use_table
        table.setRowCount(0)
        taken = {(u["machine"], u["public"], u["proto"]): u for u in self.port_settings["use"]}
        states = {(u["machine"], u["public"], u["proto"]): u for u in self.port_uses}
        offered = {(c["machine"], c["public"], c["proto"]): c for c in self.port_catalog}
        for key in [*offered, *(k for k in taken if k not in offered)]:
            machine, public, proto = key
            use, known = taken.get(key), offered.get(key)
            at = table.rowCount()
            table.insertRow(at)
            tick = W.QTableWidgetItem()
            tick.setFlags(C.Qt.ItemIsUserCheckable | C.Qt.ItemIsEnabled)
            tick.setCheckState(C.Qt.Checked if use else C.Qt.Unchecked)
            tick.setData(C.Qt.UserRole, [machine, public, proto])
            table.setItem(at, 0, tick)
            name = (known or {}).get("name") or ""
            label_ = f"{public}" + ("/udp" if proto == "udp" else "") + (f" · {name}" if name else "")
            for column, value in ((1, machine), (2, label_)):
                cell = W.QTableWidgetItem(value)
                cell.setFlags(C.Qt.ItemIsEnabled)
                table.setItem(at, column, cell)
            table.setItem(at, 3, W.QTableWidgetItem(str((use or {}).get("local", public))))
            state = states.get(key, {})
            words = (
                ""
                if not use
                else "Open on 127.0.0.1:" + str(use["local"])
                if state.get("state") == "open"
                else state.get("error") or ("Not published right now." if not known else "Connecting…")
            )
            cell = W.QTableWidgetItem(words)
            cell.setFlags(C.Qt.ItemIsEnabled)
            table.setItem(at, 4, cell)

    def read_ports(self):
        """The settings as the page shows them now."""

        def number(cell):
            value = (cell.text() if cell else "").strip()
            if not value.isdigit():
                raise ValueError("Ports are numbers from 1 to 65535.")
            return int(value)

        publish = []
        for at in range(self.publish_table.rowCount()):
            port = number(self.publish_table.item(at, 0))
            public = self.publish_table.item(at, 1)
            publish.append(
                dict(
                    port=port,
                    public=number(public) if public and public.text().strip() else port,
                    proto="udp" if self.publish_table.cellWidget(at, 2).currentIndex() else "tcp",
                    name=(self.publish_table.item(at, 3).text() if self.publish_table.item(at, 3) else "").strip(),
                )
            )
        use = []
        for at in range(self.use_table.rowCount()):
            tick = self.use_table.item(at, 0)
            if tick.checkState() == C.Qt.Checked:
                machine, public, proto = tick.data(C.Qt.UserRole)
                use.append(
                    dict(machine=machine, public=public, proto=proto, local=number(self.use_table.item(at, 3)))
                )
        return dict(enabled=self.ports_btn.isChecked(), publish=publish, use=use)

    def save_ports(self, *_):
        try:
            wanted = self.read_ports()
            self.use_ports(wanted)
        except (ValueError, OSError) as exc:
            self.ports_btn.setChecked(self.port_settings["enabled"])
            self.failed(exc)
            return
        self.report("Port tunnels saved.")

    def use_ports(self, wanted):
        saved = client.save_tunnel_settings(self.path.parent, wanted)
        self.port_settings = saved
        self.fill_ports()
        if self.port_share:
            self.port_share.update(saved)
        self.resume_ports()
        if not self.ports_wanted():
            self.pause_ports()
        self.refresh_controls()

    def ports_wanted(self):
        """Connected while tunnels are on, or to take settings from the dashboard."""
        return bool(
            self.machine.get("token")
            and (self.port_settings["enabled"] or client.folder_control(self.machine))
        )

    def pause_ports(self):
        if self.port_share:
            self.port_share.stop()
            self.port_share = None
        self.port_uses = []
        self.ports_state.setText("Off")

    def follow_ports(self):
        """The running session knows what is allowed now, or ends."""
        if self.port_share and not (
            self.port_share.follow(self.machine) and self.ports_wanted()
        ):
            self.pause_ports()

    def resume_ports(self):
        if self.port_share or self.closing or not self.ports_wanted():
            return
        machine = dict(self.machine)

        def settings_changed(settings):
            # Changed from the dashboard, where this computer allows that.
            if self.port_share is session:
                self.port_settings = settings
                self.fill_ports()
                self.report("Port tunnels were changed from the dashboard.")
                self.refresh_controls()

        def status(found):
            if self.port_share is session:
                self.port_catalog, self.port_uses = found
                if not self.use_table.hasFocus():
                    self.fill_uses()

        session = client.TunnelShare(
            self.port_settings,
            self.path.parent,
            lambda settings: self.pending.put((settings_changed, settings)),
            lambda catalog, uses: self.pending.put((status, (catalog, uses))),
        )
        session.follow(machine)
        self.port_share = session
        cert = self.portal.certificate if self.portal else machine.get("certificate")
        self.ports_state.setText("Connecting…")

        def progress(msg):
            if self.port_share is session:
                self.ports_state.setText(msg)

        def done(error):
            if self.port_share is session:
                self.port_share = None
                self.ports_state.setText(str(error) if error else "Off")
                self.refresh_controls()

        self.background(
            lambda: session.serve(
                machine, cert, lambda msg: self.pending.put((progress, msg))
            ),
            done,
            done,
        )

    def management_page(self, p):
        self.autostart = checkbox("Start Allmachine at desktop login")
        self.management = checkbox("Allow remote configuration")
        self.remote_updates = checkbox("Allow dashboard updates")
        for control in (self.autostart, self.management, self.remote_updates):
            p.addWidget(control)
        p.addWidget(
            text(
                "Remote configuration lets dashboard admins enable all services on this PC, including a shell, agent commands, screen sharing and automatic startup. Your account, connection and dashboard permissions stay local.",
                "subtle",
            )
        )
        p.addWidget(
            text(
                "Updates are a separate permission. Only newer client releases from your registered server can be applied.",
                "subtle",
            )
        )
        self.management_status = text("Register this machine first.", "notice")
        p.addWidget(self.management_status)
        p.addStretch()
        self.load_management()

    def management_choices(self):
        """Startup, remote configuration and updates, as saved for this machine."""
        state = self.machine.get("managed", {})
        grants = state.get("grants", {})
        return (
            state.get("settings", {}).get("autostart", False),
            grants.get("remote_config", False),
            grants.get("remote_updates", False),
        )

    def load_management(self):
        state = self.machine.get("managed", {})
        for control, value in zip(
            (self.autostart, self.management, self.remote_updates), self.management_choices(), strict=True
        ):
            control.setChecked(value)
        self.management_status.setText(
            "Services enabled for this registration can start before sign-in."
            if state
            else "Settings are local."
            if self.machine
            else "Register this machine first."
        )

    def save_management(self):
        """Part of Save preferences. Nothing is touched where nothing was changed:
        saving turns the registration into one the dashboard's settings apply to.
        """
        chosen = tuple(c.isChecked() for c in (self.autostart, self.management, self.remote_updates))
        if not self.machine or chosen == self.management_choices():
            return
        old = self.machine.get("managed", {})
        config = self.management.isChecked()
        update = self.remote_updates.isChecked()
        if (
            config
            and not old.get("grants", {}).get("remote_config")
            or update
            and not old.get("grants", {}).get("remote_updates")
        ) and not choose(
            "Approve dashboard access?",
            "Remote configuration allows future control of this Linux account, including terminal, desktop and agent commands. Remote updates install new code from this server. Approve the selected permissions?",
        ):
            self.load_management()
            self.report("Preferences saved, without the changes on the Machine tab.")
            return
        settings = dict(
            worker=True,
            metrics=self.metrics.isChecked(),
            commands=self.agent_work.isChecked(),
            timeout=self.timeout.value(),
            desktop=self.screen_btn.isChecked(),
            terminal=self.terminal_btn.isChecked(),
            autostart=self.autostart.isChecked(),
        )
        try:
            if self.autostart.isChecked() != old.get("settings", {}).get(
                "autostart", False
            ):
                client.gui_autostart(settings["autostart"])
            grants = dict(remote_config=config, remote_updates=update)
            state = dict(
                kind="client",
                settings=settings,
                grants=grants,
                applied=old.get("applied", 0),
                checked=old.get("checked", 0),
                report_once=True,
            )
            machine = dict(self.machine, managed=state)
            client.private_json(self.key_path, machine)
            self.machine = machine
            self.load_management()
            self.follow_ports()
            self.resume_ports()
            self.next_device_poll = 0
            self.folder_generation += 1
            if not config:
                self.apply_folders({}, {}, {})
            self.last_sync = 0
        except OSError as exc:
            self.failed(exc)

    def start_services(self):
        self.ensure_presence()
        self.resume_ports()
        if self.machine_service("desktop"):
            self.resume_desktop()
        if self.machine_service("terminal"):
            self.resume_terminal()

    def sync_device(self):
        state = self.machine.get("managed")
        if (
            not state
            or self.device_polling
            or time.monotonic() < self.next_device_poll
            or self.pausing
            or self.installing
            or self.setting_up
            or self.closing
        ):
            return
        grants = state["grants"]
        if not (
            grants["remote_config"]
            or grants["remote_updates"]
            or state.get("report_once")
        ):
            return
        if self.machine.get("server") != self.cfg["server"]:
            return
        self.device_polling = True
        self.next_device_poll = time.monotonic() + 15
        snapshot = json.loads(json.dumps(self.machine))

        def check():
            new = client.device_poll(
                snapshot, feedback=self.update_feedback, folders=self.cfg.get("folders", True)
            )
            if new["applied"] != state["applied"] and grants["remote_config"]:
                desired = new["settings"]
                if desired["terminal"] and not state["settings"]["terminal"]:
                    missing = client.terminal_requirements()
                    if missing:
                        client.setup_tools(missing, screen=True)
                if (
                    desired["desktop"]
                    and not state["settings"]["desktop"]
                    and client.screen_requirements()
                ):
                    client.setup_screen(snapshot["server"])
            update = None
            if new["checked"] != state["checked"]:
                if new["applied"] != state["applied"]:
                    self.update_feedback = (new["checked"], "settings")
                    new["checked"] = state["checked"]
                else:
                    try:
                        update = updates.check(snapshot["server"])
                    except Exception:
                        self.update_feedback = (new["checked"], "failed")
                        raise
                    if not update:
                        self.update_feedback = None
            else:
                self.update_feedback = None
            return new, update

        def done(result):
            self.device_polling = False
            if (
                snapshot != self.machine
                or self.pausing
                or self.installing
                or self.setting_up
                or self.closing
            ):
                return
            if isinstance(result, Exception):
                self.management_status.setText("Cannot sync. " + str(result)[:140])
                return
            new, update = result
            new.pop("report_once", None)
            folders = new.pop("folders", None)
            if folders == self.cfg.get("folders", True):
                folders = None
            restart_folders = new.pop("restart_folders", False)
            if update:
                reason = None
                if self.worker_state.text().startswith("Running"):
                    reason = "job"
                elif self.terminal_state.text().startswith("Terminal in use"):
                    reason = "terminal"
                elif "Viewer connected" in self.screen_state.text():
                    reason = "viewer"
                elif (self.tunnels or self.publishers) and not restart_folders:
                    reason = "folders"
                if reason:
                    self.update_feedback = (new["checked"], reason)
                    self.management_status.setText(
                        "Update waiting for "
                        + {
                            "job": "active work to finish.",
                            "terminal": "the terminal to disconnect.",
                            "viewer": "the viewer to disconnect.",
                            "folders": "folder connections to close.",
                        }[reason]
                    )
                    if new["checked"] != state["checked"]:
                        self.next_device_poll = time.monotonic() + 10
                    return
                self.update_feedback = None
            changed = new["applied"] != state["applied"]
            if new == state:
                return
            values = new["settings"]
            previous = state["settings"]

            def apply(resume):
                if self.machine != snapshot:
                    resume()
                    return
                if values["autostart"] != previous["autostart"]:
                    client.gui_autostart(values["autostart"])
                machine = dict(self.machine, managed=new)
                if changed:
                    for k in ("terminal_user", "worker_user", "desktop_user"):
                        machine.pop(k, None)
                client.private_json(self.key_path, machine)
                self.machine = machine
                self.agent_work.setChecked(values["commands"])
                self.timeout.setValue(values["timeout"])
                self.metrics.setChecked(values["metrics"])
                self.cfg["agent_work"] = values["commands"]
                self.save_worker_choices()
                self.load_management()
                if folders is not None:
                    self.switch_folders(folders)
                self.refresh_controls()
                if update:
                    request_id = new["checked"]

                    def failed_update():
                        # Do not acknowledge an update that failed to install.
                        self.machine["managed"]["checked"] = state["checked"]
                        client.private_json(self.key_path, self.machine)
                        self.update_feedback = (request_id, "failed")
                        self.next_device_poll = time.monotonic() + 15
                        self.start_services()

                    self.install_update(update, machine["server"], failed_update)
                elif changed:
                    self.start_services()
                    self.report("Dashboard settings applied.")

            self.pause_for(
                apply,
                worker=bool(update)
                or folders is False
                or any(
                    values[k] != previous[k]
                    for k in ("worker", "commands", "metrics", "timeout")
                ),
                desktop=bool(update) or values["desktop"] != previous["desktop"],
                terminal=bool(update) or values["terminal"] != previous["terminal"],
            )

        self.background(check, done, done)

    def remote_page(self, p):
        p.addWidget(
            text(
                "Let authorized dashboard users view and control this Linux session. Agent commands can stay off.",
                "subtle",
            )
        )
        self.screen_btn = checkbox("Enable remote desktop")
        self.screen_btn.clicked.connect(self.toggle_screen)
        p.addLayout(row(self.screen_btn, None))
        self.screen_state = text("Disabled", "notice")
        p.addWidget(self.screen_state)
        self.access_check = text("", "subtle")
        self.tool_check = text("", "subtle")
        p.addWidget(text("Connection checks", "section"))
        p.addWidget(self.access_check)
        p.addWidget(self.tool_check)
        self.check_btn = button("Run checks", self.check_desktop)
        self.vnc_btn = button("Install VNC tools", self.setup_vnc)
        # Nothing to install on Windows: the client serves the screen itself.
        self.vnc_btn.setVisible(not client.WINDOWS)
        self.forget_display_btn = button("Forget display", self.forget_display)
        self.forget_display_btn.setToolTip(
            "Sharing pauses while you clear the saved COSMIC display."
        )
        self.admin_input_btn = button("", self.admin_input)
        self.admin_input_btn.setVisible(client.WINDOWS)
        self.show_admin_input()
        p.addLayout(row(self.check_btn, self.vnc_btn, self.forget_display_btn, self.admin_input_btn, None))
        self.screen_log = W.QPlainTextEdit()
        self.screen_log.setReadOnly(True)
        self.screen_log.setMaximumBlockCount(120)
        self.screen_log.setMinimumHeight(105)
        self.screen_log.setPlaceholderText(
            "Checks, connections and errors will appear here."
        )
        p.addLayout(
            row(
                text("Activity log", "section"),
                None,
                button("Clear", self.screen_log.clear),
            )
        )
        p.addWidget(self.screen_log, 1)
        p.addWidget(
            text(
                "Enabling saves your choice for this account on this PC. Signing out or quitting stops access until your next sign-in. Disable it here or from the tray to keep it off.",
                "subtle",
            )
        )

    def log_desktop(self, message):
        self.screen_log.appendPlainText(
            time.strftime("%H:%M:%S  ") + str(message)[:350]
        )

    def check_desktop(self, log=True):
        missing = client.screen_requirements()
        session = (
            "Windows"
            if client.WINDOWS
            else "COSMIC Wayland"
            if client.cosmic_session()
            else ("Wayland" if client.wayland() else "X11")
        )
        vnc = (
            "Screen sharing built in"
            if client.WINDOWS
            else "Install TigerVNC"
            if any(item.endswith("_vnc") for item in missing)
            else "TigerVNC ready"
        )
        sockets = (
            "Install WebSockets" if "websockets" in missing else "WebSockets ready"
        )
        self.tool_check.setText(f"{session}  ·  {vnc}  ·  {sockets}")
        self.refresh_controls()
        if log:
            self.log_desktop(self.access_check.text())
            self.log_desktop(self.tool_check.text())
            if self.portal:
                self.sync()
        return not missing

    def sharing(self):
        return self.screen is not None

    def setup_vnc(self):
        if self.setting_up or self.installing or self.pausing:
            return
        missing = client.screen_requirements()
        session = "Wayland" if client.wayland() else "X11"
        if not missing:
            self.check_desktop()
            self.report(f"TigerVNC and WebSockets are ready for {session}.")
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
        self.pause_for(
            lambda resume: self.install_vnc(resume, origin, cosmic, session),
            desktop=True,
            prompt=(
                "Install VNC tools?",
                f"Install {', '.join(components)} for {session} on this computer? {details}",
            ),
        )

    def install_vnc(self, resume, origin, cosmic, session):
        self.setting_up = True
        self.log_desktop("Installing VNC tools…")
        self.report("Installing VNC tools…")
        self.refresh_controls()
        self.scan()

        def finished(error):
            self.setting_up = False
            self.refresh_controls()
            self.scan()
            resume()
            if error:
                self.log_desktop(
                    "VNC installation failed. Check the client message for details."
                )
                self.failed(error)
                return
            self.check_desktop()
            self.report(f"TigerVNC and WebSockets are ready for {session}.")

        self.background(
            (lambda: client.setup_screen(origin)) if cosmic else client.setup_screen,
            finished,
            finished,
        )

    def show_admin_input(self):
        ready = client.admin_input_ready()
        self.admin_input_btn.setText(
            "Take back administrator windows" if ready else "Allow windows with administrator rights…"
        )
        self.admin_input_btn.setToolTip(
            "Removes the helper that lets viewers use windows with administrator rights."
            if ready
            else "Windows blocks a viewer's mouse and keyboard while such a window is in front. This sets up a helper, and Windows asks for permission."
        )

    def admin_input(self):
        if not self.machine:
            self.report("Register this PC first.", True)
            return
        remove = client.admin_input_ready()
        self.admin_input_btn.setEnabled(False)
        self.log_desktop("Windows asks for permission. Answer it at this PC.")

        def done(fingerprint):
            self.admin_input_btn.setEnabled(True)
            self.show_admin_input()
            self.log_desktop(
                "Administrator windows are out of reach again."
                if remove
                else "Viewers can be allowed to control administrator windows. Key: " + fingerprint
            )

        def failed(exc):
            self.admin_input_btn.setEnabled(True)
            self.show_admin_input()
            self.log_desktop(exc)
            self.failed(exc)

        machine = dict(self.machine)
        self.background(lambda: client.admin_input_setup(machine, remove=remove), done, failed)

    def forget_display(self):
        if not self.machine:
            return

        def forget_choice(resume):
            client.display_choice(self.machine).unlink(missing_ok=True)
            self.log_desktop("Display choice cleared.")
            self.report("Display choice cleared. COSMIC will ask again.")
            resume()

        self.pause_for(
            forget_choice,
            desktop=True,
            prompt=(
                "Forget display?",
                "Ask which display to share the next time a dashboard viewer connects to this PC?",
            ),
        )

    def desktop_allowed(self):
        if (
            not self.portal
            and self.machine.get("managed")
            and self.machine["server"] == self.cfg["server"]
        ):
            return True
        return bool(
            self.portal
            and self.machine.get("server") == self.portal.url
            and self.profile.get("can_share")
        )

    def service_preference(self, field, enabled):
        # Keep consent with the private registration. A new key starts disabled.
        machine = dict(self.machine)
        if machine.get("managed"):
            machine = json.loads(json.dumps(self.machine))
            values = machine["managed"]["settings"]
            values[field.removesuffix("_user")] = enabled
            if field == "worker_user":
                values["commands"] = enabled and self.agent_work.isChecked()
            machine.pop(field, None)
        elif enabled:
            machine[field] = self.profile["me"]["name"]
        else:
            machine.pop(field, None)
        try:
            client.private_json(self.key_path, machine)
        except OSError as exc:
            self.failed(exc)
            self.refresh_controls()
            return False
        self.machine = machine
        return True

    def pause_desktop(self):
        if self.screen:
            self.screen_stopping = True
            self.screen.stop()
            self.screen_state.setText("Disconnecting…")

    def disable_desktop(self):
        self.pause_desktop()
        if self.service_enabled("desktop"):
            self.service_preference("desktop_user", False)
        self.refresh_controls()

    def toggle_screen(self, enabled):
        if not enabled:
            self.disable_desktop()
            return
        if not self.desktop_allowed() or not self.check_desktop():
            self.restore()
            self.go("Remote desktop")
            self.report(
                "Complete the remote desktop checks and install any missing VNC tools first.",
                True,
            )
            self.refresh_controls()
            return
        prompt = (
            "In COSMIC, select one display and choose Always allow to remember it, or Allow once to be asked again."
            if client.cosmic_session()
            else "Approve any Linux screen-sharing prompt."
        )
        portal = self.portal
        if (
            not choose(
                "Enable remote desktop?",
                "Authorized dashboard users can see and control your current Linux session. Access starts now and resumes when you sign in again with this account. Disable it at any time in Remote desktop or the tray. "
                + prompt,
            )
            or self.portal is not portal
            or not self.desktop_allowed()
            or self.installing
            or self.setting_up
        ):
            self.refresh_controls()
            return
        if self.service_preference("desktop_user", True):
            self.resume_desktop()

    def resume_desktop(self):
        if (
            self.sharing()
            or self.pausing
            or self.installing
            or not self.desktop_allowed()
            or not (
                self.machine_service("desktop")
                or (
                    self.portal
                    and self.machine.get("desktop_user") == self.profile["me"]["name"]
                )
            )
        ):
            return
        if not self.check_desktop(log=False):
            self.log_desktop(
                "Missing tools. Install VNC tools, then enable remote desktop again."
            )
            self.service_preference("desktop_user", False)
            self.refresh_controls()
            self.report(
                "Remote desktop needs setup. Open Remote desktop to check tools.", True
            )
            return
        screen = client.ScreenShare()
        self.screen = screen
        self.screen_stopping = False
        machine = dict(self.machine)
        cert = (
            self.portal.certificate if self.portal else self.machine.get("certificate")
        )
        self.screen_state.setText("Starting remote desktop…")
        self.log_desktop(self.screen_state.text())
        self.refresh_controls()

        def notify(message):
            def update(text):
                if self.screen is screen and not screen.stop_event.is_set():
                    if text != self.screen_state.text():
                        self.log_desktop(text)
                    self.screen_state.setText(text)
                    self.tray.setToolTip("Allmachine · " + text)

            self.pending.put((update, message))

        def share():
            if not screen.stop_event.is_set():
                screen.serve(machine, cert, notify)

        def done(error):
            if self.screen is screen:
                self.screen = None
                self.tray.setToolTip("Allmachine")
                if error and not self.screen_stopping:
                    self.log_desktop("Remote desktop stopped. " + str(error))
                    self.service_preference("desktop_user", False)
                    self.failed(error)
                else:
                    self.log_desktop("Remote desktop stopped.")
                self.refresh_controls()

        self.background(share, done, done)

    def change_work(self, enabled):
        # Apply the change only after confirmation, including when a worker
        # must stop accepting jobs before the prompt is displayed.
        self.agent_work.setChecked(self.cfg.get("agent_work", False))
        prompt = None
        if enabled:
            prompt = (
                "Allow agent commands?",
                "Anyone on the shared cloud desktop can run any command as your Linux account while this client is running. This includes reading, changing or deleting files outside projects. Allow this on this PC?",
            )

        def change(resume):
            self.cfg["agent_work"] = enabled
            self.agent_work.setChecked(enabled)
            self.save_worker_choices()
            resume()

        self.pause_for(change, worker=True, prompt=prompt)

    def change_worker_options(self):
        if self.pausing or (
            self.cfg.get("timeout", 1800) == self.timeout.value()
            and self.cfg["worker_metrics"] == self.metrics.isChecked()
        ):
            return

        def apply(resume):
            self.save_worker_choices()
            resume()

        self.pause_for(apply, worker=True)

    def running(self):
        return bool(self.worker and self.worker.is_alive())

    def refresh_controls(self):
        self.follow_ports()
        active = self.running()
        self.session_note.setVisible(bool(self.portal))
        if self.portal:
            self.session_note.setText(
                "Your sign-in renews while connected. This PC restores it for up to "
                + str(self.profile.get("persistent_days", 30))
                + " days offline."
                if self.profile.get("persistent_days") and self.portal.saved
                else "Your sign-in renews while this client stays connected."
                if self.profile.get("renew_launcher")
                else "This server uses a fixed sign-in timeout. Sign in again when it expires."
            )
        valid = self.machine.get("server") == self.cfg["server"]
        registered = bool(self.machine)
        allowed = bool(self.portal and self.profile.get("can_register"))
        self.register_btn.setEnabled(
            allowed and not registered and not active and not self.registering
        )
        self.import_btn.setEnabled(
            not active and not registered and not self.registering
        )
        self.indicate("Folders", bool(self.portal) and self.folders_on())
        self.folders_btn.setEnabled(self.cfg.get("mode") != "browser" and not self.setting_up and not self.installing)
        self.ports_btn.setEnabled(valid and registered)
        self.indicate("Agent commands", active and self.agent_work.isChecked())
        self.indicate("Remote desktop", self.sharing())
        available = not self.setting_up and not self.installing
        self.folder_tools.setEnabled(available)
        self.check_btn.setEnabled(available)
        self.vnc_btn.setEnabled(available)
        self.indicate("Remote terminal", bool(self.terminal))
        self.indicate("Port tunnels", bool(self.port_share) and self.port_settings["enabled"])
        terminal_on = self.service_enabled("terminal")
        self.terminal_btn.setChecked(terminal_on)
        self.terminal_btn.setEnabled(
            terminal_on or (available and self.terminal_allowed() and not self.terminal)
        )
        self.terminal_tools.setEnabled(available and not self.terminal)
        self.set_gates(not valid)
        self.terminal_access.setText(
            self.terminal_blocker()
            or "Registered  ·  Server allows remote terminal"
        )
        for control in (self.autostart, self.management, self.remote_updates):
            control.setEnabled(registered and available)
        self.prefs_save.setEnabled(available)
        if not self.terminal:
            self.terminal_state.setText("Paused" if terminal_on else "Disabled")
        enabled = self.service_enabled("desktop")
        self.screen_btn.setChecked(enabled)
        self.screen_btn.setEnabled(
            enabled or (self.desktop_allowed() and available and not self.sharing())
        )
        if not self.portal:
            access = "Sign in to connect to the dashboard."
        elif not valid:
            access = "Register this PC with the connected server in Preferences → Registration."
        elif not self.profile.get("can_share"):
            access = "Remote desktop is disabled in dashboard settings."
        else:
            access = "Signed in  ·  Registered  ·  Server allows remote desktop"
        self.access_check.setText(access)
        if not self.sharing():
            self.screen_state.setText(
                "Paused temporarily"
                if enabled and (self.pausing or self.installing or self.setting_up)
                else "Paused · Sign in with the account that enabled remote desktop."
                if enabled
                else "Disabled"
            )
        self.forget_display_btn.setVisible(registered and client.cosmic_session())
        self.forget_display_btn.setEnabled(available)
        self.registration_title.setText(
            "Machine registration" if registered else "Register this computer"
        )
        self.clear_key.setVisible(registered)
        self.clear_key.setEnabled(registered and available)
        self.clear_key.setToolTip(
            "Pauses agent commands and remote connections before confirmation."
        )
        self.register_btn.setVisible(not registered)
        self.import_btn.setVisible(not registered)
        self.machine_id.setEnabled(not registered)
        self.machine_name.setEnabled(not registered)
        if registered:
            self.machine_id.setText(self.machine["machine"])
            self.machine_name.setText(
                self.machine.get("name") or self.machine["machine"]
            )
        self.worker_note.setText(
            (
                "Registered · " + self.machine["server"]
                if valid
                else "This machine is registered with a different server."
            )
            if registered
            else "Sign in as an admin or import a private registration file from Home → Machines."
        )
        stopping = active and self.stop_event.is_set()
        if not active:
            self.worker_state.setText(
                "Paused temporarily"
                if self.pausing or self.installing
                else "Offline · Register this PC in Preferences → Registration."
                if not valid
                else "Offline · Browser access only is selected in Preferences."
                if self.cfg.get("mode") == "browser"
                else "Connecting…"
            )
        for field in (self.agent_work, self.timeout, self.metrics):
            field.setEnabled(valid and available and not stopping)
        self.install_btn.setEnabled(available and not self.checking)
        self.install_btn.setToolTip(
            "Pauses agent commands and remote connections before confirmation."
        )
        self.refresh_tray()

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
            + " and store its key privately on this PC? You can enable Remote terminal, Remote desktop and Agent commands separately.",
        ):
            return
        self.registering = True
        self.refresh_controls()

        def failed(exc):
            self.registering = False
            self.failed(exc)
            self.refresh_controls()

        def done(reply):
            self.registering = False
            self.set_machine(portal.url, reply["id"], name, reply["key"])
            self.sync()

        self.background(lambda: portal.call("machine", body), done, failed)

    def import_file(self):
        path, _ = W.QFileDialog.getOpenFileName(
            self, "Private registration file", "", "Registration (*.toml)"
        )
        if not path:
            return
        try:
            cfg = load(path)
            url = client.address(cfg["url"])
            if url != self.cfg["server"]:
                raise ValueError("Choose a registration file for the connected server.")
            if choose(
                "Import machine",
                "Use the registration key for "
                + cfg["machine"]
                + "? Remote desktop and agent work are controlled separately on this PC.",
            ):
                self.set_machine(url, cfg["machine"], cfg["machine"], cfg["token"])
        except (ValueError, TypeError, KeyError, OSError) as exc:
            self.failed(exc)

    def set_machine(self, url, machine, name, key):
        if not client.label(machine) or not isinstance(key, str) or len(key) < 32:
            raise ValueError("Invalid machine registration.")
        item = dict(server=url, machine=machine, name=name, token=key)
        client.private_json(self.key_path, item)
        self.machine = item
        self.load_management()
        self.refresh_places()
        self.refresh_controls()
        self.resume_ports()
        self.report(
            "Registered. Configure Agent commands, Remote terminal and Remote desktop independently."
        )

    def forget_machine(self):
        if not self.machine:
            return

        self.pause_for(
            self.forget_key,
            worker=True,
            desktop=True,
            terminal=True,
            prompt=(
                "Forget registration",
                "Remove this PC’s local key, saved display and sharing permissions? To revoke it on the server use Home → Machines.",
            ),
        )

    def forget_key(self, _):
        client.display_choice(self.machine).unlink(missing_ok=True)
        self.key_path.unlink(missing_ok=True)
        for place in self.cfg["places"]:
            self.stop_publication(place)
            place.pop("publication", None)
        if self.machine_service("autostart"):
            client.gui_autostart(False)
        self.folder_generation += 1
        self.apply_folders({}, {}, {})
        self.machine = {}
        self.follow_ports()
        self.load_management()
        self.auto_pending = False
        self.refresh_places()
        self.agent_work.setChecked(False)
        self.cfg["agent_work"] = False
        self.cfg.pop("tasks", None)
        self.cfg.pop("worker_root", None)
        self.save()
        self.refresh_controls()
        self.report("Registration forgotten on this PC.")

    def save_worker_choices(self, *_):
        if self.machine.get("managed"):
            prefs = self.machine["managed"]["settings"]
            prefs.update(
                worker=True,
                commands=self.agent_work.isChecked(),
                timeout=self.timeout.value(),
                metrics=self.metrics.isChecked(),
            )
            client.private_json(self.key_path, self.machine)
        self.cfg.update(
            worker_metrics=self.metrics.isChecked(),
            timeout=self.timeout.value(),
        )
        self.save()

    def worker_permitted(self):
        """Presence needs only a registration with the selected server."""
        return bool(self.machine and self.machine.get("server") == self.cfg["server"])

    def ensure_presence(self):
        """Keep this registered PC online in the dashboard while the client runs.

        Agent commands are a separate permission; without it the connection
        only reports that the PC is there.
        """
        if (
            self.worker_permitted()
            and self.cfg.get("mode") != "browser"
            and not self.running()
            and time.monotonic() >= self.presence_retry
        ):
            self.start_worker()

    def work_shares(self):
        if not self.folders_on():
            return []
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
            own = self.own_folder(item)
            if own:
                result.append(dict(own))
                done.set()
                return
            if self.own_share(item):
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

    def stop_worker(self):
        self.auto_pending = False
        if self.running():
            self.stop_event.set()
            self.worker_state.setText("Stopping once the running commands have finished…")
            self.refresh_controls()

    def start_worker(self):
        if (
            self.running()
            or self.pausing
            or self.installing
            or self.setting_up
            or self.closing
        ):
            return
        self.auto_pending = False
        if not self.machine or self.machine.get("server") != self.cfg["server"]:
            return
        try:
            certificate = (
                Path(self.cfg["cert_path"]).read_text()
                if self.cfg.get("cert_path")
                and client.private_address(self.machine["server"])
                else None
            )
        except OSError as exc:
            self.failed(exc)
            return
        self.save_worker_choices()
        cfg = dict(
            url=self.machine["server"],
            token=self.machine["token"],
            machine=self.machine["machine"],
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

        def status(message):
            if self.stop_event is stop and not stop.is_set():
                self.worker_state.setText(message)

        def notify(message):
            self.pending.put((status, message))

        def finished(_):
            if self.stop_event is not stop:
                return
            if not stop.is_set():
                # It ended by itself, for example a revoked key. Do not retry at once.
                self.presence_retry = time.monotonic() + 30
            self.refresh_controls()

        def work():
            try:
                client.start_worker(cfg, stop, notify)
            finally:
                self.pending.put((finished, None))

        self.worker = threading.Thread(target=work, daemon=False)
        self.worker.start()
        self.refresh_controls()

    def preferences_page(self, p):
        tabs = self.pref_tabs = W.QTabWidget()
        self.pref_index = {}
        p.addWidget(tabs)
        for title, setup in (
            ("Connection", self.connection_settings),
            ("Registration", self.registration_settings),
            ("Client", self.launcher_settings),
            ("Folder shortcuts", self.shortcut_settings),
            ("Machine", self.management_page),
        ):
            panel = W.QWidget()
            layout = W.QVBoxLayout(panel)
            layout.setContentsMargins(0, 14, 0, 6)
            layout.setSpacing(9)
            setup(layout)
            self.pref_index[title] = tabs.addTab(panel, title)
        self.prefs_save = button("Save preferences", self.save_prefs, True)
        p.addLayout(row(self.prefs_save, None))
        p.addStretch()

    def updates_page(self, p):
        self.checking = False
        p.addWidget(text("Installed version " + updates.label(), "section"))
        self.update_text = text("Not checked yet.", "subtle")
        p.addWidget(self.update_text)
        self.update_btn = button("Check for updates", self.check_update)
        self.install_btn = button("Install update", self.do_update, True)
        self.install_btn.hide()
        p.addLayout(row(self.update_btn, self.install_btn, None))
        p.addWidget(
            text(
                "Updates come from the server this client was installed from. Installing restarts the client and briefly disconnects shared folders, agent commands and remote access.",
                "subtle",
            )
        )
        p.addWidget(text("What’s new", "section"))
        self.change_log = W.QPlainTextEdit()
        self.change_log.setReadOnly(True)
        self.change_log.setAccessibleName("Change log")
        self.change_log.setPlainText(updates.describe(updates.news()))
        p.addWidget(self.change_log, 1)

    def show_update(self, info):
        """Mark the Updates entry in the sidebar when a newer version waits."""
        tab = self.links[list(self.pages).index("Updates")]
        tab.setText("Updates  ●" if info else "Updates")
        tab.setAccessibleName("Updates · new version available" if info else "Updates")

    def apply_theme(self):
        value = self.cfg.get("theme", "system")
        hint = G.QGuiApplication.styleHints()
        dark = value == "dark" or (
            value == "system"
            and hasattr(hint, "colorScheme")
            and hint.colorScheme() == C.Qt.ColorScheme.Dark
        )
        self.setStyleSheet(STYLE + (DARK_STYLE if dark else ""))

    def theme_changed(self):
        self.cfg["theme"] = self.theme.currentData()
        self.apply_theme()
        self.save()

    def launcher_settings(self, p):
        p.addWidget(text("Appearance", "section"))
        self.theme = W.QComboBox()
        for value in ("System", "Light", "Dark"):
            self.theme.addItem(value, value.lower())
        self.theme.setCurrentIndex(
            max(0, self.theme.findData(self.cfg.get("theme", "system")))
        )
        self.theme.currentIndexChanged.connect(self.theme_changed)
        p.addWidget(self.theme)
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
            "Keep running in the background when I close the window",
            self.cfg.get("tray", True),
        )
        self.startup_check = checkbox(
            "Check for client updates on startup", self.cfg["check_updates"]
        )
        p.addWidget(self.to_tray)
        p.addWidget(self.startup_check)
        p.addWidget(text("Dashboard status", "section"))
        self.metrics = checkbox(
            "Report system details, CPU, memory and disk usage",
            self.cfg["worker_metrics"],
        )
        self.metrics.clicked.connect(self.change_worker_options)
        p.addWidget(self.metrics)
        p.addWidget(
            text(
                "Shown on this PC’s card in the dashboard. Applies at once; the PC still shows as online when this is off.",
                "subtle",
            )
        )
        p.addStretch()

    def shortcut_settings(self, p):
        p.addWidget(text("Mount shortcuts", "section"))
        p.addWidget(
            text(
                "Save preferences to move shortcuts for connected folders. Files and mount points stay in place.",
                "subtle",
            )
        )
        self.link_parent = line("Choose an existing location")
        self.link_name = line("Folder name")
        preview = text("", "subtle")
        preview.setTextInteractionFlags(C.Qt.TextSelectableByMouse)

        def show_path():
            preview.setText(
                str(Path(self.link_parent.text()) / self.link_name.text() / "Projects")
            )

        def browse():
            path = W.QFileDialog.getExistingDirectory(
                self, "Choose shortcut location", self.link_parent.text()
            )
            if path:
                self.link_parent.setText(path)

        def reset():
            self.link_parent.setText(str(Path.home()))
            self.link_name.setText(client.DEFAULT_LINK_FOLDER)

        self.link_parent.textChanged.connect(show_path)
        self.link_name.textChanged.connect(show_path)
        self.link_parent.setText(str(self.mount_links.folder.parent))
        self.link_name.setText(self.mount_links.folder.name)
        p.addWidget(text("Parent location"))
        p.addLayout(row((self.link_parent, 1), button("Browse", browse)))
        p.addWidget(text("Folder name"))
        p.addWidget(self.link_name)
        p.addWidget(text("Example shortcut"))
        p.addWidget(preview)
        p.addLayout(row(button("Restore default", reset), None))
        p.addStretch()

    def save_prefs(self):
        try:
            name = self.link_name.text()
            if not client.label(name):
                raise ValueError(
                    "Choose an absolute parent location and a single folder name."
                )
            prefs = client.changed_preferences(
                self.cfg,
                dict(
                    shortcut_folder=str(Path(self.link_parent.text()).expanduser() / name),
                    server=self.server.text(),
                    mode=self.mode.currentData(),
                    cert_path=self.cert_path.text(),
                    editor=self.editor.text(),
                    route=self.mode_route.currentData(),
                    check_updates=self.startup_check.isChecked(),
                    tray=self.to_tray.isChecked(),
                ),
            )
            self.use_prefs(prefs)
        except (OSError, RuntimeError, ValueError) as exc:
            self.report(str(exc), True)
            return
        self.save_management()

    def show_prefs(self, names):
        """The window's fields for preferences that were changed from outside it."""
        for name, box in (("theme", self.theme), ("mode", self.mode), ("route", self.mode_route)):
            if name in names:
                box.setCurrentIndex(max(0, box.findData(self.cfg[name])))
        if "tray" in names:
            self.to_tray.setChecked(self.cfg["tray"])
        if "check_updates" in names:
            self.startup_check.setChecked(self.cfg["check_updates"])
        if "editor" in names:
            self.editor.setText((self.cfg["editor"] or [""])[0])
        if {"server", "cert_path"} & set(names):
            self.server.setText(self.cfg["server"])
            self.cert_path.setText(self.cfg.get("cert_path", ""))
        if "shortcut_folder" in names:
            self.link_name.setText(self.mount_links.folder.name)
            self.link_parent.setText(str(self.mount_links.folder.parent))

    def use_prefs(self, prefs):
        old = self.mount_links
        folder = Path(prefs.get("shortcut_folder") or old.folder)
        moving = folder != old.folder
        staged = {}
        try:
            if moving:
                links = client.MountLinks(self.path.parent, Path.home(), folder)
                links.prepare()
                links.remove()
                for key, place in self.connections.items():
                    staged[key] = links.add(key, place)
            client.private_json(self.path, prefs)
        except (OSError, ValueError, RuntimeError) as exc:
            for key in staged:
                try:
                    links.remove(self.connections[key]["mount"])
                except (OSError, ValueError) as cleanup:
                    exc = f"{exc} Could not remove new shortcut. {cleanup}"
            raise ValueError(f"Could not save preferences. {exc}") from None
        self.cfg.update(prefs)
        self.apply_theme()
        self.refresh_route()
        self.server.setText(prefs["server"])
        self.refresh_controls()
        self.report("Preferences saved.")
        if moving:
            self.mount_links = links
            self.shortcuts = staged
            self.link_parent.setText(str(folder.parent))
            for place in self.connections.values():
                try:
                    old.remove(place["mount"])
                except (OSError, ValueError) as exc:
                    self.report(
                        f"Preferences saved. Could not remove old shortcut. {exc}", True
                    )
        self.scan()

    def update_origin(self):
        return self.site.get("updates_url", self.site["url"])

    def check_update(self, automatic=False):
        if self.checking or self.installing:
            return
        self.checking = True
        self.update_text.setText("Looking for updates…")
        self.install_btn.setEnabled(False)

        def done(result):
            info, entries = result
            self.checking = False
            self.info = info
            self.install_btn.setVisible(bool(info))
            self.show_update(info)
            self.change_log.setPlainText(updates.describe(entries))
            self.refresh_controls()
            if info:
                number = updates.label(updates.offered(info))
                self.install_btn.setText("Install " + number)
                self.update_text.setText("Version " + number + " available. " + self.update_origin())
                self.report("Client " + number + " available in Updates.")
            else:
                self.update_text.setText("Up to date · " + updates.label())

        def failed(exc):
            self.checking = False
            self.info = None
            self.install_btn.hide()
            self.show_update(None)
            self.update_text.setText("Could not check for updates. " + str(exc))
            if not automatic:
                self.failed(exc)

        def look():
            origin = self.update_origin()
            return updates.check(origin), updates.news(origin)

        self.background(look, done, failed)

    def do_update(self):
        if not self.info:
            self.check_update()
            return
        if self.setting_up or self.checking:
            return
        info, origin = self.info, self.update_origin()
        self.pause_for(
            lambda resume: self.install_update(info, origin, resume),
            worker=True,
            desktop=True,
            terminal=True,
            prompt=(
                "Install update",
                f"Install client {updates.label(updates.offered(info))} from {origin} and restart? Close open files first. Shared folders will disconnect.",
            ),
        )

    def install_update(self, info, origin, resume):
        self.installing = True
        self.install_btn.setEnabled(False)
        self.refresh_controls()

        def restart(_):
            self.close_shares()
            self.lock.unlock()
            client.relaunch(self.base, hidden=not self.isVisible())

        def failed(exc):
            self.installing = False
            self.info = None
            self.install_btn.hide()
            self.refresh_controls()
            resume()
            self.failed(exc)

        self.background(
            lambda: updates.install(origin, info, self.base),
            restart,
            failed,
        )

    def init_tray(self):
        self.menu = W.QMenu(self)
        for name, fn in [
            ("Show Allmachine", self.restore),
            ("Dashboard", self.open_dashboard),
        ]:
            self.menu.addAction(name).triggered.connect(fn)
        self.tray_desktops = self.menu.addMenu("Cloud desktops")
        self.fill_desktops(self.tray_desktops)
        self.tray_apps = self.menu.addMenu("Cloud apps")
        self.tray_apps.menuAction().setVisible(False)
        self.menu.addSeparator()
        self.tray_folders = self.menu.addAction("Enable folders")
        self.tray_folders.triggered.connect(self.folders_btn.click)
        self.tray_commands = self.menu.addAction("Enable agent commands")
        self.tray_commands.triggered.connect(self.agent_work.click)
        self.tray_terminal = self.menu.addAction("Enable remote terminal")
        self.tray_terminal.triggered.connect(self.terminal_btn.click)
        self.tray_screen = self.menu.addAction("Enable remote desktop")
        self.tray_screen.triggered.connect(self.screen_btn.click)
        self.tray_ports = self.menu.addAction("Enable port tunnels")
        self.tray_ports.triggered.connect(self.ports_btn.click)
        self.menu.addSeparator()
        self.menu.addAction("Quit").triggered.connect(self.quit)
        self.menu.aboutToShow.connect(self.refresh_tray)
        self.tray = self.tray_icon("Allmachine")
        # At login the client can be there before the bar that has the tray.
        self.tray_timer = C.QTimer(self)
        self.tray_timer.timeout.connect(self.find_tray)
        self.tray_timer.start(3000)
        self.find_tray()

    def tray_icon(self, tip):
        tray = W.QSystemTrayIcon(self.windowIcon(), self)
        tray.setContextMenu(self.menu)
        tray.setToolTip(tip)
        tray.activated.connect(
            lambda reason: (
                self.restore()
                if reason in (W.QSystemTrayIcon.Trigger, W.QSystemTrayIcon.DoubleClick)
                else None
            )
        )
        return tray

    def find_tray(self):
        """Show the icon as soon as there is a tray for it.

        Qt never registers an icon that was made before the tray was there, so
        this makes a new one. A tray that restarts later gets that one again
        from Qt.
        """
        if not tray_ready():
            return
        self.tray_timer.stop()
        before, self.tray = self.tray, self.tray_icon(self.tray.toolTip())
        before.deleteLater()
        self.tray.show()

    def refresh_tray(self):
        for action, toggle, on, off in [
            (self.tray_folders, self.folders_btn, "Enable folders", "Disable folders"),
            (self.tray_ports, self.ports_btn, "Enable port tunnels", "Disable port tunnels"),
            (
                self.tray_terminal,
                self.terminal_btn,
                "Enable remote terminal",
                "Disable remote terminal",
            ),
            (
                self.tray_commands,
                self.agent_work,
                "Enable agent commands",
                "Disable agent commands",
            ),
            (
                self.tray_screen,
                self.screen_btn,
                "Enable remote desktop",
                "Disable remote desktop",
            ),
        ]:
            action.setText(off if toggle.isChecked() else on)
            action.setEnabled(
                toggle.isEnabled() and not self.pausing and not self.installing
            )
        self.tray_commands.setVisible(self.worker_permitted())

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.installing:
            event.ignore()
        elif self.closing:
            event.accept()
        elif self.cfg.get("tray", True):
            # Also without a tray: the bar that has it may be restarting, and the
            # application menu opens the window again.
            event.ignore()
            self.hide()
            if not self.cfg.get("tray_hint_shown"):
                # Say once that closing the window leaves the services running.
                self.cfg["tray_hint_shown"] = True
                try:
                    self.save()
                except OSError:
                    pass
                if self.tray.isVisible() and tray_ready():
                    self.tray.showMessage(
                        STILL_RUNNING,
                        "Folders and enabled services stay connected. Use the tray icon to reopen or quit.",
                        self.windowIcon(),
                        8000,
                    )
                else:
                    still_running()
        else:
            event.ignore()
            self.quit()

    def quit(self):
        if self.installing or self.pausing:
            return
        prompt = None
        if (
            self.running()
            or self.sharing()
            or self.terminal
            or self.tunnels
            or self.publishers
        ):
            self.restore()
            prompt = (
                "Quit Allmachine",
                "Quit and disconnect shared folders? Close open project files first.",
            )
        self.pause_for(
            self.finish_quit, worker=True, desktop=True, terminal=True, prompt=prompt
        )

    def terminate(self):
        """Leave now, without prompts. Used when the local CLI ends the client."""
        if self.closing:
            return
        self.closing = True
        for stop in (self.stop_worker, self.pause_desktop, self.pause_terminal):
            try:
                stop()
            except (OSError, ValueError, RuntimeError):
                pass
        self.tray.hide()
        W.QApplication.quit()

    def finish_quit(self, _):
        self.close_shares()
        self.closing = True
        self.tray.hide()
        W.QApplication.quit()


WINDOWS_COMMANDS = dict(
    status="Show whether the client runs and what it is doing",
    start="Start the client if it is not running",
    show="Bring the client's window to the front",
    restart="Restart the client",
    quit="Stop the client",
    update="Check for a newer client and install it",
    notes="Share notes with the other agents of the server",
    agents='What the agents are doing; allmachine -x "WHAT" says what you do',
)


def windows_ask(folder, op):
    """Send one command to the running client. None when it is not running."""
    try:
        record = json.loads((folder / "control.json").read_text())
        with socket.create_connection(("127.0.0.1", int(record["port"])), 5) as sock:
            sock.settimeout(45)
            sock.sendall(json.dumps(dict(op=op, token=record["token"])).encode())
            sock.shutdown(socket.SHUT_WR)
            with sock.makefile("rb") as stream:
                return json.loads(stream.read(65536) or b"{}")
    except (OSError, ValueError, KeyError):
        return None


def windows_cli(argv, base, folder):
    """The allmachine command on Windows: a few words to the running client."""
    action = argv[0] if argv else "help"
    if action in client.AGENT_COMMANDS:
        try:
            machine = json.loads((folder / "machine.json").read_text())
        except (OSError, ValueError):
            machine = None
        try:
            return client.agent_command(argv, machine)
        except (OSError, ValueError) as exc:
            print("Allmachine:", exc)
            return 1
    if action not in WINDOWS_COMMANDS or len(argv) > 1:
        print("Usage: allmachine COMMAND\n")
        for name, text_ in WINDOWS_COMMANDS.items():
            print(f"  {name:<8} {text_}")
        return 0 if action in ("help", "-h", "--help") else 2
    if action == "start":
        if windows_ask(folder, "status"):
            print("Allmachine is already running.")
            return 0
        subprocess.Popen(
            [sys.executable.replace("python.exe", "pythonw.exe"), str(base / "run.py")],
            cwd=str(base),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        print("Allmachine started.")
        return 0
    if action == "show":
        (folder / "show-window").touch()
        print("Asked the client to show its window.")
        return 0
    reply = windows_ask(folder, dict(quit="stop").get(action, action))
    if reply is None:
        print("Allmachine is not running. Start it with: allmachine start")
        return 1
    if "error" in reply:
        print(reply["error"])
        return 1
    if action == "status":
        on = lambda value: "on" if value else "off"  # noqa: E731
        print("Allmachine", updates.label(), "is running.")
        print("Signed in as:", reply.get("signed_in_as") or "nobody")
        print("Agent presence:", on(reply.get("worker")), "| terminal:", on(reply.get("terminal")), "| remote desktop:", on(reply.get("desktop")))
        print("Connected folders:", ", ".join(reply.get("mounted") or []) or "none")
        print("Shared from this PC:", ", ".join(reply.get("sharing") or []) or "none")
    else:
        print(dict(restart="Restarting.", quit="Stopping.", update="Checking for an update; the client restarts if there is one.")[action])
    return 0


def run():
    base = Path(__file__).resolve().parents[1]
    hidden = sys.argv[1:] == [client.HIDDEN]
    if client.WINDOWS and len(sys.argv) > 1 and not hidden:
        # Anything after the program's name is a command for the running client.
        raise SystemExit(windows_cli(sys.argv[1:], base, client.config_dir()))
    site = json.loads((base / "site.json").read_text())
    folder = client.config_dir()
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if W is None:
        from tkinter import messagebox

        messagebox.showinfo(
            "Allmachine",
            "Install PySide6 (Qt for Python) or run sh install.sh from the latest dashboard download to enable the full client. Opening the basic client.",
        )
        cfg = client.settings(folder / "preferences.json", site)
        cfg.setdefault("kind", "browser")
        client.launch({**cfg, **site})
        return
    app = W.QApplication(sys.argv)
    if client.WINDOWS:
        # The same look as on Linux, where the styles were made: the native
        # Windows style draws tick boxes and number fields the sheet hides.
        app.setStyle("Fusion")
    app.setApplicationName("Allmachine")
    app.setDesktopFileName("allmachine")
    app.setQuitOnLastWindowClosed(False)
    lock = C.QLockFile(str(folder / "launcher.lock"))
    if not lock.tryLock(0):
        if not hidden:
            (folder / "show-window").touch()
        return
    client.forget_chat(folder)
    window = Window(base, folder, site)
    window.lock = lock
    try:
        if base == Path.home() / ".local/share/allmachine":
            install_command()
            client.hide_autostart()
        start_control(window)
    except (OSError, ValueError) as exc:
        window.report("Local CLI unavailable. " + str(exc), True)
    app.aboutToQuit.connect(window.close_shares)
    # allmachine quit --force and restart --force send SIGTERM. Leave through
    # the event loop so shared folders close first, even behind an open prompt.
    signal.signal(
        signal.SIGTERM, lambda *_: C.QTimer.singleShot(0, window, window.terminate)
    )
    if not hidden:
        window.show()
    app.exec()
    lock.unlock()
