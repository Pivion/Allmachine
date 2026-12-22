"""Runs the dashboard's JavaScript tests, so one command checks everything."""

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DashboardScripts(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_dashboard_javascript(self):
        tests = sorted(str(p) for p in (ROOT / "tests/web").glob("*.test.mjs"))
        self.assertTrue(tests)
        done = subprocess.run(
            ["node", "--test", *tests],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-1000:])


if __name__ == "__main__":
    unittest.main()
