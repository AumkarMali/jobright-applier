"""Interaction helpers and control-flow exceptions.

`HumanNeeded` signals that the agent stopped because a human must act
(CAPTCHA, login wall, unknown required field). It is never used to bypass
any protection - only to stop cleanly and ask.
"""
from __future__ import annotations

import subprocess

import shutil

import json
import os
import sys

# When started by gui.py (APPLIER_GUI=1) questions are sent to the GUI as one
# '@@PROMPT {json}' line on stdout and the answer is read back from stdin.
GUI_MODE = os.environ.get("APPLIER_GUI") == "1"


def _gui_ask(kind: str, text: str):
    print("@@PROMPT " + json.dumps({"kind": kind, "text": text}), flush=True)
    line = sys.stdin.readline()
    return None if line == "" else line.strip()


class HumanNeeded(Exception):
    """Raised when the agent must stop and ask the user."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class JobError(Exception):
    """Recoverable per-job failure (agent logs it, moves on)."""


def interactive() -> bool:
    """True when a real terminal (or the GUI bridge) is attached to stdin."""
    if GUI_MODE:
        return True
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (ValueError, OSError):
        return False


def confirm(prompt: str, default: bool = False) -> bool:
    """Ask a yes/no question in the terminal.

    Non-interactive sessions (pipes, CI) always answer `default` and say so,
    so the agent never blocks waiting for input that cannot come.
    """
    if GUI_MODE:
        answer = _gui_ask("confirm", prompt)
        return default if answer is None else answer.lower() in {"y", "yes"}
    if not interactive():
        print(f"[non-interactive] {prompt} -> assuming {'yes' if default else 'no'}")
        return default
    suffix = " [y/n]: "
    while True:
        try:
            answer = input(prompt + suffix).strip().lower()
        except EOFError:
            return default
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        if answer == "" and default is not None:
            return default


def _notify(message: str) -> None:
    """A desktop pop-up, so a waiting app does not go unnoticed (Linux)."""
    tool = shutil.which("notify-send")
    if not tool:
        return
    env = dict(os.environ)
    env.pop("LD_LIBRARY_PATH", None)       # the packaged app's libraries confuse it
    try:
        subprocess.Popen([tool, "Job Applier needs you", " ".join(message.split())[:200]],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def pause_until_user_done(message: str) -> None:
    """Block until the user presses Enter (used while they fix things in the
    browser). Non-interactive sessions raise HumanNeeded instead of waiting."""
    _notify(message)
    if GUI_MODE:
        if _gui_ask("pause", message) is None:
            raise HumanNeeded("interactive_input", message)
        return
    if not interactive():
        raise HumanNeeded("interactive_input", message)
    try:
        input(message + " (press Enter when done) ")
    except EOFError as exc:
        raise HumanNeeded("interactive_input", message) from exc
