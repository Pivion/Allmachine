"""The single-container layout: one container and a data folder describe the rest."""

import json
import os
import unittest
from unittest.mock import patch

from deploy.container import entry, single

SOCKET = dict(
    Type="bind", Source="/var/run/docker.sock", Destination="/var/run/docker.sock", RW=True
)


def manager(env=(), mounts=(), host=None, config="/srv/allmachine/data"):
    return {
        "Name": "/allmachine",
        "Config": {"Env": list(env), "Labels": {}},
        "Mounts": [
            dict(Type="bind", Source=config, Destination="/config", RW=True),
            SOCKET,
            *mounts,
        ],
        "HostConfig": host or {},
    }


class Layout(unittest.TestCase):
    def build(self, *env, **more):
        return single.dashboard("allmachine", "sha256:image", manager(env, **more), "allmachine")

    def test_bare_container_gives_a_local_dashboard(self):
        name, payload, network = self.build()
        self.assertEqual((name, network), ("allmachine-dashboard", ""))
        host = payload["HostConfig"]
        self.assertEqual(
            host["PortBindings"], {"8790/tcp": [dict(HostIp="127.0.0.1", HostPort="8790")]}
        )
        self.assertEqual(
            {m["Target"]: (m["Source"], m["ReadOnly"]) for m in host["Mounts"]},
            {
                "/var/lib/allmachine": ("/srv/allmachine/data/data", False),
                "/storage/local": ("/srv/allmachine/data/projects", False),
                "/opt/allmachine/workspace": ("/srv/allmachine/data/workspace", False),
                "/run/allmachine-control": ("/srv/allmachine/data/run/control", True),
                "/run/allmachine-desktops": ("/srv/allmachine/data/run/desktops", True),
            },
        )
        # The dashboard never receives the Docker socket or extra privileges.
        self.assertNotIn("docker.sock", json.dumps(payload))
        self.assertEqual((host["CapAdd"], host["Devices"]), ([], []))
        self.assertEqual(host["SecurityOpt"], ["no-new-privileges:true"])
        self.assertIn("PUBLIC_URL=http://127.0.0.1:8790", payload["Env"])
        self.assertIn("ALLMACHINE_ROLE=dashboard", payload["Env"])
        self.assertEqual(payload["Labels"][single.ROLE], "dashboard")

    def test_settings_shape_ports_storage_and_devices(self):
        name, payload, network = self.build(
            "PUBLIC_URL=https://work.example.com",
            "LAN_IP=192.168.1.20",
            "PGID=3000",
            "HTTP_PORT=9000",
            "HTTPS_PORT=9443",
            "DESKTOP_PORT=9444",
            "DESKTOP_URL=https://work.example.com:8443",
            "APP_URL=https://app-*.example.com",
            "GPU_DEVICES=/dev/dri/renderD128",
            "PROXY_NETWORK=proxy_default",
            "TZ=Europe/Vilnius",
            mounts=[
                dict(Type="bind", Source="/mnt/nas", Destination="/storage/nas", RW=True),
                dict(Type="bind", Source="/etc", Destination="/somewhere/else", RW=True),
            ],
        )
        host = payload["HostConfig"]
        self.assertEqual(network, "proxy_default")
        self.assertEqual(
            host["PortBindings"],
            {
                "8790/tcp": [
                    dict(HostIp="127.0.0.1", HostPort="9000"),
                    dict(HostIp="192.168.1.20", HostPort="9000"),
                ],
                "8791/tcp": [dict(HostIp="192.168.1.20", HostPort="9443")],
                "8792/tcp": [dict(HostIp="192.168.1.20", HostPort="9444")],
            },
        )
        targets = {m["Target"]: m["Source"] for m in host["Mounts"]}
        self.assertEqual(targets["/storage/nas"], "/mnt/nas")
        self.assertNotIn("/somewhere/else", targets)
        self.assertEqual([d["PathOnHost"] for d in host["Devices"]], ["/dev/dri/renderD128"])
        for item in (
            "PROJECT_GID=3000",
            "LAN_HTTPS_PORT=9443",
            "DESKTOP_HTTPS_PORT=9444",
            "LAN_HTTP_PORT=9000",
            "DESKTOP_URL=https://work.example.com:8443",
            "APP_URL=https://app-*.example.com",
            "TZ=Europe/Vilnius",
        ):
            self.assertIn(item, payload["Env"])

    def test_dev_account_reaches_the_dashboard_only_when_set(self):
        _, payload, _ = self.build()
        self.assertFalse([e for e in payload["Env"] if e.startswith("DEV_ACCOUNT")])
        _, payload, _ = self.build("DEV_ACCOUNT=dev:a-long-test-password")
        self.assertIn("DEV_ACCOUNT=dev:a-long-test-password", payload["Env"])
        for bad in ("dev", "dev:short", ":a-long-test-password", "a b:a-long-test-password"):
            with self.assertRaisesRegex(ValueError, "development builds only"):
                self.build("DEV_ACCOUNT=" + bad)

    def test_machine_folders_is_the_only_switch_that_adds_privileges(self):
        _, payload, _ = self.build("MACHINE_FOLDERS=1")
        host = payload["HostConfig"]
        self.assertEqual(host["CapAdd"], ["SYS_ADMIN"])
        self.assertIn("apparmor=unconfined", host["SecurityOpt"])
        self.assertEqual([d["PathOnHost"] for d in host["Devices"]], ["/dev/fuse"])
        shared = [m for m in host["Mounts"] if m.get("BindOptions")]
        self.assertEqual(shared[0]["Source"], "/srv/allmachine/data/machine-folders")
        self.assertEqual(shared[0]["BindOptions"], dict(Propagation="rshared"))

    def test_changed_settings_change_the_mark_and_nothing_else_does(self):
        first = self.build()[1]["Labels"][single.SPEC]
        self.assertEqual(first, self.build()[1]["Labels"][single.SPEC])
        self.assertNotEqual(first, self.build("HTTP_PORT=9000")[1]["Labels"][single.SPEC])

    def test_each_desktop_can_have_its_own_address(self):
        _, payload, _ = self.build("DESKTOP_URL=https://desk-*.example.com/")
        self.assertIn("DESKTOP_URL=https://desk-*.example.com", payload["Env"])

    def test_bad_settings_are_refused(self):
        for env in (
            "LAN_IP=192.168.1.999",
            "LAN_IP=host; id",
            "BIND_ADDRESS=everywhere",
            "HTTP_PORT=0",
            "HTTPS_PORT=70000",
            "DESKTOP_PORT=8791",
            "DESKTOP_URL=http://work.example.com:8443",
            "DESKTOP_URL=https://work.example.com/path",
            "DESKTOP_URL=http://desk-*.example.com",
            "DESKTOP_URL=https://desk.*.example.com",
            "DESKTOP_URL=https://*-*.example.com",
            "APP_URL=http://app-*.example.com",
            "APP_URL=https://apps.example.com",
            "HTTP_PORT=80 --privileged",
            "PGID=0",
            "PGID=abc",
            "GPU_DEVICES=/dev/sda",
            "GPU_DEVICES=/dev/dri/renderD128 /etc",
            "PROXY_NETWORK=a b",
            "TZ=../../etc",
            "PUBLIC_URL=ftp://x",
            "PUBLIC_URL=https://x/path",
        ):
            with self.assertRaises(ValueError, msg=env):
                self.build(env)
        for config in ("relative/path", "/srv/../etc", "/srv/a b"):
            with self.assertRaises(ValueError, msg=config):
                self.build(config=config)
        volume = manager()
        volume["Mounts"][0] = dict(Type="volume", Name="data", Destination="/config", RW=True)
        with self.assertRaises(ValueError):
            single.dashboard("allmachine", "sha256:image", volume, "allmachine")

    def test_missing_hardening_is_reported(self):
        self.assertEqual(len(single.missing_hardening(manager())), 4)
        hardened = dict(
            NetworkMode="none",
            ReadonlyRootfs=True,
            CapDrop=["ALL"],
            SecurityOpt=["no-new-privileges:true"],
        )
        self.assertEqual(single.missing_hardening(manager(host=hardened)), [])
        self.assertEqual(
            single.missing_hardening(manager(host=dict(hardened, NetworkMode="bridge"))),
            [single.EXPECTED[0]],
        )

    def test_layout_is_recognised_by_the_config_folder(self):
        self.assertTrue(single.is_single(manager()))
        self.assertFalse(single.is_single({"Mounts": [SOCKET]}))


class Shares(unittest.TestCase):
    def test_only_a_server_and_an_export_reach_docker(self):
        name, payload = single.share("allmachine", "media", "nas.lan", "/tank/projects")
        self.assertEqual(name, "allmachine_nfs-media")
        self.assertEqual(
            payload["DriverOpts"],
            dict(type="nfs", o="addr=nas.lan,nfsvers=4,rw,hard,nosuid,nodev", device=":/tank/projects"),
        )
        # The trial mount is read-only and gives up after a few seconds.
        probe, trial = single.probe("allmachine", "media", "nas.lan", "/tank/projects")
        self.assertEqual(probe, "allmachine_nfsprobe-media")
        self.assertIn("ro,soft,timeo=50,retrans=1", trial["DriverOpts"]["o"])
        self.assertNotIn(single.NFS, trial["Labels"])
        self.assertEqual(payload["Labels"][single.NFS], "media")
        for key, server, export in (
            ("Media", "nas.lan", "/tank"),
            ("a b", "nas.lan", "/tank"),
            ("media", "nas.lan,nolock", "/tank"),
            ("media", "nas.lan rw", "/tank"),
            ("media", "-o", "/tank"),
            ("media", "", "/tank"),
            ("media", "nas.lan", "tank"),
            ("media", "nas.lan", "/tank/../etc"),
            ("media", "nas.lan", "/tank,exec"),
            ("media", "nas.lan", "/tank projects"),
            ("media", None, "/tank"),
            (None, "nas.lan", "/tank"),
        ):
            with self.assertRaises(ValueError, msg=(key, server, export)):
                single.share("allmachine", key, server, export)

    def test_attached_shares_are_mounted_in_the_dashboard(self):
        plain = single.dashboard("allmachine", "sha256:image", manager(), "allmachine")[1]
        _, payload, _ = single.dashboard(
            "allmachine", "sha256:image", manager(), "allmachine", [("media", "allmachine_nfs-media")]
        )
        mounts = {m["Target"]: m for m in payload["HostConfig"]["Mounts"]}
        self.assertEqual(mounts["/storage/extra/nas/media"]["Source"], "allmachine_nfs-media")
        self.assertEqual(mounts["/storage/extra/nas/media"]["Type"], "volume")
        # Attaching or detaching a share replaces the dashboard.
        self.assertNotEqual(plain["Labels"][single.SPEC], payload["Labels"][single.SPEC])


class Attaching(unittest.TestCase):
    """The manager's side, with Docker replaced by a small stand-in."""

    def setUp(self):
        import tempfile
        import threading
        from pathlib import Path

        from deploy.container import manager as module

        self.module = module
        self.volumes = {}
        self.containers = {}
        self.broken = set()
        self.probes = []
        self.calls = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        def engine(method, path, body=None, *, missing=False):
            self.calls.append((method, path.split("?")[0]))
            if path.startswith("/containers/") and path.endswith("/json") and method == "GET":
                return manager()
            if path.startswith("/volumes?"):
                return dict(Volumes=list(self.volumes.values()))
            if path == "/volumes/create":
                self.volumes[body["Name"]] = dict(Name=body["Name"], Labels=body["Labels"])
                return {}
            if method == "DELETE" and path.startswith("/volumes/"):
                if path.split("/")[-1] not in self.volumes and missing:
                    return None
                del self.volumes[path.split("/")[-1]]
                return {}
            if path.startswith("/containers/json"):
                return list(self.containers.values())
            if path.startswith("/containers/create"):
                key = "c%d" % (len(self.calls))
                self.containers[key] = dict(
                    Id=key,
                    Name=path.split("name=")[-1],
                    State="created",
                    ImageID="sha256:image",
                    Labels=body["Labels"],
                    # The list API names a volume mount by its volume.
                    Mounts=[
                        dict(m, Name=m["Source"]) for m in body["HostConfig"]["Mounts"]
                    ],
                )
                return dict(Id=key)
            if method == "POST" and path.endswith("/start"):
                item = self.containers[path.split("/")[2]]
                used = {m["Source"].split("-", 1)[-1] for m in item["Mounts"]}
                if used & self.broken:
                    raise RuntimeError("Docker returned 500.")
                if item["Labels"].get(single.ROLE) == "probe":
                    self.probes.append(item["Mounts"][0]["Source"])
                item["State"] = "running"
                return {}
            if method == "POST" and "/stop" in path:
                self.containers[path.split("/")[2]]["State"] = "exited"
                return {}
            if method == "DELETE" and path.startswith("/containers/"):
                wanted = path.split("/")[2].split("?")[0]
                found = [
                    k for k, c in self.containers.items() if wanted in (k, c["Name"])
                ]
                if not found and missing:
                    return None
                del self.containers[found[0]]
                return {}
            raise AssertionError((method, path))

        config = Path(tmp.name)
        for patcher in (
            patch.object(module, "engine", engine),
            patch.object(module, "CONFIG", config),
            patch.object(module.os, "chown"),
            patch.dict(os.environ, dict(ALLOW_NFS_MOUNTS="1")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.c = object.__new__(module.Controller)
        self.c.single, self.c.project, self.c.container = True, "allmachine", "allmachine"
        self.c.image, self.c.warnings = "sha256:image", []
        self.c.unreachable, self.c.detaching = {}, set()
        self.c.bus = "/srv/allmachine/data/run/desktops"
        self.c.kick = threading.Event()

    def running(self):
        return [
            c
            for c in self.containers.values()
            if c["State"] == "running" and c["Labels"].get(single.ROLE) == "dashboard"
        ]

    def mounted(self):
        return sorted(
            m["Target"]
            for c in self.running()
            for m in c["Mounts"]
            if m["Target"].startswith("/storage/extra")
        )

    def attach(self, key="media", **more):
        return self.c.perform(
            dict(op="nfs-attach", id=key, server="nas.lan", export="/tank", **more)
        )

    def test_off_unless_the_host_allows_it(self):
        with patch.dict(os.environ, dict(ALLOW_NFS_MOUNTS="")):
            with self.assertRaisesRegex(ValueError, "ALLOW_NFS_MOUNTS"):
                self.attach()
            self.assertFalse(self.c.perform({"op": "abilities"})["nfs"])
        self.assertEqual(self.volumes, {})
        self.assertTrue(self.c.perform({"op": "abilities"})["nfs"])

    def test_attach_replaces_the_dashboard_and_detach_removes_the_volume(self):
        self.c.ensure_dashboard()
        first = self.running()[0]["Id"]
        self.assertEqual(self.mounted(), [])
        self.attach()
        self.assertTrue(self.c.kick.is_set())
        with self.assertRaises(ValueError):
            self.attach()
        self.c.ensure_dashboard()
        self.assertEqual(self.mounted(), ["/storage/extra/nas/media"])
        self.assertNotEqual(self.running()[0]["Id"], first)
        same = self.running()[0]["Id"]
        self.c.ensure_dashboard()
        self.assertEqual(self.running()[0]["Id"], same)
        share = self.c.perform({"op": "abilities"})["shares"]
        self.assertEqual(
            share, [dict(id="media", server="nas.lan", export="/tank", state="attached")]
        )
        self.c.perform(dict(op="nfs-detach", id="media"))
        self.c.ensure_dashboard()
        self.assertEqual(self.mounted(), [])
        self.assertEqual(self.volumes, {})
        with self.assertRaises(ValueError):
            self.c.perform(dict(op="nfs-detach", id="media"))

    def test_a_share_is_tried_before_the_dashboard_is_started_with_it(self):
        self.c.ensure_dashboard()
        first = self.running()[0]["Id"]
        self.attach()
        self.broken.add("media")
        self.c.ensure_dashboard()
        # The share did not mount in the throwaway container, so the running
        # dashboard was never touched.
        self.assertEqual(self.running()[0]["Id"], first)
        self.assertEqual(self.mounted(), [])
        self.assertEqual(
            self.c.perform({"op": "abilities"})["shares"][0]["state"], "unreachable"
        )
        # Nothing of the probe is left behind, and the share stays recorded.
        self.assertEqual(sorted(self.volumes), ["allmachine_nfs-media"])
        self.assertEqual(len(self.containers), 1)
        # It is not tried again on every look, only after a while.
        before = len(self.calls)
        self.c.ensure_dashboard()
        self.assertNotIn(("POST", "/volumes/create"), self.calls[before:])
        self.c.unreachable["media"] -= 301
        self.broken.clear()
        self.c.ensure_dashboard()
        self.assertEqual(self.mounted(), ["/storage/extra/nas/media"])
        self.assertEqual(self.probes, ["allmachine_nfsprobe-media"])

    def test_every_share_is_tried_again_before_a_new_dashboard_mounts_them(self):
        self.attach()
        self.c.ensure_dashboard()
        self.assertEqual(self.mounted(), ["/storage/extra/nas/media"])
        probes = len(self.probes)
        # Nothing changed: the mounted share is not probed on every look.
        self.c.ensure_dashboard()
        self.assertEqual(len(self.probes), probes)
        # The image changed while the NAS is down. The new dashboard starts
        # without the share instead of waiting on it.
        self.c.image = "sha256:newer"
        self.broken.add("media")
        self.c.ensure_dashboard()
        self.assertEqual(len(self.running()), 1)
        self.assertEqual(self.mounted(), [])
        self.assertIn("allmachine_nfs-media", self.volumes)

    def test_redeploy_rebuilds_the_image_this_container_runs(self):
        from deploy.container.manager import WORKDIR

        me = manager(
            mounts=[dict(Type="bind", Source="/mnt/nas", Destination="/storage/nas", RW=True)]
        )
        me["Config"].update(
            Image="ghcr.io/example/allmachine:latest",
            Labels={WORKDIR: "/srv/stack"},
            Env=["PROJECT_GID=3000"],
        )
        created = []
        inner = self.module.engine

        def engine(method, path, body=None, *, missing=False):
            if method == "GET" and path.startswith("/containers/") and path.endswith("/json"):
                return me
            if path.startswith("/containers/create"):
                created.append(body)
            return inner(method, path, body, missing=missing)

        self.c.ensure_dashboard()
        commit = "d" * 40
        # Only the source is set: the Docker programs have default places.
        host = dict(SELF_DEPLOY_SOURCE="/storage/nas/Allmachine")
        with patch.object(self.module, "engine", engine):
            with self.assertRaisesRegex(ValueError, "SELF_DEPLOY_SOURCE"):
                self.c.perform(dict(op="deploy", commit=commit))
            with patch.dict(os.environ, host):
                self.assertTrue(self.c.perform({"op": "abilities"})["deploy"])
                self.c.perform(dict(op="deploy", commit=commit))
                # Signed updates stay a host action in this layout.
                with self.assertRaises(ValueError):
                    self.c.perform(dict(op="update", manifest="e30=", signature="AAAA"))
        runner = created[-1]
        for item in (
            "DEPLOY_SINGLE=1",
            "DEPLOY_IMAGE=ghcr.io/example/allmachine:latest",
            "DEPLOY_DASHBOARD=allmachine-dashboard",
            "DEPLOY_COMMIT=" + commit,
            "DEPLOY_WORKDIR=/srv/stack",
        ):
            self.assertIn(item, runner["Env"])
        targets = {m["Target"]: m.get("Source") for m in runner["HostConfig"]["Mounts"]}
        self.assertEqual(targets["/config"], "/srv/allmachine/data")
        self.assertEqual(
            targets["/run/allmachine-desktops"], "/srv/allmachine/data/run/desktops"
        )
        self.assertEqual(targets["/srv/stack"], "/srv/stack")
        self.assertIn("/var/run/docker.sock", targets)

    def test_extra_fields_and_other_operations_are_refused(self):
        with self.assertRaises(ValueError):
            self.attach(options="exec")
        for server in ("nas.lan,nolock", "a b"):
            with self.assertRaises(ValueError):
                self.c.perform(dict(op="nfs-attach", id="x", server=server, export="/t"))
        self.assertEqual(self.volumes, {})


class EntryPoint(unittest.TestCase):
    def test_started_container_picks_its_part(self):
        def role(socket, config, **env):
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(entry.Path, "is_socket", return_value=socket),
                patch.object(entry.Path, "is_dir", return_value=config),
            ):
                return entry.role()

        self.assertEqual(role(True, True), "manager")
        self.assertEqual(role(False, True), "dashboard")
        self.assertEqual(role(True, False), "dashboard")
        # The manager starts the dashboard with the socket absent and says so.
        self.assertEqual(role(True, True, ALLMACHINE_ROLE="dashboard"), "dashboard")
