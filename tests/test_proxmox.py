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
        if path.startswith("/nodes/pve1/storage/"):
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
            url="https://pve.lan:8006", token=TOKEN, secret=SECRET,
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
        self.assertEqual(Proxmox(self.folder, connect=self.fake).config["secret"], SECRET)
        with self.assertRaisesRegex(ValueError, "secret"):
            self.pve.configure(dict(self.settings, secret="", url="https://other.lan:8006"))
        for bad in (
            dict(token="root"),
            dict(url="http://pve.lan:8006"),
            dict(fingerprint="nonsense"),
            dict(storage="bad name"),
            dict(limits=dict(guests=1, cores=0, memory=512, disk=1)),
            dict(limits=dict(guests=1, cores=1, memory=512, disk="8")),
        ):
            with self.assertRaises(ValueError, msg=bad):
                self.pve.configure(dict(self.settings, **bad))
        self.pve.grant(dict(desktop="d1", permissions=["view"]), {"d1": {}})
        self.assertEqual(self.pve.configure(dict(op="disconnect"))["connected"], False)
        self.assertEqual(self.pve.grants("d1"), [])
        with self.assertRaises(Refused):
            self.do(list(PERMISSIONS), op="list")

    def test_a_desktop_holds_exactly_what_it_was_given(self):
        desktops = {"d1": {}, "d2": {}}
        self.assertTrue(self.pve.raises(dict(desktop="d1", permissions=["view"])))
        self.pve.grant(dict(desktop="d1", permissions=["power", "view"]), desktops)
        self.assertEqual(self.pve.grants("d1"), ["view", "power"])
        self.assertEqual(self.pve.grants("d2"), [])
        self.assertFalse(self.pve.raises(dict(desktop="d1", permissions=["view"])))
        self.assertTrue(self.pve.raises(dict(desktop="d1", permissions=["view", "delete"])))
        for bad in (dict(desktop="gone", permissions=["view"]), dict(desktop="d1", permissions=["root"]), dict(desktop="d1", permissions="view")):
            with self.assertRaises(ValueError):
                self.pve.grant(bad, desktops)
        self.pve.grant(dict(desktop="d1", permissions=[]), desktops)
        self.assertEqual(self.pve.grants("d1"), [])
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
        with self.assertRaisesRegex(ValueError, "node"):
            self.do(["create"], op="create", kind="ct", name="ct-2", template=image, cores=1, memory=512)
        made = self.do(["create"], op="create", kind="ct", name="ct-2", template=image, node="pve1", cores=2, memory=1024, disk=12, ssh_key=KEY)
        config = self.stand.guests[made["id"]]["config"]
        self.assertEqual((config["rootfs"], config["unprivileged"], config["tags"]), ("local-lvm:12", 1, "allmachine"))
        self.assertEqual(config["net0"], "name=eth0,bridge=vmbr0,ip=dhcp")
        self.assertEqual(config["ssh-public-keys"], KEY)
        info = self.do(["view"], op="info", id=made["id"])
        self.assertEqual(info["addresses"], ["10.0.0.7"])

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
