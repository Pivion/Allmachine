"""Import everything the client's files import. Run with the built runtime:

    build/runtime/Scripts/python.exe deploy/windows/runtime/check.py

The client's files are not in the runtime, so the build cannot see what they
need. This reads them and tries each module.
"""

import ast
import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# What a Windows PC gets: the client, and the package of a temporary machine.
FILES = (
    "__init__ common updates worker client linux desktop_cli headless console_menu share_fs terminal_host"
).split()
# Modules of other systems, which the client imports only there, and the
# first window, which the Windows client does not have.
ELSEWHERE = {"fcntl", "pwd", "resource", "curses", "termios", "tty", "grp", "tkinter"}


def imports(source):
    """The modules that a file names, outside its own package."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.module


def wanted():
    found = set()
    for name in FILES:
        found.update(imports((ROOT / "allmachine" / f"{name}.py").read_text(encoding="utf-8")))
    return sorted(
        name for name in found if name.split(".")[0] not in ELSEWHERE | {"allmachine"}
    )


def main():
    missing = []
    for name in wanted():
        try:
            importlib.import_module(name)
        except ImportError as exc:
            missing.append(f"{name}: {exc}")
    if missing:
        raise SystemExit("Not in the runtime:\n" + "\n".join(missing))
    print("All", len(wanted()), "modules are there.")


if __name__ == "__main__":
    sys.exit(main())
