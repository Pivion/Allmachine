"""Proxmox: the pinned connection, a desktop's permissions and guest operations."""

import json
import re
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from allmachine import proxmox
from allmachine.proxmox import PERMISSIONS, Connection, Proxmox, Refused

TOKEN = "allmachine@pve!agents"
SECRET = "0123abcd-test-only-secret"
KEY = "ssh-ed25519 " + "A" * 68 + " agent@desktop"


class Stand:
    """A small model of a Proxmox host: enough of its API to act on."""

    def __init__(self):
        self.calls = []
        self.tasks = 0
        self.agent = True
        self.execs = {}
        self.guests = {
            100: dict(type="qemu", name="web", node="pve1", status="running", tags=""),
            9000: dict(
                type="qemu", name="ubuntu-cloud", node="pve1", status="stopped", template=1,
                config=dict(scsi0="local-lvm:base-9000-disk-0,size=4G"),
            ),
            9001: dict(
                type="lxc", name="debian-ct", node="pve1", status="stopped", template=1,
                config=dict(rootfs="local-lvm:base-9001-disk-0,size=2G"),
            ),
        }  # fmt: skip
        self.backups = []

    def task(self):
        self.tasks += 1
        return f"UPID:pve1:0000{self.tasks:04d}:task:"

    def resources(self):
        found = []
        for vmid, g in self.guests.items():
            found.append(
                dict(
                    vmid=vmid,
                    type=g["type"],
                    name=g["name"],
                    node=g["node"],
                    status=g["status"],
                    template=g.get("template", 0),
                    tags=g.get("tags", ""),
                    maxcpu=g.get("config", {}).get("cores", 1),
                    maxmem=g.get("config", {}).get("memory", 512) * 1048576,
                    maxdisk=4 * 1073741824,
                    pool=g.get("pool", ""),
                )
            )
        return found

    def request(self, method, path, params=None, timeout=30):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        self.calls.append((method, path, params))
        if path == "/version":
            return dict(version="8.2.4")
        if path == "/access/permissions":
            return {} if getattr(self, "blind", False) else {"/": {"VM.Audit": 1}}
        if getattr(self, "blind", False) and path == "/nodes":
            return [dict(node="pve1", status="online")]
        if path == "/nodes":
            return [dict(node="pve1", status="online", cpu=0.25, maxcpu=16, mem=8 << 30, maxmem=64 << 30, disk=50 << 30, maxdisk=500 << 30, uptime=90000)]  # fmt: skip
        if path == "/cluster/resources":
            if params.get("type") == "storage":
                return [dict(storage="local-lvm", node="pve1", status="available", disk=100 << 30, maxdisk=400 << 30, content="images,rootdir")]  # fmt: skip
            return self.resources()
        if path == "/cluster/nextid":
            return str(max(k for k in self.guests if k < 9000) + 1)
        if "/tasks/" in path:
            return dict(status="stopped", exitstatus="OK")
        if path == "/nodes/pve1/storage":
            return [dict(storage="local", content="vztmpl,iso")]
        if path == "/nodes/pve1/qemu" and method == "POST":
            self.guests[int(params["vmid"])] = dict(
                type="qemu", name=params["name"], node="pve1", status="stopped",
                tags=params.get("tags", ""), pool=params.get("pool", ""), config=dict(params),
            )  # fmt: skip
            return self.task()
        if path.startswith("/nodes/pve1/storage/"):
            if params.get("content") == "iso":
                return [dict(volid="local:iso/debian-12.9.0-amd64-netinst.iso", size=3 << 29)]
            if params.get("content") == "vztmpl":
                return [dict(volid="local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst")]
            return [b for b in self.backups if b["vmid"] == params.get("vmid")]
        if path == "/nodes/pve1/vzdump":
            self.backups.append(dict(vmid=params["vmid"], volid=f"backups:backup/vzdump-{params['vmid']}.zst", ctime=1, size=1 << 30))  # fmt: skip
            return self.task()
        if path == "/nodes/pve1/lxc" and method == "POST":
            self.guests[int(params["vmid"])] = dict(
                type="lxc", name=params["hostname"], node="pve1", status="stopped",
                tags=params.get("tags", ""), pool=params.get("pool", ""), config=dict(params),
            )  # fmt: skip
            return self.task()
        found = re.fullmatch(r"/nodes/pve1/(qemu|lxc)/(\d+)(/.*)?", path)
        if not found:
            raise ValueError("Proxmox refused (501). " + path)
        vmid, rest = int(found[2]), found[3] or ""
        guest = self.guests.get(vmid)
        if not guest or guest["type"] != found[1]:
            raise ValueError("Proxmox refused (500). no such guest")
        config = guest.setdefault("config", {})
        if rest == "/clone":
            new = dict(guest, name=params.get("name") or params.get("hostname"), status="stopped", tags="", config=dict(config), pool=params.get("pool", ""))  # fmt: skip
            new.pop("template", None)
            self.guests[int(params["newid"])] = new
            return self.task()
        if rest == "/config":
            if method == "GET":
                return config
            config.update(params)
            if "tags" in params:
                guest["tags"] = params["tags"]
            return None
        if rest == "/resize":
            config[params["disk"]] = re.sub(r"size=\w+", "size=" + params["size"], config[params["disk"]])
            return None
        if rest == "/status/current":
            return dict(status=guest["status"])
        if rest.startswith("/status/"):
            guest["status"] = "running" if rest.endswith(("start", "reboot")) else "stopped"
            return self.task()
        if rest == "/snapshot":
            if method == "GET":
                return [*guest.setdefault("snapshots", []), dict(name="current")]
            guest.setdefault("snapshots", []).append(dict(name=params["snapname"], snaptime=5, description=params.get("description", "")))  # fmt: skip
            return self.task()
        if rest.startswith("/snapshot/"):
            name = rest.split("/")[2]
            if method == "DELETE":
                guest["snapshots"] = [s for s in guest["snapshots"] if s["name"] != name]
            return self.task()
        if rest == "/interfaces":
            return [dict(name="lo", inet="127.0.0.1/8"), dict(name="eth0", inet="10.0.0.7/24", inet6="fe80::1/64")]
        if rest == "/agent/network-get-interfaces":
            return dict(result=[dict(name="eth0", **{"ip-addresses": [{"ip-address": "10.0.0.5"}, {"ip-address": "fe80::2"}]})])  # fmt: skip
        if rest == "/agent/ping":
            if not self.agent:
                raise ValueError("Proxmox refused (500). QEMU guest agent is not running")
            return {}
        if rest == "/agent/exec":
            self.execs[7] = params
            return dict(pid=7)
        if rest == "/agent/exec-status":
            return dict(exited=1, exitcode=0)
        if rest == "" and method == "DELETE":
            del self.guests[vmid]
            return self.task()
        raise ValueError("Proxmox refused (501). " + path)


class ConnectionTests(unittest.TestCase):
    """The real HTTPS client, against a server with a certificate of its own making."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        base = Path(cls.folder.name)
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
             "-keyout", str(base / "key.pem"), "-out", str(base / "cert.pem"),
             "-subj", "/CN=pve.test", "-addext", "subjectAltName=IP:127.0.0.1"],
            check=True, capture_output=True,
        )  # fmt: skip
        cls.seen = seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self):
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length).decode()
                seen.append((self.command, self.path, self.headers.get("authorization"), body))
                target = urlsplit(self.path).path
                status, data = 200, dict(data=dict(version="8.2.4"))
                if target.endswith("/denied"):
                    status, data = 403, dict(errors=dict(vmid="Permission check failed\x1b[31m"))
                elif target.endswith("/broken"):
                    status, data = 500, dict(data=None)
                elif self.headers.get("authorization") != f"PVEAPIToken={TOKEN}={SECRET}":
                    status, data = 401, dict(data=None)
                raw = json.dumps(data).encode()
                self.send_response(status, "boom" if status == 500 else None)
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_DELETE = answer

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # A client that only looked at the certificate hung up.

        cls.server = Quiet(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(base / "cert.pem", base / "key.pem")
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"https://127.0.0.1:{cls.server.server_address[1]}"
        der = ssl.PEM_cert_to_DER_cert((base / "cert.pem").read_text())
        cls.print = proxmox.fingerprint_of(der)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    def setUp(self):
        self.seen.clear()

    def test_only_the_confirmed_certificate_is_talked_to(self):
        probe = Connection(self.url, "", "")
        self.assertFalse(probe.trusted())
        self.assertEqual(probe.presented(), self.print)
        self.assertRegex(self.print, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        self.assertEqual(self.seen, [])
        good = Connection(self.url, TOKEN, SECRET, self.print)
        self.assertEqual(good.request("GET", "/version"), dict(version="8.2.4"))
        # Another certificate, or none confirmed, and the token is never sent.
        self.seen.clear()
        other = "AA:" * 31 + "AA"
        with self.assertRaisesRegex(ValueError, "different certificate"):
            Connection(self.url, TOKEN, SECRET, other).request("GET", "/version")
        with self.assertRaisesRegex(ValueError, "certificate was not accepted"):
            Connection(self.url, TOKEN, SECRET).request("GET", "/version")
        self.assertEqual(self.seen, [])

    def test_requests_carry_the_token_and_form_fields(self):
        api = Connection(self.url, TOKEN, SECRET, self.print)
        api.request("GET", "/nodes", dict(type="vm", skipped=None))
        api.request("POST", "/x/agent/exec", {"command": ["sh", "-c"], "input-data": "a b&c"})
        get, post = self.seen
        self.assertEqual(get[:3], ("GET", "/api2/json/nodes?type=vm", f"PVEAPIToken={TOKEN}={SECRET}"))
        self.assertEqual(post[1], "/api2/json/x/agent/exec")
        self.assertEqual(parse_qs(post[3]), {"command": ["sh", "-c"], "input-data": ["a b&c"]})

    def test_a_file_is_uploaded_as_a_form(self):
        api = Connection(self.url, TOKEN, SECRET, self.print)
        api.upload("/nodes/pve/storage/local/upload", dict(content="iso"), "a.iso", b"\x00CD001")
        method, path, auth, body = self.seen[0]
        self.assertEqual((method, path, auth), ("POST", "/api2/json/nodes/pve/storage/local/upload", f"PVEAPIToken={TOKEN}={SECRET}"))
        self.assertIn('name="content"', body)
        self.assertIn('name="filename"; filename="a.iso"', body)
        self.assertIn("CD001", body)

    def test_refusals_are_told_apart_and_kept_plain(self):
        api = Connection(self.url, TOKEN, SECRET, self.print)
        with self.assertRaises(Refused) as denied:
            api.request("GET", "/denied")
        self.assertIn("Permission check failed", str(denied.exception))
        self.assertNotIn("\x1b", str(denied.exception))
        with self.assertRaisesRegex(ValueError, r"Proxmox refused \(500\)"):
            api.request("GET", "/broken")
        with self.assertRaisesRegex(ValueError, "did not accept the API token"):
            Connection(self.url, TOKEN, "wrong-secret-0000", self.print).request("GET", "/version")

    def test_only_an_https_host_address_is_accepted(self):
        self.assertEqual(proxmox.address("https://pve.lan"), ("pve.lan", 8006))
        self.assertEqual(proxmox.address("https://10.0.0.2:8443/"), ("10.0.0.2", 8443))
        for bad in ("http://pve.lan:8006", "https://pve.lan/api2", "https://u:p@pve.lan", "pve.lan", "https://pve.lan?x=1", None):
            with self.assertRaises(ValueError):
                proxmox.address(bad)


class GuestTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.stand = stand = Stand()

        class Fake:
            def __init__(self, url, token, secret, fingerprint=""):
                self.args = (url, token, secret, fingerprint)

            def trusted(self):
                return False

            def presented(self):
                return "AB:" * 31 + "AB"

            def request(self, *args, **kwargs):
                return stand.request(*args, **kwargs)

        self.fake = Fake
        self.pve = Proxmox(self.folder, connect=Fake)
        self.settings = dict(
            name="lab", url="https://pve.lan:8006", token=TOKEN, secret=SECRET,
            fingerprint="AB:" * 31 + "AB", storage="local-lvm", backup="backups", pool="agents",
        )  # fmt: skip
        self.pve.configure(self.settings)
        self.registered = []

    def register(self, api, item, path, body):
        self.registered.append((item["id"], path))
        return dict(machine=item["name"], registered=True)

    def do(self, allowed, **body):
        return self.pve.perform(body, allowed, self.register)

    def test_the_connection_is_stored_privately_and_never_shown(self):
        saved = self.folder / "proxmox.json"
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(SECRET, json.dumps(self.pve.public()))
        self.assertEqual(self.pve.probe(dict(url="https://pve.lan"))["fingerprint"], "AB:" * 31 + "AB")
        # The stored secret is kept when the form leaves it empty, for the same host only.
        self.pve.configure(dict(self.settings, secret="", limits=dict(guests=2, cores=4, memory=2048, disk=20)))
        self.assertEqual(Proxmox(self.folder, connect=self.fake).hosts["lab"]["secret"], SECRET)
        with self.assertRaisesRegex(ValueError, "secret"):
            self.pve.configure(dict(self.settings, secret="", url="https://other.lan:8006"))
        for bad in (
            dict(token="root"),
            dict(name="Bad Name"),
            dict(url="http://pve.lan:8006"),
            dict(fingerprint="nonsense"),
            dict(storage="bad name"),
            dict(limits=dict(guests=1, cores=0, memory=512, disk=1)),
            dict(limits=dict(guests=1, cores=1, memory=512, disk="8")),
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.pve.configure(dict(self.settings, **bad))
        self.pve.grant(dict(host="lab", desktop="d1", permissions=["view"]), {"d1": {}})
        with self.assertRaises(ValueError):
            self.pve.configure(dict(op="disconnect", name="other"))
        self.assertEqual(self.pve.configure(dict(op="disconnect", name="lab"))["hosts"], [])
        self.assertEqual(self.pve.grants("d1"), {})
        with self.assertRaises(Refused):
            self.do(list(PERMISSIONS), op="list")

    def test_several_hosts_each_with_their_own_grants(self):
        self.pve.configure(dict(self.settings, name="office", url="https://office.lan:8006"))
        self.assertEqual([h["name"] for h in self.pve.public()["hosts"]], ["lab", "office"])
        desktops = {"d1": {}}
        self.pve.grant(dict(host="lab", desktop="d1", permissions=["view"]), desktops)
        self.pve.grant(dict(host="office", desktop="d1", permissions=["view", "power"]), desktops)
        held = self.pve.grants("d1")
        self.assertEqual(held, dict(lab=["view"], office=["view", "power"]))
        seen = self.pve.perform(dict(op="hosts"), held)["hosts"]
        self.assertEqual([(h["name"], h["permissions"]) for h in seen], [("lab", ["view"]), ("office", ["view", "power"])])
        # With several to choose from the host has to be named.
        with self.assertRaisesRegex(ValueError, "--host: lab, office"):
            self.pve.perform(dict(op="list"), held)
        self.assertEqual(len(self.pve.perform(dict(op="list", host="lab"), held)["guests"]), 3)
        # What was ticked for one host does not carry to another.
        self.pve.perform(dict(op="stop", id=100, host="office"), dict(held, office=["power", "existing"]))
        with self.assertRaisesRegex(Refused, "“power”"):
            self.pve.perform(dict(op="stop", id=100, host="lab"), held)
        with self.assertRaisesRegex(ValueError, "--host"):
            self.pve.perform(dict(op="list", host="elsewhere"), held)
        # A desktop with one host needs no name, and sees no other.
        self.assertEqual(len(self.pve.perform(dict(op="list"), dict(lab=["view"]))["guests"]), 3)
        with self.assertRaisesRegex(ValueError, "--host"):
            self.pve.perform(dict(op="list", host="office"), dict(lab=["view"]))
        # A file from before several hosts existed becomes one host.
        old = dict(self.pve.hosts["lab"])
        (self.folder / "proxmox.json").write_text(__import__("json").dumps(old))
        again = Proxmox(self.folder, connect=self.fake)
        self.assertEqual(again.grants("d1"), dict(proxmox=["view"]))

    def test_a_desktop_holds_exactly_what_it_was_given(self):
        desktops = {"d1": {}, "d2": {}}
        on = dict(host="lab", desktop="d1")
        self.assertTrue(self.pve.raises(dict(on, permissions=["view"])))
        self.pve.grant(dict(on, permissions=["power", "view"]), desktops)
        self.assertEqual(self.pve.grants("d1"), dict(lab=["view", "power"]))
        self.assertEqual(self.pve.grants("d2"), {})
        self.assertFalse(self.pve.raises(dict(on, permissions=["view"])))
        self.assertTrue(self.pve.raises(dict(on, permissions=["view", "delete"])))
        for bad in (
            dict(on, desktop="gone", permissions=["view"]),
            dict(on, permissions=["root"]),
            dict(on, permissions="view"),
            dict(on, host="elsewhere", permissions=["view"]),
            dict(desktop="d1", permissions=["view"]),
        ):
            with self.assertRaises(ValueError):
                self.pve.grant(bad, desktops)
        self.pve.grant(dict(on, permissions=[]), desktops)
        self.assertEqual(self.pve.grants("d1"), {})
        # A deleted desktop's home can come back; what it was given does not.
        self.pve.grant(dict(on, permissions=["power", "view"]), desktops)
        self.pve.grant(dict(on, desktop="d2", permissions=["view"]), desktops)
        self.pve.forget("d1")
        again = Proxmox(self.folder, connect=self.fake)
        self.assertEqual((again.grants("d1"), again.grants("d2")), ({}, dict(lab=["view"])))
        # Each action names the one permission it needs.
        with self.assertRaisesRegex(Refused, "“power”"):
            self.do(["view"], op="start", id=100)
        with self.assertRaisesRegex(Refused, "“view”"):
            self.do(["power"], op="list")
        with self.assertRaises(ValueError):
            self.do(list(PERMISSIONS), op="shell", id=100)

    def test_status_and_lists(self):
        status = self.do(["view"], op="status")
        self.assertEqual(status["version"], "8.2.4")
        self.assertEqual((status["nodes"][0]["cpu"], status["nodes"][0]["memory"]), (25, 65536))
        self.assertEqual(status["storage"][0]["size"], 400.0)
        self.assertNotIn("note", status)
        # A token without permissions gets empty lists from Proxmox, not a refusal.
        self.stand.blind = True
        real = self.stand.request
        self.stand.request = lambda m, p, q=None, timeout=30: (
            [] if p == "/cluster/resources" else real(m, p, q, timeout)
        )
        self.assertIn("no permissions in Proxmox", self.do(["view"], op="status")["note"])
        self.stand.blind, self.stand.request = False, real
        guests = {g["id"]: g for g in self.do(["view"], op="list")["guests"]}
        self.assertEqual((guests[100]["kind"], guests[100]["managed"]), ("vm", False))
        self.assertTrue(guests[9001]["template"])
        found = self.do(["view"], op="templates")
        self.assertEqual({g["id"] for g in found["templates"]}, {9000, 9001})
        self.assertEqual(found["container_images"][0]["image"].split(":")[0], "local")

    def test_creating_a_virtual_machine_from_a_template(self):
        everything = [p for p in PERMISSIONS if p != "existing"]
        made = self.do(
            everything, op="create", kind="vm", name="build-1", template=9000,
            cores=4, memory=4096, disk=40, ssh_key=KEY, user="dev",
        )  # fmt: skip
        self.assertEqual((made["id"], made["name"], made["status"], made["managed"]), (101, "build-1", "running", True))
        guest = self.stand.guests[101]
        self.assertEqual(guest["tags"], "allmachine")
        self.assertEqual(guest["pool"], "agents")
        self.assertEqual(guest["config"]["ciuser"], "dev")
        self.assertEqual(unquote(guest["config"]["sshkeys"]), KEY)
        self.assertIn("size=40G", guest["config"]["scsi0"])
        clone = next(c for c in self.stand.calls if c[1].endswith("/9000/clone"))
        self.assertEqual((clone[2]["full"], clone[2]["storage"], clone[2]["name"]), (1, "local-lvm", "build-1"))
        self.assertEqual(self.registered, [])
        # Registering is asked for, never implied.
        self.do(everything, op="create", kind="vm", name="build-2", template=9000, cores=1, memory=512, register=True, start=False)
        self.assertEqual(self.registered, [(102, "/nodes/pve1/qemu/102")])
        self.assertEqual(self.stand.guests[102]["status"], "stopped")
        with self.assertRaisesRegex(Refused, "register"):
            self.do(["view", "create"], op="create", kind="vm", name="build-3", template=9000, cores=1, memory=512, register=True)
        self.assertNotIn(103, self.stand.guests)

    def test_creating_is_held_to_names_templates_and_limits(self):
        base = dict(op="create", kind="vm", name="ok-1", template=9000, cores=2, memory=1024)
        for change, text in (
            (dict(name="Bad_Name"), "host name"),
            (dict(name="web"), "already exists"),
            (dict(cores=9), "cores"),
            (dict(memory=20000), "memory"),
            (dict(disk=201), "disk"),
            (dict(cores=None), "cores and memory"),
            (dict(template=9001), "not a virtual machine template"),
            (dict(template=100), "not a virtual machine template"),
            (dict(template="local:iso/evil.iso"), "template"),
            (dict(kind="pod"), "virtual machine"),
            (dict(ssh_key="ssh-ed25519 AAAA\nssh-rsa BBBB"), "public SSH key"),
            (dict(user="Root User"), "user name"),
        ):
            with self.assertRaisesRegex(ValueError, text, msg=change):
                self.do(["create"], **dict(base, **change))
        self.assertEqual(set(self.stand.guests), {100, 9000, 9001})
        self.pve.configure(dict(self.settings, limits=dict(guests=1, cores=8, memory=16384, disk=200)))
        self.do(["create"], **base)
        with self.assertRaisesRegex(Refused, "limit of 1"):
            self.do(["create"], **dict(base, name="ok-2"))

    def test_containers_from_a_template_and_from_an_image(self):
        made = self.do(["create"], op="create", kind="ct", name="ct-1", template=9001, cores=1, memory=512, disk=8)
        self.assertEqual((made["kind"], made["managed"]), ("ct", True))
        self.assertIn("size=8G", self.stand.guests[made["id"]]["config"]["rootfs"])
        image = "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
        with self.assertRaisesRegex(ValueError, "Name the node"):
            self.do(["create"], op="create", kind="ct", name="ct-2", template=image, node="elsewhere", cores=1, memory=512)
        # With one node there is nothing to choose.
        made = self.do(["create"], op="create", kind="ct", name="ct-2", template=image, cores=2, memory=1024, disk=12, ssh_key=KEY)
        config = self.stand.guests[made["id"]]["config"]
        self.assertEqual((config["rootfs"], config["unprivileged"], config["tags"]), ("local-lvm:12", 1, "allmachine"))
        self.assertEqual(config["net0"], "name=eth0,bridge=vmbr0,ip=dhcp")
        self.assertEqual(config["ssh-public-keys"], KEY)
        info = self.do(["view"], op="info", id=made["id"])
        self.assertEqual(info["addresses"], ["10.0.0.7"])

    def test_a_new_virtual_machine_from_an_iso(self):
        found = self.do(["view"], op="templates")
        iso = found["isos"][0]["image"]
        self.assertEqual((iso.split(":")[1][:4], found["isos"][0]["size"]), ("iso/", 1.5))
        base = dict(op="create", kind="vm", name="fresh-1", iso=iso, cores=2, memory=2048, disk=32)
        for change, text in (
            (dict(disk=None), "size of the new disk"),
            (dict(template=9000), "without a template"),
            (dict(kind="ct"), "without a template"),
            (dict(iso="local:iso/../../etc/passwd"), "storage:iso/file"),
            (dict(iso="local:vztmpl/x.tar.zst"), "storage:iso/file"),
            (dict(disk=500), "disk"),
        ):
            with self.assertRaisesRegex(ValueError, text, msg=change):
                self.do(["create"], **dict(base, **change))
        made = self.do(["create"], **dict(base, start=False))
        config = self.stand.guests[made["id"]]["config"]
        self.assertEqual((made["managed"], made["status"]), (True, "stopped"))
        self.assertEqual(config["scsi0"], "local-lvm:32")
        self.assertEqual(config["ide2"], iso + ",media=cdrom")
        self.assertEqual((config["net0"], config["boot"]), ("virtio,bridge=vmbr0", "order=scsi0;ide2"))
        self.assertEqual((config["ostype"], config["tags"], config["pool"]), ("l26", "allmachine", "agents"))
        self.assertNotIn("bios", config)
        # An unknown system type falls back to Linux, never onto the host as given.
        other = self.do(["create"], **dict(base, name="fresh-2", ostype="; rm -rf /"))
        self.assertEqual(self.stand.guests[other["id"]]["config"]["ostype"], "l26")
        # Windows 11: UEFI, a TPM, and hardware its installer knows without drivers.
        win = self.do(["create"], **dict(base, name="win-1", ostype="win11", disk=64, start=False))
        config = self.stand.guests[win["id"]]["config"]
        self.assertEqual((config["bios"], config["machine"]), ("ovmf", "q35"))
        self.assertEqual(config["efidisk0"], "local-lvm:1,efitype=4m,pre-enrolled-keys=1")
        self.assertEqual(config["tpmstate0"], "local-lvm:1,version=v2.0")
        self.assertEqual((config["sata0"], config["net0"]), ("local-lvm:64", "e1000,bridge=vmbr0"))
        self.assertEqual(config["boot"], "order=sata0;ide2")
        self.assertNotIn("scsi0", config)
        # With the driver ISO as a second CD drive, disk and network are VirtIO.
        drivers = "local:iso/virtio-win-0.1.266.iso"
        fast = self.do(["create"], **dict(base, name="win-2", ostype="win10", drivers=drivers, start=False))
        config = self.stand.guests[fast["id"]]["config"]
        self.assertEqual((config["ide0"], config["scsi0"]), (drivers + ",media=cdrom", "local-lvm:32"))
        self.assertEqual((config["net0"], config["boot"]), ("virtio,bridge=vmbr0", "order=scsi0;ide2"))
        self.assertNotIn("tpmstate0", config)
        with self.assertRaisesRegex(ValueError, "driver ISO"):
            self.do(["create"], **dict(base, name="win-3", drivers="local:vztmpl/x"))
        # An ISO with an answer file becomes a further CD drive.
        answers = "local:iso/allmachine-unattend-win-4.iso"
        own = self.do(["create"], **dict(base, name="win-4", ostype="win11", drivers=drivers, unattend=answers, start=False))
        config = self.stand.guests[own["id"]]["config"]
        self.assertEqual(config["sata1"], answers + ",media=cdrom")
        self.assertEqual((config["ide0"], config["ide2"]), (drivers + ",media=cdrom", iso + ",media=cdrom"))
        with self.assertRaisesRegex(ValueError, "answer file"):
            self.do(["create"], **dict(base, name="win-5", unattend="../x.iso"))

    def test_a_small_iso_can_be_uploaded_with_full_control(self):
        import base64

        sent = []

        def upload(path, fields, filename, data, timeout=120):
            sent.append((path, fields, filename, len(data)))
            return self.stand.task()

        self.fake.upload = staticmethod(upload)
        image = bytearray(40000)
        image[32769:32774] = b"CD001"
        ask = dict(op="upload", storage="local", name="answers.iso", data=base64.b64encode(image).decode())
        with self.assertRaisesRegex(Refused, "“api”"):
            self.do([p for p in PERMISSIONS if p != "api"], **ask)
        self.assertEqual(self.do(["api"], **ask), dict(image="local:iso/answers.iso", size=40000))
        self.assertEqual(sent, [("/nodes/pve1/storage/local/upload", dict(content="iso"), "answers.iso", 40000)])
        for bad in (
            dict(name="answers.exe"),
            dict(name="../answers.iso"),
            dict(storage="bad storage"),
            dict(data="not base64!"),
            dict(data=base64.b64encode(b"x" * 40000).decode()),
            dict(data=base64.b64encode(bytes(image) * 60).decode()),
        ):
            with self.assertRaises(ValueError, msg=str(bad)[:40]):
                self.do(["api"], **dict(ask, **bad))
        self.assertEqual(len(sent), 1)

    def test_full_control_is_its_own_permission_and_never_reaches_access(self):
        everything_else = [p for p in PERMISSIONS if p != "api"]
        ask = dict(op="api", method="GET", path="/nodes/pve1/qemu/100/config")
        with self.assertRaisesRegex(Refused, "“api”"):
            self.do(everything_else, **ask)
        self.stand.guests[100]["config"] = dict(cores=2)
        self.assertEqual(self.do(["api"], **ask), dict(data=dict(cores=2)))
        # It is not held to guests created here: that is what full control means.
        self.do(["api"], op="api", method="PUT", path="/nodes/pve1/qemu/100/config", params=dict(cores=4, tags="x"))
        self.assertEqual(self.stand.guests[100]["config"]["cores"], 4)
        done = self.do(["api"], op="api", method="POST", path="/nodes/pve1/qemu/100/status/stop", wait=True)
        self.assertTrue(done["data"].startswith("UPID:"))
        self.assertTrue(any("/tasks/" in c[1] for c in self.stand.calls))
        for bad in (
            dict(path="/access/users"),
            dict(path="/access/token/root@pam/new"),
            dict(path="/nodes/../access/acl"),
            dict(path="/nodes/%2e%2e/access/users"),
            dict(path="/nodes/.%2E/access/users"),
            dict(path="/nodes/%252e%252e/access/users"),
            dict(path="/nodes/x%2F%2e%2e%2F%2e%2e%2Faccess%2Fusers"),
            dict(path="nodes/pve1"),
            dict(path="/nodes/pve1?x=/access"),
            dict(path="/nodes/pve1/qemu/100/config#"),
            dict(method="PATCH"),
            dict(params="cores=4"),
            dict(params={"bad key": 1}),
            dict(params={"x": {"nested": 1}}),
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.do(["api"], **dict(ask, **bad))

    def test_existing_guests_are_out_of_reach_without_their_own_permission(self):
        allowed = [p for p in PERMISSIONS if p != "existing"]
        for body in (
            dict(op="stop", id=100),
            dict(op="delete", id=100, confirm="web"),
            dict(op="snapshot", id=100, name="before"),
            dict(op="resize", id=100, cores=2),
            dict(op="info", id=100),
            dict(op="register", id=100),
        ):
            with self.assertRaisesRegex(Refused, "not created by Allmachine", msg=body):
                self.do(allowed, **body)
        self.assertEqual(self.stand.guests[100]["status"], "running")
        self.assertEqual(self.do([*allowed, "existing"], op="info", id=100)["addresses"], ["10.0.0.5"])
        self.do(["power", "existing"], op="shutdown", id=100)
        self.assertEqual(self.stand.guests[100]["status"], "stopped")
        with self.assertRaisesRegex(ValueError, "template"):
            self.do(list(PERMISSIONS), op="start", id=9000)
        with self.assertRaises(ValueError):
            self.do(list(PERMISSIONS), op="start", id="100; rm -rf /")
        with self.assertRaisesRegex(ValueError, "no guest 555"):
            self.do(list(PERMISSIONS), op="start", id=555)

    def test_power_snapshots_backups_and_deleting(self):
        allowed = [p for p in PERMISSIONS if p != "existing"]
        vmid = self.do(allowed, op="create", kind="vm", name="work-1", template=9000, cores=1, memory=512)["id"]
        self.do(allowed, op="stop", id=vmid)
        self.assertEqual(self.stand.guests[vmid]["status"], "stopped")
        self.do(allowed, op="start", id=vmid)
        self.do(allowed, op="resize", id=vmid, cores=2, disk=3)
        config = self.stand.guests[vmid]["config"]
        # A smaller size is never applied: disks only grow.
        self.assertEqual((config["cores"], "size=4G" in config["scsi0"]), (2, True))
        self.do(allowed, op="snapshot", id=vmid, name="before-upgrade", description="clean")
        self.assertEqual(self.do(allowed, op="snapshots", id=vmid)["snapshots"][0]["name"], "before-upgrade")
        self.do(allowed, op="rollback", id=vmid, name="before-upgrade")
        with self.assertRaises(ValueError):
            self.do(allowed, op="snapshot", id=vmid, name="../etc")
        self.do(allowed, op="unsnapshot", id=vmid, name="before-upgrade")
        self.assertEqual(self.do(allowed, op="snapshots", id=vmid)["snapshots"], [])
        self.assertEqual(self.do(allowed, op="backup", id=vmid)["storage"], "backups")
        self.assertEqual(len(self.do(allowed, op="backups", id=vmid)["backups"]), 1)
        with self.assertRaisesRegex(ValueError, "send its name"):
            self.do(allowed, op="delete", id=vmid)
        with self.assertRaisesRegex(ValueError, "send its name"):
            self.do(allowed, op="delete", id=vmid, confirm="work-2")
        self.assertIn(vmid, self.stand.guests)
        self.do(allowed, op="delete", id=vmid, confirm="work-1")
        self.assertNotIn(vmid, self.stand.guests)
        stopped = [c for c in self.stand.calls if c[1].endswith(f"/{vmid}/status/stop")]
        self.assertEqual(len(stopped), 2)
        self.pve.configure(dict(self.settings, backup=""))
        other = self.do(allowed, op="create", kind="vm", name="work-3", template=9000, cores=1, memory=512)["id"]
        with self.assertRaisesRegex(Refused, "backup storage"):
            self.do(allowed, op="backup", id=other)


if __name__ == "__main__":
    unittest.main()
