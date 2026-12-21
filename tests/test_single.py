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
            },
        )
        targets = {m["Target"]: m["Source"] for m in host["Mounts"]}
        self.assertEqual(targets["/storage/nas"], "/mnt/nas")
        self.assertNotIn("/somewhere/else", targets)
        self.assertEqual([d["PathOnHost"] for d in host["Devices"]], ["/dev/dri/renderD128"])
        for item in ("PROJECT_GID=3000", "LAN_HTTPS_PORT=9443", "TZ=Europe/Vilnius"):
            self.assertIn(item, payload["Env"])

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

    def test_bad_settings_are_refused(self):
        for env in (
            "LAN_IP=192.168.1.999",
            "LAN_IP=host; id",
            "BIND_ADDRESS=everywhere",
            "HTTP_PORT=0",
            "HTTPS_PORT=70000",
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
