"""Playwright browser session: persistent Chromium profile so the user logs
in once and the session is reused. Also owns screenshot/debug dumping.

Cross-platform notes:
- user_data_dir and every artifact path come from pathlib paths (resolved).
- No OS-specific flags, no shell-outs, no signal handlers.
"""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

from app.config import Settings
from app.paths import installed_browsers

log = logging.getLogger(__name__)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def save_screenshot(page: Page, directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_stamp()}-{name}.png"
    try:
        page.screenshot(path=str(path), full_page=False)
        log.info("Screenshot saved: %s", path)
    except Exception as exc:  # noqa: BLE001 - screenshot must never crash the flow
        log.warning("Screenshot failed: %s", exc)
        path = Path("")
    return path


class BrowserSession:
    """Context manager wrapping a persistent-context Chromium."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._pw = None
        self._context = None

    # ------------------------------------------------------------------ #
    def __enter__(self) -> "BrowserSession":
        return self.start()

    def start(self) -> "BrowserSession":
        from playwright.sync_api import Error as PWError

        self.settings.ensure_dirs()
        self._pw = sync_playwright().start()
        try:
            self._context = self._open()
        except RuntimeError:
            self._pw.stop()
            raise
        except PWError as exc:
            self._pw.stop()
            # Playwright's message says WHY (missing download, missing system
            # libraries, no display...). Keep the useful first lines.
            why = " ".join(
                ln.strip() for ln in str(exc).splitlines()
                if ln.strip() and not ln.strip().startswith(("╔", "╚", "║"))
            )[:400]
            raise RuntimeError(
                f"Could not start the browser: {why}  "
                "(If the browser is not downloaded: press 'Download browser' in the app, "
                "or run  python -m playwright install chromium)"
            ) from exc
        self._context.set_default_timeout(self.settings.page_timeout * 1000)
        self._context.set_default_navigation_timeout(self.settings.page_timeout * 1000)
        log.info(
            "Browser started (headless=%s, profile=%s)",
            self.settings.headless,
            self.settings.browser_profile_dir,
        )
        return self

    def _launch(self, profile: Path, channel: str | None = None):
        return self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            channel=channel,
            headless=self.settings.headless,
            viewport={"width": 1440, "height": 900},
            locale="en-US",
        )

    def _open(self):
        """The app's own browser; if it will not start, a fresh profile (one saved
        by a newer browser crashes an older one), then the computer's Chrome or Edge."""
        from playwright.sync_api import Error as PWError

        profile = self.settings.browser_profile_dir
        try:
            return self._launch(profile)
        except PWError as exc:
            first, text = exc, str(exc).lower()
        if "existing browser session" in text or "already in use" in text or "processsingleton" in text:
            raise RuntimeError("The app's browser is already open. Close that window, then try again.") from first
        missing = "executable doesn't exist" in text
        if not missing and profile.is_dir() and any(profile.iterdir()):
            aside = profile.with_name(f"{profile.name}-old-{_stamp()}")
            try:
                profile.rename(aside)
            except OSError as exc:
                log.warning("Could not set the saved browser profile aside: %s", exc)
            else:
                try:
                    context = self._launch(profile)
                    log.warning("The saved browser profile would not open, so a new one was started. "
                                "Log in to Jobright again. The old one is kept in %s", aside)
                    return context
                except PWError:                  # not the profile's fault: put it back
                    shutil.rmtree(profile, ignore_errors=True)
                    if not profile.exists():
                        aside.rename(profile)
        for channel in installed_browsers():
            try:
                context = self._launch(profile.with_name(f"{profile.name}-{channel}"), channel)
                log.warning("The app's own browser would not start, using %s instead.", channel)
                return context
            except PWError as exc:
                log.warning("%s would not start either: %s", channel, str(exc).splitlines()[0])
        raise first

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def stop(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
        except Exception:  # noqa: BLE001
            pass
        if self._pw is not None:
            self._pw.stop()
        self._context = None
        self._pw = None
        log.info("Browser closed.")

    @property
    def context(self):
        if self._context is None:
            raise RuntimeError("BrowserSession not started")
        return self._context

    def new_page(self) -> Page:
        return self.context.new_page()

    # ------------------------------------------------------------------ #
    def dump_debug(self, page: Page, name: str) -> list[Path]:
        """Screenshot + HTML + accessibility dump for diagnosing selector
        problems. Files land in the data dir's debug folder."""
        self.settings.debug_dir.mkdir(parents=True, exist_ok=True)
        prefix = self.settings.debug_dir / f"{_stamp()}-{name}"
        written: list[Path] = []
        try:
            shot = prefix.with_suffix(".png")
            page.screenshot(path=str(shot))
            written.append(shot)
        except Exception:  # noqa: BLE001
            pass
        try:
            html_file = prefix.with_suffix(".html")
            html_file.write_text(page.content(), encoding="utf-8")
            written.append(html_file)
        except Exception:  # noqa: BLE001
            pass
        try:
            a11y = page.accessibility.snapshot()
            a11y_file = prefix.with_suffix(".a11y.json")
            a11y_file.write_text(
                json.dumps(a11y, indent=1, ensure_ascii=False), encoding="utf-8"
            )
            written.append(a11y_file)
        except Exception:  # noqa: BLE001
            pass
        log.info("Debug dump: %s", ", ".join(str(p) for p in written) or "(nothing)")
        return written
