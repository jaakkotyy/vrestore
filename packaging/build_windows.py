"""Build the downloadable Windows app: dist/vrestore-setup.exe and dist/vrestore-<version>-windows.zip.

Run from the project folder with the project's Python:

    .venv\\Scripts\\python.exe packaging\\build_windows.py

Needs PyInstaller (pip install "pyinstaller>=6.10") and an FFmpeg "full" build
that vrestore can find (the same one it uses to restore videos). The zip holds
one folder: vrestore.exe (the window), restore.exe (the command line), Python
and its libraries in _internal, FFmpeg in ffmpeg, READ ME FIRST.txt and
LICENSE.txt (vrestore's MIT licence).
Real-ESRGAN (AI upscaling) is not included.

The installer (vrestore-setup.exe) is made from the same folder with Inno Setup 6
(free: winget install JRSoftware.InnoSetup) and packaging/vrestore.iss. Without
Inno Setup only the zip is made.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
WORK = ROOT / "build" / "pyinstaller"
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT / "src"))

from vrestore import __version__  # noqa: E402
from vrestore.presets import build_config  # noqa: E402
from vrestore.tools import resolve_ffmpeg  # noqa: E402


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def build_app() -> Path:
    step("PyInstaller")
    subprocess.run([sys.executable, "-m", "PyInstaller", str(PACKAGING / "vrestore.spec"), "--noconfirm",
                    "--clean", "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "work")],
                   check=True, cwd=ROOT)
    return WORK / "dist" / "vrestore"


def add_ffmpeg(app: Path) -> None:
    step("FFmpeg")
    tools = resolve_ffmpeg(build_config("default", user_config=None).tools)
    target = app / "ffmpeg"
    target.mkdir(exist_ok=True)
    for exe in (tools.ffmpeg, tools.ffprobe):
        shutil.copy2(exe, target / exe.name.lower())
        print(f"  {exe}")
    print(f"  {tools.version_line}")
    # The licence and the component list (with source links) of the build, if it ships them.
    found = False
    for name in ("LICENSE", "LICENSE.txt", "README.txt"):
        for folder in (tools.ffmpeg.parent, tools.ffmpeg.parent.parent):
            if (folder / name).is_file():
                shutil.copy2(folder / name, target / name)
                found = found or name.startswith("LICENSE")
                break
    if not found:
        raise SystemExit("FFmpeg's LICENSE file was not found next to its bin folder; it must ship with FFmpeg.")


def add_text(app: Path, source: Path, name: str) -> None:
    text = source.read_text(encoding="utf-8").replace("{version}", __version__).replace("\r\n", "\n")
    # Windows line endings, so it reads well in any editor.
    (app / name).write_bytes(text.replace("\n", "\r\n").encode("utf-8"))


def add_readme(app: Path) -> None:
    add_text(app, PACKAGING / "READ ME FIRST.txt", "READ ME FIRST.txt")
    add_text(app, ROOT / "LICENSE", "LICENSE.txt")


def smoke_test(app: Path) -> None:
    """The packaged command line starts, finds its presets and the bundled FFmpeg (not the one on PATH)."""
    step("Smoke test")
    env = {**os.environ, "PATH": os.environ.get("SystemRoot", r"C:\Windows") + r"\System32"}
    for args in (["--version"], ["--list-presets"]):
        out = subprocess.run([str(app / "restore.exe"), *args], check=True, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", env=env).stdout
        print("  " + out.strip().splitlines()[0])
    sample = DIST / "smoke.mp4"
    subprocess.run([str(app / "ffmpeg" / "ffmpeg.exe"), "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=160x120:r=25:d=1", "-c:v", "libx264", str(sample)], check=True)
    out = subprocess.run([str(app / "restore.exe"), str(sample), "--info", "--machine"], check=True,
                         capture_output=True, text=True, encoding="utf-8", errors="replace", env=env).stdout
    assert "160" in out, out
    sample.unlink()
    print("  --info works with the bundled FFmpeg")


def make_zip(app: Path) -> Path:
    step("Zip")
    target = DIST / f"vrestore-{__version__}-windows.zip"
    target.unlink(missing_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                zf.write(path, Path("vrestore") / path.relative_to(app))
    return target


def find_iscc() -> Path | None:
    """Inno Setup's command-line compiler: on PATH, or where its installer puts it."""
    found = shutil.which("iscc")
    if found:
        return Path(found)
    folders = [Path(os.environ[name]) / sub for name, sub in
               (("LOCALAPPDATA", "Programs"), ("ProgramFiles(x86)", ""), ("ProgramFiles", "")) if os.environ.get(name)]
    return next((f / "Inno Setup 6" / "ISCC.exe" for f in folders if (f / "Inno Setup 6" / "ISCC.exe").is_file()),
                None)


def make_installer(app: Path) -> Path | None:
    step("Installer")
    iscc = find_iscc()
    if iscc is None:
        print("  Inno Setup 6 not found (winget install JRSoftware.InnoSetup); no installer made.")
        return None
    target = DIST / "vrestore-setup.exe"
    target.unlink(missing_ok=True)
    subprocess.run([str(iscc), "/Q", f"/DAppVersion={__version__}", f"/DSourceDir={app}", f"/O{DIST}",
                    str(PACKAGING / "vrestore.iss")], check=True)
    return target


def size(path: Path) -> str:
    total = path.stat().st_size if path.is_file() else sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return f"{total / 1e6:.0f} MB"


def main() -> None:
    if os.name != "nt":
        raise SystemExit("This builds the Windows app; run it on Windows.")
    DIST.mkdir(exist_ok=True)
    app = build_app()
    add_ffmpeg(app)
    add_readme(app)
    smoke_test(app)
    target = make_zip(app)
    installer = make_installer(app)
    step("Done")
    print(f"  folder:    {app} ({size(app)})")
    print(f"  zip:       {target} ({size(target)})")
    if installer:
        print(f"  installer: {installer} ({size(installer)})")


if __name__ == "__main__":
    main()
