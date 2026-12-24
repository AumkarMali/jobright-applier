"""Keep track of which browser tab matters.

"Apply" buttons usually open a new tab that starts life as about:blank and only
later loads the employer's page. These helpers wait for the real page.
"""
from __future__ import annotations

import time

from playwright.sync_api import Error as PWError
from playwright.sync_api import BrowserContext, Page


def is_real(page: Page) -> bool:
    try:
        return not page.is_closed() and page.url.startswith(("http://", "https://", "file://"))
    except PWError:
        return False


def newest_page(context: BrowserContext, since: set, current: Page | None = None,
                wait: float = 0.0) -> Page | None:
    """Newest real tab opened after `since`, else `current`. Waits up to `wait`
    seconds while a new tab is still blank."""
    deadline = time.monotonic() + wait
    while True:
        fresh = [p for p in context.pages if p not in since and not p.is_closed()]
        real = [p for p in fresh if is_real(p)]
        if real and (not fresh or is_real(fresh[-1]) or time.monotonic() >= deadline):
            page = real[-1]
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except PWError:
                pass
            return page
        if time.monotonic() >= deadline:
            return current
        pause = current if current is not None and not current.is_closed() else (fresh or context.pages)[-1]
        pause.wait_for_timeout(250)


def close_new(context: BrowserContext, since: set) -> None:
    for page in list(context.pages):
        if page not in since and not page.is_closed():
            try:
                page.close()
            except PWError:
                pass
