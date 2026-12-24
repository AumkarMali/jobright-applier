#!/usr/bin/env python3
"""Single entry point for the packaged app (.exe / .app / AppImage).

    (no arguments)        open the Job Applier window in your browser
    --worker ...          run the applier itself (the GUI starts this for you)
    --install-browser     download the Chromium browser the applier drives

From source you can ignore this file and run gui.py / main.py as before.
"""
from __future__ import annotations

import os
import subprocess
import sys


def _quiet_if_no_console() -> None:
    # A windowed Windows build can start without stdout/stderr.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def install_browser() -> int:
    import app.paths  # noqa: F401  (points the browser folder at the per-user cache)
    from playwright._impl._driver import compute_driver_executable, get_driver_env
    node, cli = compute_driver_executable()
    print("Downloading the browser (about 150 MB). Please wait...", flush=True)
    result = subprocess.run([node, cli, "install", "chromium"], env=get_driver_env())
    if result.returncode == 0:
        print("Browser installed.", flush=True)
    else:
        print("ERROR: the browser download failed. Check your internet and try again.", flush=True)
    return result.returncode


def main() -> int:
    _quiet_if_no_console()
    args = sys.argv[1:]
    if args and args[0] == "--install-browser":
        return install_browser()
    if args and args[0] == "--worker":
        import main as applier
        try:
            return applier.main(args[1:])
        except RuntimeError as exc:   # a plain message, not a wall of traceback
            print(f"ERROR: {exc}", flush=True)
            return 1
    import gui
    return gui.main()


if __name__ == "__main__":
    sys.exit(main())
