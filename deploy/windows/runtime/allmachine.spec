# PyInstaller build of the Windows runtime. Run on Windows, from the repository:
#   python -m PyInstaller --noconfirm --distpath build/runtime --workpath build/work deploy/windows/runtime/allmachine.spec
import importlib.util
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

root = Path(SPECPATH).resolve().parents[2]
datas, binaries, hidden = [], [], []
for package in ("winpty", "terminado", "paramiko"):
    found = collect_all(package)
    datas += found[0]
    binaries += found[1]
    hidden += found[2]
# All of Python's own library: the client's files are not here for the build to
# read, and a later version of them can need a part that today's does not.
LEFT_OUT = {"tkinter", "turtle", "turtledemo", "idlelib", "test", "lib2to3", "ensurepip", "antigravity", "this"}
for name in sorted(sys.stdlib_module_names - LEFT_OUT):
    if name.startswith("_") or name in sys.builtin_module_names or not (found := importlib.util.find_spec(name)):
        continue
    hidden += collect_submodules(name, filter=lambda part: ".test" not in part) if found.submodule_search_locations else [name]
# The client asks which version of websockets is installed.
datas += copy_metadata("websockets")

analysis = Analysis(
    [str(Path(SPECPATH) / "entry.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[*hidden, "websockets.sync.client", "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"],
    excludes=["tkinter"],
)
# The client's own files are run from disk, where updates replace them. Kept
# out of the bundle, they cannot shadow a newer copy.
analysis.pure = [item for item in analysis.pure if not item[0].startswith("allmachine")]
archive = PYZ(analysis.pure)
programs = [
    EXE(archive, analysis.scripts, [], exclude_binaries=True, name=name, console=console)
    for name, console in (("python", True), ("pythonw", False))
]
COLLECT(*programs, analysis.binaries, analysis.datas, name="Scripts")
