"""Applications on Lever (jobs.lever.co), which builds every form the same way.

ats.py still does the thinking: what you wrote, then the AI, a second look, your saved
answers, the final check. This file only replaces how the page is read and filled:

- Every question comes from the list Lever keeps in the page, with its full text, its
  choices and whether it is needed, and is filled by the name Lever receives it under.
- The resume goes in first. Lever reads it and writes its guesses into the boxes; those
  are taken out again, so that your own answers go in.
- "Current location" only counts when it is picked from Lever's list: left any other way,
  Lever empties the box.
- Submit runs a human check. When it shows a puzzle, that is for you to solve.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlparse

from playwright.sync_api import Error as PWError

from app.answers import norm
from app.facts import REGIONS
from app.human import HumanNeeded, interactive
from app.web.ats import ATTESTATION, CONSENT, _Application, _captcha
from app.web.confirm import page_text
from app.web.form import Form, Item, _pick, fill, read_form

log = logging.getLogger(__name__)

READ_WAIT = 30            # seconds Lever may take to read the resume
PERSON_WAIT = 180         # seconds you have for the puzzle after Submit
LONG = 80                 # a list with more choices is not shown to the AI whole

# The questions, in order. One entry for each name Lever receives.
READ_JS = r"""() => {
  const form = document.getElementById('application-form');
  if (!form) return null;
  const squash = t => (t || '').replace(/\s+/g, ' ').trim();
  const plain = t => squash((t || '').replace(/[✱*]\s*$/, ''));
  const asked = {};
  for (const el of form.querySelectorAll('input[type=hidden][name$="[baseTemplate]"]')) {
    let card; try { card = JSON.parse(el.value); } catch (e) { continue; }
    const base = el.name.replace('[baseTemplate]', '');
    (card.fields || []).forEach((f, n) => {
      const about = {text: squash(f.text), more: squash(f.description), needed: !!f.required, card: squash(card.text)};
      asked[`${base}[field${n}]`] = asked[`${base}[responses][field${n}]`] = about;
    });
  }
  const names = new Map();
  for (const el of form.elements) {
    if (!el.name || /^(hidden|submit|button|reset|image)$/.test(el.type) || el.disabled || el.readOnly || /captcha/i.test(el.name)) continue;
    if (!names.has(el.name)) names.set(el.name, []);
    names.get(el.name).push(el);
  }
  const out = [];
  for (const [name, els] of names) {
    const el = els[0], box = el.closest('.application-question') || el.closest('li') || el.parentElement, about = asked[name] || {};
    if (!box.getClientRects().length) continue;                 // shown only after another answer
    const label = box.querySelector('.application-label'), own = el.closest('label');
    const words = i => squash(((i.closest('label') || i.parentElement).innerText) || i.value);
    const ticks = el.type === 'radio' || el.type === 'checkbox';
    const kind = el.type === 'file' ? 'file' : el.type === 'radio' ? 'radio' : el.localName === 'select' ? 'select'
      : el.type === 'checkbox' ? (els.length > 1 || asked[name] ? 'multi' : 'checkbox') : 'text';
    const choices = kind === 'select' ? [...el.options].map((o, n) => [squash(o.text), n, o.value]).filter(o => o[2] !== '')
      : kind === 'radio' || kind === 'multi' ? els.map((i, n) => [i.value && i.value !== 'on' ? squash(i.value) : words(i), n, i.value]) : null;
    els.forEach(i => { i.dataset.jaF = i.dataset.jaF || `lever-${names.size}-${Math.random().toString(36).slice(2)}`; });
    const head = box.closest('.section')?.querySelector('h4');
    out.push({
      name, kind, refs: els.map(i => i.dataset.jaF),
      question: about.text || (kind === 'checkbox' && own ? squash(own.innerText) : plain(label && label.innerText) || squash(el.placeholder) || name),
      section: about.card || squash(head && head.innerText).slice(0, 120), more: about.more || '',
      needed: !!about.needed || els.some(i => i.required) || /✱/.test(label ? label.innerText : ''),
      choices: choices && choices.map(c => c[0]), places: choices && choices.map(c => c[1]),
      current: kind === 'file' ? [...el.files].map(f => f.name).join(', ') : kind === 'checkbox' ? (el.checked ? 'Yes' : '')
        : kind === 'select' ? (el.value === '' ? '' : squash(el.selectedOptions[0]?.text)) : ticks ? choices.filter((c, n) => els[n].checked).map(c => c[0]).join(', ') : el.value.trim(),
      hint: squash(el.placeholder), type: el.type, id: el.id, limit: el.maxLength > 0 && el.maxLength < 5000 ? el.maxLength : 0, bad: el.willValidate && el.value && !el.validity.valid ? el.validationMessage : '',
      several: el.localName === 'select' && el.multiple,
    });
  }
  return out;
}"""

# What Lever wrote into the boxes after reading the resume (parseResume.js).
GUESSED_JS = """() => {
  for (const el of document.querySelectorAll('#application-form input'))
    if (/^(org|phone|name|email|location|selectedLocation)$|^urls\\[/.test(el.name)) el.value = '';
}"""


def on_lever(url: str) -> bool:
    return bool(re.fullmatch(r"jobs(\.\w+)?\.lever\.co", urlparse(url).hostname or ""))


class Lever(_Application):
    def pages(self):
        page = self.page
        where = urlparse(page.url)
        if len(where.path.strip("/").split("/")) == 2:               # the advert: its form is one address further
            log.info("Opening Lever's application form.")
            page.goto(where._replace(path=where.path.rstrip("/") + "/apply").geturl(), wait_until="domcontentloaded")
        try:
            page.locator("#application-form").wait_for(state="attached", timeout=10000)
        except PWError:
            if re.search(r"might have closed|has been removed|couldn't find|not found|404", page_text(page), re.I):
                raise HumanNeeded("unknown_page", f"This Lever job is closed: {page.url}") from None
        # Lever says where the job is; "the country you are applying for" needs that.
        about = page.locator(".posting-categories")
        if self.assistant is not None and about.count():
            line = " ".join(about.first.inner_text().split())
            title, _, rest = self.assistant.job.partition("\n")
            self.assistant.job = f"{title}\nWhere and how: {line}\n{rest}"
        return super().pages()

    # ---- reading -------------------------------------------------------
    def read(self) -> Form:
        form = read_form(self.page)                                  # its words, complaints and buttons
        try:
            asked = self.page.evaluate(READ_JS) if on_lever(self.page.url) else None
        except PWError:
            asked = None                                             # the page is just changing
        if not asked:
            return form
        seen = {i.box["name"]: i.box for i in form.items + form.files if i.box.get("name")}
        born, times = next((b["born"] for b in seen.values()), 0.0), {}
        form.items, form.files = [], []
        for q in asked:
            optional = q["name"] == "pronouns" or q["name"].startswith("consent[")
            if optional and not q["needed"]:
                continue                                             # yours to add, never guessed
            old, name = seen.get(q["name"], {}), (norm(q["question"]), q["kind"])
            times[name] = times.get(name, -1) + 1
            box = {"around": [], "red": [], "invalid": False, "born": born, "shows": {}, "blank": "", "plain": True, "junk": False, **old,
                   "key": f"{name[0]}|{name[1]}|{times[name]}", "nth": times[name], "twins": False, "_frame": self.page.main_frame, "options": q["choices"],
                   "hint": " | ".join(t for t in (q["more"], q["hint"]) if t and t != "Type your response"),
                   **{k: q[k] for k in ("name", "kind", "refs", "question", "section", "current", "type", "id", "limit", "bad", "several", "places")}}
            (form.files if q["kind"] == "file" else form.items).append(Item(q["kind"], q["question"], box, q["needed"], q["choices"]))
        for item in form.items:
            item.box["twins"] = times[(norm(item.question), item.kind)] > 0
        return form

    # ---- answering -----------------------------------------------------
    def known(self, item: Item, rec):
        only = item.options[0] if item.options and len(item.options) == 1 else ""
        if item.required and only and CONSENT.search(norm(only)) and not ATTESTATION.search(norm(only)):
            return only, "consent"                                   # "I have read and understand ..."
        name = item.box["name"].lower()
        if name.startswith("urls["):
            kind = next((k for k in ("linkedin", "github") if k in name), "website" if re.search(r"portfolio|personal|website", name) else "")
            link = self.profile.get_value(kind) if kind else ""
            if link:
                return link, "from your info"
        return super().known(item, rec)

    def upload(self, form: Form) -> None:
        before = self.uploaded_at
        super().upload(form)
        if self.uploaded_at == before:
            return
        reading = self.page.locator(".resume-upload-working")
        end = time.monotonic() + READ_WAIT
        self.page.wait_for_timeout(300)
        while time.monotonic() < end and reading.count() and reading.first.is_visible():
            self.page.wait_for_timeout(250)
        if self.page.locator(".resume-upload-oversize").first.is_visible():
            raise self.stop("unknown_page", "Lever says the resume file is too big.")
        self.page.evaluate(GUESSED_JS)
        self.uploaded_at = 0.0                                       # nothing more to wait for

    # ---- filling -------------------------------------------------------
    def fill(self, item: Item, value) -> str:
        ways = [str(v) for v in value] if isinstance(value, (list, tuple)) else [str(value)]
        if item.box["name"] == "location":
            return self.fill_location(item, ways)
        if item.kind == "select" and not item.box["several"]:
            pick = _pick(item.options or [], ways) or self.nearest(item, ways[0])
            if not pick:
                raise ValueError(f"no choice says '{ways[0]}'")
            # Lever hides long lists behind a search box of its own; this sets the list itself.
            item.at().evaluate("(el, n) => { el.selectedIndex = n; el.dispatchEvent(new Event('change', {bubbles: true})); }",
                               item.box["places"][item.options.index(pick)])
            return pick
        if item.kind in ("radio", "multi"):
            options = item.options or []
            picked = [_pick(options, [w]) for w in ways] if item.kind == "multi" else [_pick(options, ways)]
            if not all(picked):
                raise ValueError(f"no choice says '{ways[0]}'")
            for n, option in enumerate(options):
                if option in picked or item.kind == "multi":
                    item.at(n).evaluate("(el, on) => { if (el.checked !== on) el.click(); }", option in picked)
            return ", ".join(o for o in options if o in picked)
        shown = fill(item, value)
        if item.kind == "text":                                      # yours, should Lever still be reading the resume
            item.at().evaluate("el => el.dispatchEvent(new Event('change', {bubbles: true}))")
        return shown

    def nearest(self, item: Item, value: str) -> str:
        """A long list that names it differently: the AI picks from the closest ones."""
        options = item.options or []
        words = {w for w in norm(value).split() if len(w) > 2 and w not in ("university", "college", "the", "and", "school", "institute")}
        close = sorted((o for o in options if words & set(norm(o).split())), key=lambda o: -len(words & set(norm(o).split())))[:40]
        other = [o for o in options if re.search(r"^other\b|not listed", o, re.I)][:2]
        if len(options) <= LONG or self.assistant is None or not (close or other):
            return ""
        got = self.assistant.answer([{"id": "q0", "question": item.question, "section": item.box["section"], "kind": "one", "options": close + other,
                                      "required": True, "was": value, "refused": "that is not in the list; pick the one that means the same"}]).get("q0")
        return got if got in options else other[0] if other and item.required else ""

    def fill_location(self, item: Item, ways: list[str]) -> str:
        page, box = self.page, item.at()
        parts = [p.strip() for p in ways[0].split(",") if p.strip()]
        rows = page.locator(".dropdown-results .dropdown-location")
        for query in dict.fromkeys((", ".join(parts[:2]), parts[0] if parts else "")):
            if not query:
                continue
            box.fill("", timeout=4000)
            box.press_sequentially(query, delay=25)                  # it looks things up as keys go down
            names: list[str] = []
            page.wait_for_timeout(600)                               # it waits half a second itself
            for _ in range(24):
                names = [" ".join(t.split()) for t in rows.all_inner_texts()]
                if names or page.locator(".dropdown-no-results").first.is_visible():
                    break
                page.wait_for_timeout(250)
            wanted = [set(norm(w).split()) for w in ways]
            same = [n for n in names if norm(n).split()[:len(norm(parts[0]).split())] == norm(parts[0]).split()]
            best = max(same, key=lambda n: max(len(w & set(norm(n).split())) for w in wanted), default="")
            if best and (len(parts) == 1 or _fits(best, parts[1])):
                rows.nth(names.index(best)).click(timeout=4000)
                page.wait_for_timeout(150)
                if page.locator("#selected-location").input_value():
                    return box.input_value().strip()
        # Not in its list, or the list is down: leave the words. Closing the list first keeps Lever from emptying the box.
        page.evaluate("""text => { document.querySelectorAll('.dropdown-container').forEach(d => d.style.display = 'none');
            const el = document.getElementById('location-input'); el.value = text; el.dispatchEvent(new Event('change', {bubbles: true})); el.blur(); }""", ways[0])
        log.info("Lever's list does not have '%s'; typed it in as it is.", ways[0])
        return box.input_value().strip()

    # ---- sending -------------------------------------------------------
    def asks_again(self, was: Form, before: str):
        """Submit first runs Lever's human check. Most of the time it passes by itself; a
        puzzle is yours. Nothing is sent until it is solved."""
        told, end = False, time.monotonic() + 25
        while time.monotonic() < end:
            if not on_lever(self.page.url) or not urlparse(self.page.url).path.rstrip("/").endswith("/apply"):
                return None
            if _captcha(self.page):
                if self.dry_run and interactive():
                    return None                                      # ats.py asks you and waits
                if not told:
                    told, end = True, time.monotonic() + PERSON_WAIT
                    print(f"\n!! Lever shows a human check. Solve it in the browser window within {PERSON_WAIT // 60 or 1} minutes; "
                          "the application is then sent by itself.")
            elif told or self.page.locator(".error-message:visible").count():
                end = min(end, time.monotonic() + 8)                 # solved: it is on its way
                told = False
            self.page.wait_for_timeout(400)
        if _captcha(self.page):
            raise HumanNeeded("not_sent", "Everything is filled in, but Lever's human check (hCaptcha) was not solved, so nothing was sent. "
                              "Press Start again and solve it in the browser window.")
        return None


def _fits(name: str, region: str) -> bool:
    """Is "Austin, TX, USA" in "TX", "TX 78701" or "Texas"?"""
    region = re.sub(r"\s*\d.*", "", region)
    short = next((code for code, full in REGIONS.items() if full.lower() == region.lower()), region)
    return norm(short) in [norm(p) for p in name.split(",")[1:]]
