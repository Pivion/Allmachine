"""Small real workload used only by the loopback demo."""

import sys
import zipfile
from pathlib import Path
from time import sleep

print("Reading sample.txt", flush=True)
sleep(1)
text = Path("sample.txt").read_text()
if sys.argv[1] == "build":
    print("Packaging project…", flush=True)
    sleep(2)
    with zipfile.ZipFile("example.zip", "w") as archive:
        archive.write("sample.txt")
    print("Created example.zip")
else:
    if text != f"Hello from {Path.cwd().name}!\n":
        sys.exit("Unexpected content")
    print("Content check passed.")
