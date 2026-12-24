"""Configuration for jobright-applier.

- All paths use pathlib; nothing is OS-specific.
- Values come from a .env file via python-dotenv (never shell exports, whose
  syntax differs between Windows, macOS and Linux).
- Per-user data (browser profile, SQLite DB, logs, screenshots, resumes) goes
  to a platformdirs directory, overridable with DATA_DIR in .env.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import platformdirs
from dotenv import load_dotenv

from app.paths import ensure_home

# Project folder from source; per-user config folder when installed.
PROJECT_DIR = ensure_home()

# Load the .env next to the project, then one in the CWD if present.
load_dotenv(PROJECT_DIR / ".env")
load_dotenv(Path.cwd() / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _llm_api_key() -> str:
    """LLM_API_KEY (any provider). Falls back to the old NVIDIA_API_KEY name,
    but only when LLM_API_KEY is not present in the environment at all."""
    if "LLM_API_KEY" in os.environ:
        return os.environ["LLM_API_KEY"].strip()
    return os.getenv("NVIDIA_API_KEY", "").strip()


def _reasoning_effort() -> str | None:
    """None = automatic, "" = never send it, otherwise the value to send."""
    raw = os.environ.get("REASONING_EFFORT")
    return None if raw is None else raw.strip()


def _project_file(name_env: str, default_name: str) -> Path:
    """Resolve a file setting; relative paths are relative to the project."""
    raw = Path(os.getenv(name_env, default_name)).expanduser()
    return raw.resolve() if raw.is_absolute() else (PROJECT_DIR / raw).resolve()


def data_dir() -> Path:
    """Per-user data directory (platformdirs), overridable via DATA_DIR."""
    override = os.getenv("DATA_DIR")
    if override and override.strip():
        return Path(override.strip()).expanduser().resolve()
    return Path(
        platformdirs.user_data_dir("jobright-applier", appauthor=False)
    ).resolve()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    headless: bool
    model: str
    llm_api_key: str
    llm_base_url: str
    reasoning_effort: str | None
    profile_file: Path
    base_resume_file: Path
    db_file: Path
    log_dir: Path
    screenshot_dir: Path
    resume_dir: Path
    debug_dir: Path
    browser_profile_dir: Path
    login_timeout: int
    page_timeout: int
    llm_timeout: int
    llm_max_retries: int
    llm_backoff_base: float

    @classmethod
    def load(cls) -> "Settings":
        base = data_dir()
        return cls(
            data_dir=base,
            headless=_env_bool("HEADLESS", False),
            model=os.getenv("MODEL", "z-ai/glm-5.3-flash").strip(),
            llm_api_key=_llm_api_key(),
            llm_base_url=os.getenv(
                "LLM_BASE_URL", "https://integrate.api.nvidia.com/v1"
            ).strip().rstrip("/"),
            profile_file=_project_file("PROFILE_FILE", "profile.md"),
            base_resume_file=_project_file("BASE_RESUME_FILE", "base_resume.md"),
            db_file=base / "jobs.sqlite3",
            log_dir=base / "logs",
            screenshot_dir=base / "screenshots",
            resume_dir=base / "resumes",
            debug_dir=base / "debug",
            browser_profile_dir=base / "browser-profile",
            login_timeout=_env_int("LOGIN_TIMEOUT", 600),
            page_timeout=_env_int("PAGE_TIMEOUT", 30),
            reasoning_effort=_reasoning_effort(),
            llm_timeout=_env_int("LLM_TIMEOUT", 300),
            llm_max_retries=_env_int("LLM_MAX_RETRIES", 4),
            llm_backoff_base=_env_float("LLM_BACKOFF_BASE", 2.0),
        )

    def ensure_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.log_dir,
            self.screenshot_dir,
            self.resume_dir,
            self.debug_dir,
            self.browser_profile_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
