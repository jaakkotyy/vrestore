# PyInstaller spec: one folder with the window (vrestore.exe, no console) and the
# command line (restore.exe), sharing the same Python and libraries.
# Build with:  python packaging/build_windows.py   (it runs PyInstaller with this file)
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
GUI, CLI = "vrestore_gui", "restore_cli"

a = Analysis(
    [str(ROOT / "packaging" / f"{GUI}.py"), str(ROOT / "packaging" / f"{CLI}.py")],
    pathex=[str(ROOT / "src")],
    datas=[(str(ROOT / "src" / "vrestore" / "presets" / "*.yaml"), "vrestore/presets")],
    hiddenimports=collect_submodules("vrestore") + collect_submodules("rich"),
    excludes=["pytest", "PyInstaller", "setuptools", "pkg_resources"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# a.scripts holds PyInstaller's runtime hooks followed by both entry scripts; each exe gets the hooks
# and its own script.
hooks = [s for s in a.scripts if s[0] not in (GUI, CLI)]


def script(name):
    return hooks + [s for s in a.scripts if s[0] == name]


window = EXE(pyz, script(GUI), [], exclude_binaries=True, name="vrestore", console=False,
             upx=False, version=None)
command_line = EXE(pyz, script(CLI), [], exclude_binaries=True, name="restore", console=True,
                   upx=False, version=None)
COLLECT(window, command_line, a.binaries, a.datas, name="vrestore", upx=False)
