# PyInstaller build of the Windows runtime. Run on Windows, from the repository:
#   python -m PyInstaller --noconfirm --distpath build/runtime --workpath build/work deploy/windows/runtime/allmachine.spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, copy_metadata

root = Path(SPECPATH).resolve().parents[2]
datas, binaries, hidden = [], [], []
for package in ("winpty", "terminado", "paramiko"):
    found = collect_all(package)
    datas += found[0]
    binaries += found[1]
    hidden += found[2]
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
