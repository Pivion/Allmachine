"""Persistent certificate for the optional direct LAN desktop listener."""

import hashlib
import os
import ssl
import subprocess
import tempfile
from pathlib import Path

from .common import private_ipv4


def certificate(directory, address):
    if not private_ipv4(address):
        raise ValueError("LAN_IP must be a private IPv4 address.")
    root = Path(directory) / "lan-tls" / address
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key, cert = root / "server.key", root / "server.crt"
    if not (cert.is_file() and key.is_file()):
        with tempfile.TemporaryDirectory(dir=root) as work:
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "ec",
                    "-pkeyopt",
                    "ec_paramgen_curve:prime256v1",
                    "-noenc",
                    "-sha256",
                    "-days",
                    "365",
                    "-subj",
                    f"/CN={address}",
                    "-addext",
                    f"subjectAltName=IP:{address}",
                    "-addext",
                    "basicConstraints=critical,CA:FALSE",
                    "-addext",
                    "keyUsage=critical,digitalSignature",
                    "-addext",
                    "extendedKeyUsage=serverAuth",
                    "-keyout",
                    "server.key",
                    "-out",
                    "server.crt",
                ],
                cwd=work,
                check=True,
                timeout=20,
                stdout=subprocess.DEVNULL,
            )
            os.chmod(Path(work) / "server.key", 0o600)
            os.replace(Path(work) / "server.key", key)
            os.replace(Path(work) / "server.crt", cert)
    pem = cert.read_text()
    fingerprint = (
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest().hex(":").upper()
    )
    return dict(ssl_keyfile=str(key), ssl_certfile=str(cert)), dict(
        pem=pem, fingerprint=fingerprint
    )
