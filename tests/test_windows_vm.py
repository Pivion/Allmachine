"""The reproducible Windows virtual machine: its answer file and build tool."""

import importlib.util
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "deploy/windows"
spec = importlib.util.spec_from_file_location("devvm", ROOT / "devvm.py")
devvm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(devvm)
NS = {"u": "urn:schemas-microsoft-com:unattend"}
VALUES = dict(
    ACCOUNT="dev", PASSWORD="p<&>\"w", COMPUTER="win-test", EDITION="Windows 11 Pro",
    PRODUCT_KEY="AAAAA-BBBBB-CCCCC-DDDDD-EEEEE", TIMEZONE="UTC", KEYBOARD="en-US",
)  # fmt: skip
KEY = "ssh-ed25519 " + "A" * 68 + " someone@desktop"


class AnswerFile(unittest.TestCase):
    def test_the_template_in_the_repository_holds_no_secret(self):
        text = (ROOT / "autounattend.xml").read_text()
        self.assertIn("{{PASSWORD}}", text)
        self.assertNotRegex(text, r"<Value>[^{<]")
        self.assertNotRegex(text, r"[A-Z0-9]{5}(-[A-Z0-9]{5}){4}")

    def test_rendered_answers_are_valid_and_complete(self):
        tree = ET.fromstring(devvm.render(VALUES))
        # A value with markup in it stays a value.
        passwords = [e.text for e in tree.iterfind(".//u:Password/u:Value", NS)]
        self.assertEqual(passwords, [VALUES["PASSWORD"]] * 2)
        self.assertEqual(tree.find(".//u:ComputerName", NS).text, "win-test")
        self.assertEqual(tree.find(".//u:LocalAccount/u:Group", NS).text, "Administrators")
        self.assertEqual(tree.find(".//u:AutoLogon/u:LogonCount", NS).text, "1")
        paths = [e.text for e in tree.iterfind(".//u:DriverPaths//u:Path", NS)]
        self.assertEqual(len(paths), 15)
        self.assertIn("E:\\vioscsi\\w11\\amd64", paths)
        self.assertIn("allmachine-setup.ps1", tree.find(".//u:FirstLogonCommands//u:CommandLine", NS).text)
        with self.assertRaises(SystemExit):
            devvm.render({k: v for k, v in VALUES.items() if k != "TIMEZONE"})

    def test_the_setup_script_is_keys_only_and_leaves_no_stored_password(self):
        text = (ROOT / "allmachine-setup.ps1").read_text()
        self.assertIn("PasswordAuthentication no", text)
        self.assertIn("administrators_authorized_keys", text)
        # Reachable on a network Windows still calls public.
        self.assertIn('Set-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -Profile Any', text)
        self.assertIn("DefaultPassword", text)
        # Never asleep and never dark, on either power source.
        for setting in ("standby-timeout-$source", "monitor-timeout-$source", "/hibernate off", "ScreenSaveActive"):
            self.assertIn(setting, text)
        self.assertIn('"ac", "dc"', text)
        # It fetches nothing from the internet by itself.
        self.assertNotRegex(text, r"https?://|Invoke-WebRequest|winget|curl")

    def options(self, folder, **more):
        key = Path(folder) / "id.pub"
        key.write_text(KEY + "\n")
        base = dict(
            out=str(Path(folder) / "out"), account="dev", computer="win-test",
            edition="Windows 11 Pro", product_key=None, timezone="UTC", keyboard="en-US", key=[key],
        )  # fmt: skip
        return Namespace(**dict(base, **more))

    def test_only_sound_names_and_public_keys_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(devvm.checked(self.options(folder)), [KEY])
            for bad in (
                dict(account="Administrator"),
                dict(account="has space"),
                dict(computer="a-name-that-is-too-long"),
                dict(edition="Windows 12 Ultimate"),
            ):
                with self.assertRaises(SystemExit, msg=bad):
                    devvm.checked(self.options(folder, **bad))
            private = Path(folder) / "id"
            private.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
            with self.assertRaisesRegex(SystemExit, "private key"):
                devvm.checked(self.options(folder, key=[private]))

    @unittest.skipUnless(shutil.which("xorriso"), "xorriso is not installed")
    def test_build_makes_a_private_iso_with_the_three_files(self):
        with tempfile.TemporaryDirectory() as folder:
            args = self.options(folder)
            image = devvm.build(args)
            out = Path(args.out)
            self.assertEqual(image.stat().st_mode & 0o777, 0o600)
            self.assertEqual((out / "password").stat().st_mode & 0o777, 0o600)
            password = (out / "password").read_text().strip()
            self.assertGreaterEqual(len(password), 20)
            self.assertEqual(image.read_bytes()[32769:32774], b"CD001")
            listed = subprocess.run(
                ["xorriso", "-indev", str(image), "-ls", "/"], capture_output=True, text=True
            ).stdout
            for name in ("autounattend.xml", "allmachine-setup.ps1", "authorized_keys"):
                self.assertIn(name, listed)
            # A second build keeps the password, so the ISO matches an installed machine.
            devvm.build(args)
            self.assertEqual((out / "password").read_text().strip(), password)
            self.assertLess(image.stat().st_size, 2 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
