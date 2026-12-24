"""Where the app keeps its files, both from source and when installed.

From source (python gui.py / python main.py) everything lives in the project
folder, exactly as before. When the app is packaged into an .exe / .app /
AppImage the program folder is read-only, so settings and personal files live
in a per-user config folder instead:

    Windows  %APPDATA%\\jobright-applier
    macOS    ~/Library/Application Support/jobright-applier
    Linux    ~/.config/jobright-applier
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import platformdirs

APP_NAME = "jobright-applier"
FROZEN = bool(getattr(sys, "frozen", False))

# Files copied into the config folder the first time the installed app runs.
# (source inside the bundle -> name in the config folder)
TEMPLATES = {
    ".env.example": ".env.example",
    "examples/template_profile.md": "profile.md",
    "examples/template_base_resume.md": "base_resume.md",
}


def default_browsers_path() -> Path:
    """Where Playwright keeps its downloaded browsers (same as its own default)."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library/Caches/ms-playwright"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


def installed_browsers() -> list[str]:
    """Chrome / Edge already on this computer, by Playwright's channel names."""
    if sys.platform == "darwin":
        spots = {"chrome": ["/Applications/Google Chrome.app"], "msedge": ["/Applications/Microsoft Edge.app"]}
    elif sys.platform == "win32":
        roots = [os.environ.get(k, "") for k in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)")]
        spots = {"chrome": [f"{r}/Google/Chrome/Application/chrome.exe" for r in roots if r],
                 "msedge": [f"{r}/Microsoft/Edge/Application/msedge.exe" for r in roots if r]}
    else:
        spots = {"chrome": ["/opt/google/chrome/chrome"], "msedge": ["/opt/microsoft/msedge/msedge"]}
    return [name for name, paths in spots.items() if any(Path(p).exists() for p in paths)]


def _use_persistent_browsers() -> None:
    """The packaged app would otherwise look for (and install) the browser inside
    its own temporary folder, which vanishes on exit. PyInstaller sets
    PLAYWRIGHT_BROWSERS_PATH=0 for that; point it at the normal per-user folder."""
    if FROZEN and os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "0").strip() in ("", "0"):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(default_browsers_path())


_use_persistent_browsers()


def resource_dir() -> Path:
    """Folder holding bundled read-only files (templates, examples)."""
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def app_home() -> Path:
    """Folder with .env, profile.md and base_resume.md."""
    if FROZEN:
        return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False)).resolve()
    return Path(__file__).resolve().parent.parent


# A build made on your own computer can include a personal/ folder holding a
# filled-in profile.md and base_resume.md; those win over the blank templates.
PERSONAL = {"profile.md": "personal/profile.md", "base_resume.md": "personal/base_resume.md"}


def _is_blank_template(path: Path) -> bool:
    try:
        return "REPLACE_ME" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def ensure_home() -> Path:
    """Create the config folder and copy any missing template files in."""
    home = app_home()
    if not FROZEN:
        return home
    home.mkdir(parents=True, exist_ok=True)
    for src, dest in TEMPLATES.items():
        target = home / dest
        personal = resource_dir() / PERSONAL.get(dest, "")
        source = personal if PERSONAL.get(dest) and personal.is_file() else resource_dir() / src
        # copy if missing, or if the file there is still an untouched blank template
        if source.is_file() and (not target.exists() or
                                 (source == personal and _is_blank_template(target))):
            try:
                shutil.copyfile(source, target)
            except OSError:
                pass
    return home
