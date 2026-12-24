"""Your own resume file, for when you want it sent as it is instead of a tailored one."""
from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values

from app.paths import app_home

SETTING = "RESUME_MODE"            # in .env: "ai" (one for each job) or "own"
STARTS = {".pdf": b"%PDF", ".docx": b"PK"}
MAX_BYTES = 5_000_000


def folder() -> Path:
    return app_home() / "my_resume"


def file() -> Path | None:
    """The saved file, under the name you gave it: employers see that name."""
    found = sorted(p for p in folder().glob("*") if p.suffix.lower() in STARTS) if folder().is_dir() else []
    return found[0].resolve() if found else None


def mode() -> str:
    """Read from .env each time, so a change counts for the next run."""
    try:
        return "own" if (dotenv_values(app_home() / ".env").get(SETTING) or "").strip().lower() == "own" else "ai"
    except OSError:
        return "ai"


def save(name: str, raw: bytes) -> str:
    """Returns "" when saved, else what was wrong. The file before it is replaced."""
    path = Path(name.replace("\\", "/"))
    ending = path.suffix.lower()
    if ending not in STARTS:
        return "Job forms take a PDF or Word (.docx) file."
    if not raw.startswith(STARTS[ending]):
        return f"That is not a real {ending[1:]} file."
    if len(raw) > MAX_BYTES:
        return "That file is over 5 MB."
    stem = re.sub(r"[^\w ()-]+", "_", path.stem).strip(" _")[:80] or "resume"
    folder().mkdir(parents=True, exist_ok=True)
    new, target = folder() / "new.tmp", folder() / f"{stem}{ending}"
    new.write_bytes(raw)
    os.chmod(new, 0o600)
    for old in folder().glob("*"):
        if old.suffix.lower() in STARTS:
            old.unlink()
    new.replace(target)
    return ""
