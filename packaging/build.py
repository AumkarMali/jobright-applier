#!/usr/bin/env python3
"""Build the installable app for the operating system you run this on.

    pip install -r requirements-build.txt
    python packaging/build.py

Windows -> release/JobApplier-windows-x64.exe          (single file)
macOS   -> release/JobApplier-macos-<arch>.dmg         (drag to Applications)
Linux   -> release/JobApplier-linux-<arch>.AppImage    (chmod +x, double-click)

PyInstaller cannot cross-compile, so each file has to be built on its own
operating system. The GitHub Actions workflow does that for you.
"""
from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"
RELEASE = ROOT / "release"
PERSONAL = ROOT / "personal"   # optional: your filled-in profile.md + base_resume.md (never committed)
TAG = "-personal" if (PERSONAL / "profile.md").is_file() else ""
NAME = "JobApplier"
PRETTY = "Job Applier"
APPIMAGETOOL = ("https://github.com/AppImage/appimagetool/releases/download/"
                "continuous/appimagetool-{arch}.AppImage")


def run(cmd: list, **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def arch() -> str:
    m = platform.machine().lower()
    return {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "aarch64"}.get(m, m)


def pyinstaller(onefile: bool, windowed: bool, icon: Path | None) -> None:
    sep = os.pathsep
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
           "--name", NAME, "--distpath", DIST, "--workpath", BUILD / "pyi",
           "--specpath", BUILD, "--paths", ROOT,
           "--collect-all", "playwright", "--collect-all", "pypdf",
           "--hidden-import", "main", "--hidden-import", "gui",
           "--add-data", f"{ROOT / 'examples' / 'template_profile.md'}{sep}examples",
           "--add-data", f"{ROOT / 'examples' / 'template_base_resume.md'}{sep}examples",
           "--add-data", f"{ROOT / '.env.example'}{sep}."]
    if PERSONAL.is_dir():
        for f in ("profile.md", "base_resume.md"):
            if (PERSONAL / f).is_file():
                cmd += ["--add-data", f"{PERSONAL / f}{sep}personal"]
    cmd.append("--onefile" if onefile else "--onedir")
    if windowed:
        cmd.append("--windowed")
    if icon:
        cmd += ["--icon", icon]
    if sys.platform == "darwin":
        cmd += ["--osx-bundle-identifier", "com.mmturtle.jobapplier"]
    cmd.append(ROOT / "launcher.py")
    run(cmd)


def build_windows(icons: Path) -> Path:
    pyinstaller(onefile=True, windowed=True, icon=icons / "icon.ico")
    out = RELEASE / f"{NAME}{TAG}-windows-x64.exe"
    shutil.copy2(DIST / f"{NAME}.exe", out)
    return out


def build_macos(icons: Path) -> Path:
    pyinstaller(onefile=False, windowed=True, icon=icons / "icon.icns")
    app = DIST / f"{NAME}.app"
    if not app.is_dir():
        raise SystemExit(f"PyInstaller did not produce {app}")
    stage = BUILD / "dmg"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    shutil.copytree(app, stage / f"{PRETTY}.app", symlinks=True)
    os.symlink("/Applications", stage / "Applications")
    out = RELEASE / f"{NAME}{TAG}-macos-{arch()}.dmg"
    out.unlink(missing_ok=True)
    run(["hdiutil", "create", "-volname", PRETTY, "-srcfolder", stage,
         "-ov", "-format", "UDZO", out])
    return out


def build_linux(icons: Path) -> Path:
    pyinstaller(onefile=False, windowed=False, icon=icons / "icon.png")
    appdir = BUILD / f"{NAME}.AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    (appdir / "usr" / "lib").mkdir(parents=True)
    shutil.copytree(DIST / NAME, appdir / "usr" / "lib" / NAME, symlinks=True)
    shutil.copy2(icons / "icon.png", appdir / f"{NAME}.png")
    (appdir / f"{NAME}.desktop").write_text(
        "[Desktop Entry]\n"
        f"Name={PRETTY}\n"
        "Comment=Tailors your resume and fills in job applications\n"
        f"Exec={NAME}\n"
        f"Icon={NAME}\n"
        "Type=Application\n"
        "Categories=Office;Utility;\n"
        "Terminal=false\n", encoding="utf-8")
    apprun = appdir / "AppRun"
    apprun.write_text(
        "#!/bin/sh\n"
        'HERE="$(dirname "$(readlink -f "$0")")"\n'
        f'exec "$HERE/usr/lib/{NAME}/{NAME}" "$@"\n', encoding="utf-8")
    apprun.chmod(apprun.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    tool = BUILD / "tools" / "appimagetool"
    if not tool.exists():
        tool.parent.mkdir(parents=True, exist_ok=True)
        url = APPIMAGETOOL.format(arch=arch())
        print("downloading", url, flush=True)
        urllib.request.urlretrieve(url, tool)
        tool.chmod(0o755)
    out = RELEASE / f"{NAME}{TAG}-linux-{arch()}.AppImage"
    out.unlink(missing_ok=True)
    env = dict(os.environ, ARCH=arch())
    # --appimage-extract-and-run: works on machines (and CI) without FUSE.
    run([tool, "--appimage-extract-and-run", appdir, out], env=env)
    out.chmod(0o755)
    return out


def main() -> int:
    for d in (BUILD, DIST, RELEASE):
        shutil.rmtree(d, ignore_errors=True)
    RELEASE.mkdir(parents=True)
    icons = BUILD / "icons"
    run([sys.executable, ROOT / "packaging" / "make_icons.py", icons])
    if sys.platform == "win32":
        out = build_windows(icons)
    elif sys.platform == "darwin":
        out = build_macos(icons)
    else:
        out = build_linux(icons)
    print(f"\nBuilt: {out}  ({out.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
