"""Resolve the browser origin from the configured hosts, including WebSockets."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from .common import private_ipv4


@dataclass(frozen=True)
class Site:
    origin: str

    @property
    def secure(self):
        return self.origin.startswith("https://")

    @property
    def cookie(self):
        return "__Host-allmachine" if self.secure else "allmachine-session"


class Sites:
    def __init__(self, public_url, lan_ip):
        self.public = Site(public_url)
        self.public_host = urlsplit(public_url).netloc
        self.lan = None
        if lan_ip:
            if not private_ipv4(lan_ip):
                raise ValueError("LAN_IP must be a private IPv4 address.")
            self.lan_host = f"{lan_ip}:8790"
            if self.lan_host == self.public_host:
                raise ValueError("Choose distinct public and LAN hosts.")
            self.lan = Site("http://" + self.lan_host)

    def resolve(self, conn):
        hosts = conn.headers.getlist("host")
        if hosts == [self.public_host]:
            return self.public
        if (
            self.lan
            and hosts == [self.lan_host]
            and conn.client
            and private_ipv4(conn.client.host)
        ):
            return self.lan
        return None
