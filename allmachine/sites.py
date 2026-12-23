"""Runtime dashboard settings. The private Selkies upstream keeps its boot origin."""

import json
import re
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException

from .accounts import SESSION_SECONDS, transaction
from .app_spec import app_pattern, valid_app
from .common import label, private_ipv4, web_url
from .desktop_spec import valid_id


@dataclass(frozen=True)
class Site:
    origin: str
    # The address cloud desktops are streamed from. It serves nothing else,
    # so a page from inside a desktop never runs with the dashboard's origin.
    desktop: bool = False
    # The ID of the only cloud desktop at this address, where each has its own.
    desk: str = ""
    # The ID of the cloud app this address belongs to. All of it is the app's.
    app: str = ""

    @property
    def secure(self):
        return self.origin.startswith("https://")

    @property
    def cookie(self):
        if self.app:
            return "__Host-allmachine-app" if self.secure else "allmachine-app"
        if self.desktop:
            return "__Host-allmachine-desktop" if self.secure else "allmachine-desktop"
        return "__Host-allmachine" if self.secure else "allmachine-session"


def starred(pattern, hosts):
    """What stands for the * of this address in the host name asked for, or None."""
    if not pattern or len(hosts) != 1:
        return None
    before, after = pattern.removeprefix("https://").split("*")
    host = hosts[0].lower()
    key = host[len(before) : len(host) - len(after)]
    return key if host == before + key + after else None


def https_address(value, *, origin=True):
    """Accept an exact HTTPS hostname, with an optional port and no credentials."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise HTTPException(400, "Enter an HTTPS address.")
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    try:
        if not value.isascii() or re.search(r"[\s\\?#@]", value):
            raise ValueError()
        parts = urlsplit(web_url(value, origin=origin))
        host = parts.hostname
        if (
            not host
            or len(host) > 253
            or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                for part in host.split(".")
            )
        ):
            raise ValueError()
        port = parts.port
        if port == 0 or parts.netloc.endswith(":"):
            raise ValueError()
        return (
            "https://"
            + host
            + (f":{port}" if port and port != 443 else "")
            + parts.path
        )
    except ValueError:
        raise HTTPException(
            400,
            "Use a valid HTTPS hostname without credentials, a query or a fragment.",
        ) from None


DEFAULTS = dict(
    server_name="Allmachine server",
    session_hours=SESSION_SECONDS // 3600,
    renew_launchers=True,
    launcher_days=30,
    desktop_access="operator",
    command_access="operator",
    client_access="viewer",
    share_access="admin",
    remote_access="admin",
    terminal_access="admin",
    tunnel_access="admin",
    agent_commands=True,
    agent_context=True,
    # Experimental, so somebody has to switch it on.
    notes_enabled=False,
    client_address="current",
    history_limit=25,
    offline_seconds=20,
    updates=True,
)


def validate_general(data):
    if set(data) != set(DEFAULTS) or not label(data.get("server_name")):
        raise HTTPException(400, "Enter a valid server name and complete all settings.")
    for key, low, high in (
        ("session_hours", 1, 168),
        ("launcher_days", 1, 365),
        ("history_limit", 5, 100),
        ("offline_seconds", 10, 300),
    ):
        if type(data[key]) is not int or not low <= data[key] <= high:
            raise HTTPException(
                400, f"Choose {key.replace('_', ' ')} from {low} to {high}."
            )
    for key in (
        "desktop_access",
        "command_access",
        "client_access",
        "share_access",
        "remote_access",
        "terminal_access",
        "tunnel_access",
    ):
        if data[key] not in ("operator", "admin", "off") and not (
            key == "client_access" and data[key] == "viewer"
        ):
            raise HTTPException(400, "Choose a valid access level.")
    if (
        type(data["agent_commands"]) is not bool
        or type(data["agent_context"]) is not bool
    ):
        raise HTTPException(400, "Choose whether to enable agent commands.")
    if type(data["renew_launchers"]) is not bool:
        raise HTTPException(400, "Choose whether to renew Linux client sessions.")
    if type(data["notes_enabled"]) is not bool:
        raise HTTPException(400, "Choose whether to switch on notes.")
    if type(data["updates"]) is not bool:
        raise HTTPException(400, "Choose whether to offer client updates.")
    if data["client_address"] not in ("current", "primary"):
        raise HTTPException(400, "Choose a valid client address.")
    return data


class Sites:
    def __init__(
        self,
        public_url,
        lan_ip,
        path,
        tls_port=None,
        desktop_url=None,
        desktop_tls_port=None,
        http_port=8790,
        app_url=None,
    ):
        self.path = path
        self.lock = threading.Lock()
        self.public = Site(public_url)
        self.public_host = urlsplit(public_url).netloc
        self.lan = self.direct = None
        self.desk = self.desks = self.desk_direct = None
        self.apps = app_pattern(app_url) if app_url else None
        if desktop_url and "*" in desktop_url:
            self.desks = app_pattern(desktop_url, "DESKTOP_URL")
            if self.desk_of([self.public_host]):
                raise ValueError("PUBLIC_URL must not be an address that DESKTOP_URL gives to a desktop.")
        elif desktop_url:
            if urlsplit(desktop_url).netloc == self.public_host:
                raise ValueError("DESKTOP_URL must differ from PUBLIC_URL in host or port.")
            self.desk = Site(desktop_url, True)
        if lan_ip:
            if not private_ipv4(lan_ip):
                raise ValueError("LAN_IP must be a private IPv4 address.")
            # The port people reach plain HTTP on, which the host can remap.
            self.lan_host = f"{lan_ip}:{http_port}"
            if self.lan_host == self.public_host:
                raise ValueError("Choose distinct public and LAN hosts.")
            self.lan = Site("http://" + self.lan_host)
            if tls_port is not None:
                if not 1 <= tls_port <= 65535 or tls_port == http_port:
                    raise ValueError("Invalid LAN_HTTPS_PORT.")
                self.direct_host = lan_ip if tls_port == 443 else f"{lan_ip}:{tls_port}"
                if self.direct_host == self.public_host:
                    raise ValueError("Choose distinct public and LAN hosts.")
                self.direct = Site("https://" + self.direct_host)
                if desktop_tls_port is not None:
                    if not 1 <= desktop_tls_port <= 65535 or desktop_tls_port in (
                        http_port,
                        tls_port,
                    ):
                        raise ValueError("Invalid DESKTOP_HTTPS_PORT.")
                    self.desk_direct_host = f"{lan_ip}:{desktop_tls_port}"
                    self.desk_direct = Site("https://" + self.desk_direct_host, True)
        with transaction(path) as db:
            stored = {
                r[0]: json.loads(r[1])
                for r in db.execute(
                    "SELECT name,value FROM preferences WHERE name IN ('general','network')"
                )
            }
        saved = stored.get("general", {})
        # Preserve any existing restrictions on agent commands during upgrade.
        if "task_access" in saved:
            saved.setdefault("command_access", saved.pop("task_access"))
        if "notes_enabled" not in saved:
            self._keep_notes(saved)
        self.general = {**DEFAULTS, **saved}
        network = stored.get("network", {})
        # A change in the deployment URL is an explicit host-side recovery path.
        if network.get("base") != public_url:
            network = dict(
                primary=public_url, aliases=[], lan_enabled=True, lan_http=True
            )
        self.network = network

    def _keep_notes(self, saved):
        """Notes were on before they became an experimental feature. They stay on
        where there are some, and that is kept, whatever is deleted later."""
        with transaction(self.path) as db:
            there = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='notes'").fetchone()
            if there and db.execute("SELECT 1 FROM notes LIMIT 1").fetchone():
                saved["notes_enabled"] = True
                db.execute("INSERT OR REPLACE INTO preferences VALUES ('general',?)", (json.dumps(saved),))

    def permits(self, key, user):
        role = self.general[key]
        return bool(
            user
            and role != "off"
            and (
                user["role"] == "admin"
                or role == "viewer"
                or (user["role"] == "operator" and role == "operator")
            )
        )

    def describe(self):
        return dict(
            general=self.general,
            network=dict(
                **self.network,
                base_url=self.public.origin,
                lan_url=self.lan.origin if self.lan else None,
                direct_url=self.direct.origin if self.direct else None,
            ),
        )

    def _network(self, data, current):
        def normalize(value):
            if value == self.public.origin:
                return value
            address = https_address(value)
            if self.lan and (
                urlsplit(address).netloc == self.lan_host
                or (self.direct and address == self.direct.origin)
            ):
                raise HTTPException(400, "Use a different hostname for HTTPS.")
            if self.desk_of([urlsplit(address).netloc]) or self.app_of([urlsplit(address).netloc]):
                raise HTTPException(400, "That address belongs to a cloud desktop or an app.")
            return address

        primary = normalize(data.get("primary"))
        aliases = data.get("aliases")
        if not isinstance(aliases, list) or len(aliases) > 16:
            raise HTTPException(400, "Use at most 16 additional addresses.")
        aliases = list(dict.fromkeys(normalize(value) for value in aliases))
        aliases = [value for value in aliases if value != primary]
        enabled = data.get("lan_enabled")
        http = data.get("lan_http", True)
        if type(enabled) is not bool or type(http) is not bool:
            raise HTTPException(400, "Choose whether to allow LAN access.")
        if self.lan and current in (self.lan, self.direct):
            if not enabled or (current == self.lan and not http):
                raise HTTPException(
                    409, "Open Settings over HTTPS before turning off LAN access."
                )
        elif current.origin not in [primary, *aliases]:
            if (
                current.origin == self.network["primary"]
                and primary != current.origin
                and len(aliases) < 16
            ):
                aliases.append(current.origin)
            else:
                raise HTTPException(
                    409, "Keep your current address until you sign in at another one."
                )
        return dict(
            base=self.public.origin,
            primary=primary,
            aliases=aliases,
            lan_enabled=enabled,
            lan_http=http,
        )

    def save(self, body, current):
        section = body.get("section")
        data = body.get("values")
        if section not in ("general", "network") or not isinstance(data, dict):
            raise HTTPException(400, "Choose a settings section.")
        with self.lock:
            values = (
                self._network(data, current)
                if section == "network"
                else validate_general(data)
            )
            with transaction(self.path) as db:
                if section == "general":
                    if (
                        not values["renew_launchers"]
                        or values["client_access"] == "off"
                    ):
                        db.execute("DELETE FROM launcher_logins")
                    else:
                        db.execute(
                            "UPDATE launcher_logins SET expires=MIN(expires,last_used+?)",
                            (values["launcher_days"] * 86400,),
                        )
                        if values["client_access"] != "viewer":
                            db.execute(
                                "DELETE FROM launcher_logins WHERE name IN (SELECT name FROM users WHERE role='viewer' OR (role='operator' AND ?='admin'))",
                                (values["client_access"],),
                            )
                db.execute(
                    "INSERT OR REPLACE INTO preferences VALUES (?,?)",
                    (section, json.dumps(values)),
                )
            if section == "network":
                self.network = values
            else:
                self.general = values
        return values

    def desktop_for(self, site, key):
        """Where this cloud desktop is streamed for a visitor of this dashboard address.

        None means there is no separate address and desktops share this one.
        """
        if site in (self.lan, self.direct):
            return self.desk_direct
        return self.desk_site(key) if self.desks else self.desk

    def dashboard_for(self, site):
        """The dashboard address that belongs to a desktop address."""
        return self.direct if site == self.desk_direct else Site(self.network["primary"])

    def desk_site(self, key):
        """The address of one cloud desktop, where each has its own."""
        return Site(self.desks.replace("*", key), True, desk=key)

    def desk_of(self, hosts):
        """The cloud desktop that is asked for by this host name."""
        key = starred(self.desks, hosts)
        return self.desk_site(key) if valid_id(key) else None

    def app_site(self, key):
        """The address of one cloud app, where this installation has any."""
        return Site(self.apps.replace("*", key), app=key) if self.apps else None

    def app_of(self, hosts):
        """The cloud app that is asked for by this host name."""
        key = starred(self.apps, hosts)
        return self.app_site(key) if valid_app(key) else None

    def resolve(self, conn):
        hosts = conn.headers.getlist("host")
        if own := self.app_of(hosts) or self.desk_of(hosts):
            return own
        network = self.network
        tls = conn.scope["scheme"] in ("https", "wss")
        if self.desk and hosts == [urlsplit(self.desk.origin).netloc]:
            return self.desk
        if (
            self.lan
            and network["lan_enabled"]
            and conn.client
            and private_ipv4(conn.client.host)
        ):
            if self.desk_direct and tls and hosts == [self.desk_direct_host]:
                return self.desk_direct
            if self.direct and tls and hosts == [self.direct_host]:
                return self.direct
            if network["lan_http"] and not tls and hosts == [self.lan_host]:
                return self.lan
        for address in [network["primary"], *network["aliases"]]:
            if hosts == [urlsplit(address).netloc]:
                return Site(address)
        return None
