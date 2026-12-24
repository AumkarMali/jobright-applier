""""Inspect element" for the AI: collect what can be clicked, with its HTML, so
the model can tell which control does what when the text alone does not."""
from __future__ import annotations

import logging

from playwright.sync_api import Error as PWError
from playwright.sync_api import Frame, Page

log = logging.getLogger(__name__)

# The page as a person sees it, including what web components keep to themselves.
LOOK_JS = r"""
  const kids = n => n.shadowRoot ? [...n.shadowRoot.childNodes]
    : n.localName === 'slot' && n.assignedNodes().length ? n.assignedNodes({flatten: true}) : [...n.childNodes];
  const up = n => n.assignedSlot || n.parentElement || (n.parentNode && n.parentNode.host) || null;
  const inside = (box, n) => { while (n && n !== box) n = up(n); return !!n; };
  const deep = n => kids(n).flatMap(k => k.nodeType === 1 ? [k, ...deep(k)] : []);
  const squash = t => (t || '').replace(/[\u200b\u200c\u2060\ufeff]/g, '').replace(/\s+/g, ' ').trim();
  const say = (n, skip) => {
    if (n.nodeType === 3) return n.data;
    if (n === skip || n.nodeType !== 1 || /^(script|style|noscript|template|svg|select|textarea|datalist|iframe)$/.test(n.localName)) return '';
    if (n.localName === 'br') return '\n';
    const st = getComputedStyle(n);
    if (st.display === 'none' || st.visibility === 'hidden') return '';
    const t = kids(n).map(k => say(k, skip)).join('');
    return st.display === 'inline' || st.display === 'contents' ? t : /^inline/.test(st.display) ? ` ${t} ` : `\n${t}\n`;
  };
"""

_COLLECT = "() => {" + LOOK_JS + r"""
  const out = [];
  const els = deep(document.body).filter(el => el.matches('a, button, [role="button"], input[type="button"], input[type="submit"], [onclick], [class*="apply" i], [class*="btn" i]'));
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8 || getComputedStyle(el).visibility === 'hidden') continue;
    const text = squash(say(el)) || squash(el.value || el.getAttribute('aria-label') || el.title);
    const id = out.length;
    el.setAttribute('data-ja-id', id);
    const clone = el.cloneNode(true);
    clone.querySelectorAll('svg, script, style').forEach(n => n.remove());
    clone.removeAttribute('data-ja-id');
    out.push({id, text: text.slice(0, 80), html: clone.outerHTML.replace(/\s+/g, ' ').slice(0, 250)});
    if (out.length >= 60) break;
  }
  return out;
}"""


def ai_find(page: Page, assistant, goal: str, forbidden=None):
    """Return a locator for the element the AI picks for `goal`, or None."""
    if assistant is None:
        return None
    frames: list[Frame] = [page.main_frame] + [f for f in page.frames if f != page.main_frame][:4]
    for frame in frames:
        try:
            items = frame.evaluate(_COLLECT)
        except PWError:
            continue
        if forbidden is not None:
            items = [i for i in items if not forbidden.search(i["text"])]
        if not items:
            continue
        listing = [f"{i['text']} | {i['html']}" for i in items]
        choice = assistant.choose_element(goal, page.url, listing)
        if choice is not None:
            log.info("AI inspected the page and picked '%s'.", items[choice]["text"] or "an element")
            return frame.locator(f'[data-ja-id="{items[choice]["id"]}"]').first
    return None
