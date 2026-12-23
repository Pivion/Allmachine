"""Cloud apps: code that an agent wrote and nobody has reviewed."""

import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from allmachine import app_spec

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24
MANIFEST = dict(
    name="Build board",
    description="Shows the machines.",
    run=["python3", "server.py"],
    port=8000,
)


def archive(files=None, manifest=MANIFEST, extra=(), mode="w:gz"):
    """A published folder as the desktop's tool sends it."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:
        entries = dict(files or {"server.py": b"print('hi')\n"})
        if manifest is not None:
            entries[app_spec.MANIFEST] = (
                manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode()
            )
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for info in extra:
            tar.addfile(info)
    return out.getvalue()


def entry(name, kind=tarfile.REGTYPE, link="", size=0):
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.size = kind, link, size
    return info


class Manifest(unittest.TestCase):
    def test_ids_are_apart_from_desktops(self):
        from allmachine.desktop_spec import valid_id

        key = "a" + "0" * 16
        self.assertTrue(app_spec.valid_app(key))
        self.assertFalse(valid_id(key))
        for bad in ("main", "d" + "0" * 16, key + "0", key + "\n", "../" + key, None, 5):
            self.assertFalse(app_spec.valid_app(bad), bad)

    def test_a_complete_manifest_is_kept_as_written(self):
        full = dict(MANIFEST, icon="art/icon.png")
        self.assertEqual(app_spec.manifest(json.dumps(full)), full)

    def test_what_can_be_left_out_gets_a_value(self):
        short = dict(name="A", run=["./app"], port=8000)
        self.assertEqual(
            app_spec.manifest(json.dumps(short)), dict(short, description="", icon="")
        )

    def test_a_manifest_says_what_is_wrong(self):
        for change, word in (
            (dict(name=""), "name"),
            (dict(name="x" * 49), "name"),
            (dict(name="two\nlines"), "name"),
            (dict(description="x" * 201), "description"),
            (dict(description="a\nb"), "description"),
            (dict(run="python3 server.py"), "run"),
            (dict(run=[]), "run"),
            (dict(run=[""]), "run"),
            (dict(run=["a\0b"]), "run"),
            (dict(run=["x"] * 33), "run"),
            (dict(run=["x" * 2001]), "run"),
            (dict(port=80), "port"),
            (dict(port=True), "port"),
            (dict(port="8000"), "port"),
            (dict(port=app_spec.API_PORT), "port"),
            (dict(icon="../icon.png"), "icon"),
            (dict(icon="/icon.png"), "icon"),
            (dict(privileged=True), "privileged"),
        ):
            with self.assertRaisesRegex(ValueError, word, msg=change):
                app_spec.manifest(json.dumps(dict(MANIFEST, **change)))
        for text in ("", "[]", "null", "{", "x" * 70000, "[" * 9000):
            with self.assertRaises(ValueError):
                app_spec.manifest(text)
        for key in ("name", "run", "port"):
            with self.assertRaisesRegex(ValueError, key):
                app_spec.manifest(json.dumps({k: v for k, v in MANIFEST.items() if k != key}))


class Bundle(unittest.TestCase):
    def unpack(self, data):
        """Returns the manifest, the icon and the clean archive's members."""
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "in", Path(tmp) / "out"
            source.write_bytes(data)
            found, icon = app_spec.repack(source, target)
            with tarfile.open(target, "r:") as tar:
                members = {
                    m.name: (m, tar.extractfile(m).read() if m.isreg() else None)
                    for m in tar
                }
            return found, icon, members

    def test_files_arrive_with_nothing_but_name_and_content(self):
        info = entry("bin/tool")
        info.mode, info.uid, info.uname = 0o6755, 0, "root"
        found, icon, members = self.unpack(archive({"server.py": b"x", "lib/a.py": b"y"}, extra=[info]))
        self.assertEqual(found["name"], "Build board")
        self.assertIsNone(icon)
        self.assertEqual(members["lib/a.py"][1], b"y")
        # The folder is there for its file, and special bits are gone.
        self.assertTrue(members["lib"][0].isdir())
        self.assertEqual(members["bin/tool"][0].mode, 0o755)
        self.assertEqual(members["server.py"][0].mode, 0o644)

    def test_names_as_tar_writes_them_are_accepted(self):
        data = archive({"./server.py": b"x"}, extra=[entry("./", tarfile.DIRTYPE)])
        self.assertIn("server.py", self.unpack(data)[2])

    def test_anything_but_files_and_folders_is_refused(self):
        for bad in (
            entry("link", tarfile.SYMTYPE, "/etc/passwd"),
            entry("inside", tarfile.SYMTYPE, "server.py"),
            entry("hard", tarfile.LNKTYPE, "server.py"),
            entry("dev", tarfile.CHRTYPE),
            entry("disk", tarfile.BLKTYPE),
            entry("pipe", tarfile.FIFOTYPE),
            entry("../out"),
            entry("a/../../out"),
            entry("/etc/cron.d/x"),
            entry("a\\b"),
            entry("new\nline"),
            entry("x" * 300),
            entry("server.py"),
            entry("server.py/below"),
        ):
            with self.assertRaises(ValueError, msg=bad.name):
                self.unpack(archive(extra=[bad]))

    def test_size_and_number_are_limited_after_unpacking(self):
        from unittest.mock import patch

        with patch.object(app_spec, "UNPACKED", 1000), self.assertRaisesRegex(ValueError, "large"):
            self.unpack(archive({"zeros": b"\0" * 5000}))
        with patch.object(app_spec, "FILES", 3), self.assertRaisesRegex(ValueError, "files"):
            self.unpack(archive({f"f{i}": b"" for i in range(9)}))

    def test_an_archive_that_is_none_or_cut_is_refused(self):
        whole = archive({"big": bytes(range(256)) * 900})
        for data in (b"", b"no archive", whole[: len(whole) // 2]):
            with self.assertRaises(ValueError):
                self.unpack(data)

    def test_the_manifest_has_to_be_there(self):
        with self.assertRaisesRegex(ValueError, app_spec.MANIFEST):
            self.unpack(archive(manifest=None))

    def test_an_icon_is_what_its_first_bytes_say(self):
        with_icon = dict(MANIFEST, icon="icon.png")
        self.assertEqual(self.unpack(archive({"icon.png": PNG}, with_icon))[1], PNG)
        for files in (
            {"icon.png": b"<svg onload=alert(1)>"},
            {"icon.png": PNG + b"\0" * app_spec.ICON},
            {"icon.png": b"GIF89a" + b"\0" * 20},
            {"other": PNG},
        ):
            with self.assertRaisesRegex(ValueError, "icon"):
                self.unpack(archive(files, with_icon))


if __name__ == "__main__":
    unittest.main()
