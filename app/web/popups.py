"""Close the popups that block a page: cookie banners, newsletter and upsell
modals, "did you apply?" boxes. CAPTCHAs, login boxes and anything containing
form fields are left alone."""
from __future__ import annotations

import logging
import re

from playwright.sync_api import Error as PWError
from playwright.sync_api import Page

log = logging.getLogger(__name__)

DIALOGS = ('[role="dialog"], [role="alertdialog"], [aria-modal="true"], .ant-modal-wrap, '
           '#onetrust-banner-sdk, #CybotCookiebotDialog, [id*="cookie" i][class*="banner" i], '
           '[class*="cookie-banner" i], [class*="cookie-consent" i], [data-ja-over]')

# Never pressed automatically, not even on the AI's say-so.
FORBIDDEN = re.compile(
    r"submit|pay|buy|purchase|upgrade|subscribe|start (free )?trial|delete|remove|"
    r"sign out|log ?out|withdraw|send|i agree|authori[sz]e|allow access|connect|install", re.I)
# Safe ways out, best first.
PREFERRED = [re.compile(p, re.I) for p in (
    r"^(reject|decline)( all)?( cookies)?$",
    r"^(only |strictly )?(necessary|essential)( cookies)?( only)?$",
    r"^(no,? thanks|not now|maybe later|skip( for now)?|dismiss|close|×|✕|x)$",
    r"^(accept|allow)( all)?( cookies)?$",
    r"^(got it|ok(ay)?)$",
)]


# What lies on top of this button, whatever it is: marked, so that it can be closed.
COVER_JS = """el => {
    const r = el.getBoundingClientRect();
    let top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (!top || el.contains(top) || top.contains(el)) return;
    while (top.parentElement && top.parentElement !== document.body && !top.parentElement.contains(el)) top = top.parentElement;
    top.setAttribute('data-ja-over', '');
}"""


def dismiss_popups(page: Page, assistant=None, rounds: int = 4, keep=None) -> int:
    """`keep` tells from a button's text that its window is not a popup but the form."""
    closed = 0
    for _ in range(rounds):
        if not _dismiss_one(page, assistant, keep):
            break
        closed += 1
        page.wait_for_timeout(600)
    return closed


def _dismiss_one(page: Page, assistant, keep=None) -> bool:
    try:
        dialogs = page.locator(DIALOGS)
        count = min(dialogs.count(), 8)
    except PWError:
        return False
    for i in range(count - 1, -1, -1):        # the last one is usually on top
        box = dialogs.nth(i)
        try:
            if not box.is_visible():
                continue
            if box.locator('input:not([type=hidden]):not([type=checkbox]), textarea, select, '
                           'iframe[src*="captcha" i]').count():
                continue                       # a form, a login box or a CAPTCHA
            text = box.inner_text(timeout=2000).strip()
            candidates = box.locator('button, [role="button"], a[class*="close" i]')
            buttons, labels, mine = [], [], False
            for j in range(min(candidates.count(), 12)):
                button = candidates.nth(j)
                if not button.is_visible():
                    continue
                label = (button.inner_text(timeout=1000).strip()
                         or button.get_attribute("aria-label") or "").strip()
                if not label and re.search("close", button.get_attribute("class") or "", re.I):
                    label = "Close"
                mine = mine or bool(keep and label and keep(label))
                if label and len(label) < 60 and not FORBIDDEN.search(label):
                    buttons.append(button)
                    labels.append(label)
            if mine or not buttons:
                continue
            choice = None
            for pattern in PREFERRED:
                choice = next((k for k, l in enumerate(labels) if pattern.match(l)), None)
                if choice is not None:
                    break
            if choice is None and assistant is not None:
                choice = assistant.choose_button(text, labels)
            if choice is None:
                continue
            buttons[choice].click(timeout=3000)
            log.info("Closed a popup with '%s'.", labels[choice])
            return True
        except PWError:
            continue
    return False
